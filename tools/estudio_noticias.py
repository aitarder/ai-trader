"""Estudio de noticias: ¿anticipan algo las subidas y bajadas de recomendación (``BRFUPDN``) que da IBKR gratis?

Dos pasos, los dos de solo lectura en IBKR:

1. ``--bajar``: pide a IB Gateway los últimos titulares de ``BRFUPDN`` de cada acción (hasta 300 por valor; IBKR guarda
   solo un historial reciente) y los graba en un almacén APARTE (``--noticias``), nunca en el del motor.
2. Sin ``--bajar``: mide qué hizo cada acción después de cada noticia, con las velas de 1 h del almacén.

Cómo se mide (sin mirar el futuro):

- Cuenta la hora en que la noticia LLEGÓ (``received_at``); si es histórica, la de publicación más ``--margen`` min.
- Se entra en la APERTURA de la segunda vela que cierra tras la noticia: la primera ya podía estar a medias.
- Rendimiento a 1, 3 y 5 sesiones MENOS la media de todas las acciones del almacén en esas mismas horas, para no
  confundir la noticia con un día bueno de la bolsa.
- ``ya se movió``: del último cierre antes de la noticia a la entrada. Es lo que nadie puede cobrar.
- ``t`` con las noticias agrupadas por día: diez bajadas la misma mañana cuentan como un solo dato.

Con menos de ``MIN_DAYS`` días distintos dice que no hay datos bastantes. No propone abrir operaciones: como mucho, si
las bajadas anticipan caídas, serviría para FRENAR compras (y eso lo deciden Carlos y Sebastián).

Uso: ``python -m tools.estudio_noticias --store <almacén 1 h> --noticias <news.sqlite> [--bajar] [--puerto 4002]``
"""

from __future__ import annotations

import argparse
import bisect
import json
import math
import re
import sqlite3
import sys
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from core.contracts import AssetClass, Bar
from core.files import utf8_output
from data.config import load_data_config
from data.store import ParquetBackend
from events.news.client import split_ibkr_headline
from events.news.store import NewsItem, NewsStore
from tools.probar_noticias_ibkr import IbAsyncNewsApi, NewsApi

PROVIDER = "BRFUPDN"
BARS_PER_DAY = 7  # velas de 1 h de una sesión de EE. UU. (la última, de media hora)
HORIZONS = (1, 3, 5)
MIN_DAYS = 20
# Briefing.com escribe «upgraded to Buy», «downgraded to Hold», «tgt raised to $90» o «target lowered to $60».
_UP = re.compile(r"\bupgrade[sd]?\b|\b(target|tgt|pt) (raised|increased|hiked)\b", re.IGNORECASE)
_DOWN = re.compile(r"\bdowngrade[sd]?\b|\b(target|tgt|pt) (lowered|cut|reduced)\b", re.IGNORECASE)
_RATING = re.compile(r"\b(up|down)grade[sd]?\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Event:
    symbol: str
    at: datetime
    direction: int  # +1 subida de recomendación u objetivo, −1 bajada


@dataclass(frozen=True, slots=True)
class Outcome:
    event: Event
    before: float  # lo que ya se había movido al poder entrar (con el signo de la noticia)
    after: Mapping[int, float]  # sesiones → rendimiento frente al resto, con el signo de la noticia


@dataclass(frozen=True, slots=True)
class Line:
    label: str
    sessions: int
    events: int
    days: int
    mean_bp: float
    hit: float
    t: float


def download(api: NewsApi, symbols: Sequence[str], store: NewsStore, count: int = 300) -> tuple[int, list[str]]:
    """Graba los titulares históricos sin ``received_at`` (no se sabe cuándo habrían llegado). ``(nuevos, fallos)``."""
    if PROVIDER not in {code for code, _ in api.providers()}:
        return 0, [f"la cuenta no ve {PROVIDER}"]
    added, failures = 0, []
    for symbol in symbols:
        try:
            rows = api.headlines(symbol, [PROVIDER], count)
        except Exception as exc:  # noqa: BLE001 - un símbolo que falla no tapa a los demás
            failures.append(f"{symbol}: {type(exc).__name__}: {exc}")
            continue
        for row in rows:
            headline, meta = split_ibkr_headline(row.text)
            if headline and row.article_id:
                # El id lleva el símbolo: un artículo de varios valores es una noticia para cada uno.
                item = NewsItem(
                    f"{row.provider}:{row.article_id}:{symbol}", "ibkr", row.time, headline,
                    f"[{row.provider}] {meta}".strip(), (symbol,),
                )  # fmt: skip
                added += int(store.add(item, None))
    return added, failures


def analyst_direction(headline: str) -> int:
    """+1 subida, −1 bajada, 0 si no está claro (inicio de cobertura, reiteración o señales opuestas).

    Manda el cambio de recomendación: «upgraded to Buy; tgt lowered» es una subida.
    """
    rating = _RATING.search(headline)
    if rating is not None:
        return 1 if rating.group(1).lower() == "up" else -1
    up, down = _UP.search(headline) is not None, _DOWN.search(headline) is not None
    return int(up) - int(down)


def events_from(path: Path, now: datetime, margin: timedelta) -> tuple[list[Event], int]:
    """Noticias de analistas con sentido claro y cuántas se descartan por no tenerlo. Abre el almacén en solo lectura
    (puede ser el que está escribiendo el motor)."""
    db = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        rows = db.execute(
            "SELECT published_at, received_at, headline, symbols FROM news WHERE news_id LIKE ?", (f"{PROVIDER}:%",)
        ).fetchall()
    finally:
        db.close()
    seen: set[tuple[str, datetime, int]] = set()
    unclear = 0
    for published, received, headline, symbols in rows:
        direction = analyst_direction(str(headline))
        at = datetime.fromisoformat(received) if received else datetime.fromisoformat(published) + margin
        if at > now:
            continue
        if direction == 0:
            unclear += 1
            continue
        seen.update((str(symbol), at, direction) for symbol in json.loads(symbols))
    return [Event(*e) for e in sorted(seen, key=lambda e: (e[1], e[0]))], unclear


def measure(events: Sequence[Event], bars: Mapping[str, Sequence[Bar]]) -> list[Outcome]:
    """Rendimiento de cada noticia frente a la media de las demás acciones en las mismas horas."""
    times = {s: [b.timestamp for b in bs] for s, bs in bars.items()}
    closes = {s: {b.timestamp: b.close for b in bs} for s, bs in bars.items()}
    opens = {s: {b.timestamp: b.open for b in bs} for s, bs in bars.items()}
    out: list[Outcome] = []
    for event in events:
        own = bars.get(event.symbol)
        if not own:
            continue
        first = bisect.bisect_right(times[event.symbol], event.at)
        entry = first + 1
        if first == 0 or entry >= len(own) or own[first].timestamp - event.at > timedelta(days=5):
            continue
        after: dict[int, float] = {}
        for sessions in HORIZONS:
            last = entry + sessions * BARS_PER_DAY - 1
            if last >= len(own):
                continue  # aún no se sabe: no se rellena
            t0, t1 = own[entry].timestamp, own[last].timestamp
            rest = [
                closes[s][t1] / opens[s][t0] - 1
                for s in bars
                if s != event.symbol and t0 in opens[s] and t1 in closes[s]
            ]
            if rest:
                own_return = own[last].close / own[entry].open - 1
                after[sessions] = event.direction * (own_return - math.fsum(rest) / len(rest))
        before = event.direction * (own[entry].open / own[first - 1].close - 1)
        out.append(Outcome(event, before, after))
    return out


def _line(label: str, sessions: int, values: Sequence[tuple[datetime, float]]) -> Line:
    by_day: dict[object, list[float]] = defaultdict(list)
    for at, value in values:
        by_day[at.date()].append(value)
    daily = [math.fsum(v) / len(v) for v in by_day.values()]
    n = len(daily)
    mean = math.fsum(daily) / n if n else math.nan
    var = math.fsum((d - mean) ** 2 for d in daily) / (n - 1) if n > 1 else 0.0
    hit = sum(1 for _, v in values if v > 0) / len(values) if values else math.nan
    t = mean * math.sqrt(n / var) if var > 0 else math.nan
    return Line(label, sessions, len(values), n, mean * 1e4, hit, t)


def lines(outcomes: Sequence[Outcome]) -> list[Line]:
    """``sessions`` 0 = lo que ya se había movido antes de poder entrar."""
    out: list[Line] = []
    for label, signs in (("subidas", (1,)), ("bajadas", (-1,)), ("todas", (1, -1))):
        group = [o for o in outcomes if o.event.direction in signs]
        out.append(_line(label, 0, [(o.event.at, o.before) for o in group]))
        for sessions in HORIZONS:
            values = [(o.event.at, o.after[sessions]) for o in group if sessions in o.after]
            out.append(_line(label, sessions, values))
    return out


def report(rows: Sequence[Line], outcomes: Sequence[Outcome], unclear: int) -> str:
    if not outcomes:
        return "No hay ninguna noticia de analistas con velas para medirla."
    dates = [o.event.at for o in outcomes]
    text = [
        f"# ¿Anticipan algo los {PROVIDER}? {min(dates).date()} → {max(dates).date()}",
        "",
        f"{len(outcomes)} noticias con sentido claro; {unclear} sin sentido claro (no cuentan). Positivo = el valor se "
        "movió hacia donde decía la noticia, frente a la media de las demás acciones.",
        "",
        "| noticia | plazo | noticias | días | media (pb) | aciertos | t |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        when = "ya se movió" if r.sessions == 0 else f"{r.sessions} sesión(es)"
        text.append(
            f"| {r.label} | {when} | {r.events} | {r.days} | {r.mean_bp:+.1f} | {r.hit:.0%} | {r.t:+.2f} |"
            if r.events
            else f"| {r.label} | {when} | 0 | 0 | - | - | - |"
        )
    days = max((r.days for r in rows if r.sessions == 1 and r.label == "todas"), default=0)
    if days < MIN_DAYS:
        text += ["", f"**Aún no se puede concluir nada**: hay {days} días con noticias y hacen falta {MIN_DAYS}."]
    return "\n".join(text)


def main(argv: Sequence[str] | None = None, *, api: NewsApi | None = None) -> int:
    utf8_output()
    parser = argparse.ArgumentParser(prog="python -m tools.estudio_noticias", description=__doc__.splitlines()[0])
    parser.add_argument("--store", type=Path, default=None, help="almacén de velas de 1 h")
    parser.add_argument("--noticias", type=Path, required=True, help="almacén SQLite de noticias")
    parser.add_argument("--bajar", action="store_true", help="descarga de IBKR en vez de medir")
    parser.add_argument("--simbolos", nargs="*", default=None)
    parser.add_argument("--margen", type=float, default=15.0, help="min. que se suman a las históricas")
    parser.add_argument("--puerto", type=int, default=None)
    parser.add_argument("--desfase", type=int, default=9, help="se suma al clientId de .env para no chocar")
    parser.add_argument("--salida", type=Path, default=None)
    args = parser.parse_args(argv)
    backend = ParquetBackend(args.store or load_data_config().store_path)
    universe = [i for i in backend.instruments() if i.asset_class is AssetClass.STOCK and i.currency == "USD"]
    if args.simbolos:
        universe = [i for i in universe if i.symbol in set(args.simbolos)]
    if args.bajar:
        real: IbAsyncNewsApi | None = None
        store = NewsStore(args.noticias)
        try:
            if api is None:
                from execution.settings import IbkrSettings

                s = IbkrSettings.load()
                real = IbAsyncNewsApi(s.host, args.puerto or s.port, s.client_id + args.desfase, s.connect_timeout_s)
                api = real
            added, failures = download(api, sorted(i.symbol for i in universe), store)
        finally:
            store.close()
            if real is not None:
                real.close()
        print(f"{added} titulares nuevos de {len(universe)} acciones en {args.noticias}")
        for failure in failures:
            print(f"- {failure}", file=sys.stderr)
        return 0 if added else 1
    if not args.noticias.exists():
        print(f"No existe {args.noticias}", file=sys.stderr)
        return 2
    events, unclear = events_from(args.noticias, datetime.now(UTC), timedelta(minutes=args.margen))
    bars = {i.symbol: sorted(backend.load(i), key=lambda b: b.timestamp) for i in universe}
    outcomes = measure(events, bars)
    text = report(lines(outcomes), outcomes, unclear)
    if args.salida:
        args.salida.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
