"""Estudio de directivos: ¿suben más las acciones del bot después de que sus directivos las compren?

Es información distinta del precio: los formularios 4 de la SEC, donde directivos y consejeros declaran en dos días
hábiles lo que compran o venden de su propia empresa. Gratis y desde 2006 (sec.gov, «Insider Transactions Data Sets»).

Dos pasos:

1. ``--bajar``: guarda en ``--datos`` las compras y ventas en bolsa (códigos P y S) de las acciones de
   ``config/scanner`` y sus velas diarias (Yahoo, con ``data.ingest``). Lo que ya está no se vuelve a bajar.
2. Sin ``--bajar``: mide qué hizo cada acción después, frente a la media de todas las demás.

Reglas, fijadas ANTES de ver ningún resultado (cambiarlas después sería buscar el que salga bien):

- Cuentan consejeros y directivos (no quien solo tiene un 10 %), formularios 4 originales presentados como mucho 10
  días después de operar, y acciones ordinarias. Fuera las operaciones de rutina: quien operó ese mismo mes en los
  tres años anteriores (Cohen, Malloy y Pomorski, 2012).
- Cuatro señales: ``compra`` (≥ 25.000 $ en un día), ``varios`` (≥ 2 directivos distintos en 30 días), ``jefe`` (la
  hace el CEO o el CFO) y ``ventas`` (≥ 3 directivos distintos vendiendo en 30 días; serviría para FRENAR compras).
  Tres plazos: 5, 20 y 60 sesiones. Son 12 pruebas, así que se exige mucho más que un t de 2.
- Sin mirar el futuro: la SEC solo da el día de presentación, que puede ser tras el cierre. Se entra en la APERTURA de
  la sesión siguiente y se sale al cierre del plazo. Una señal nueva mientras se está dentro alarga el plazo.
- Resultado = rendimiento de la acción menos la media de todas en las mismas horas, menos ``--coste`` pb de ida y
  vuelta por operación (55: lo que paga el bot de verdad con sus tamaños, ``estudios/costes.md``).
- ``t`` sobre la media por acción y día en cartera, agrupando por día y con 10 días de autocorrelación
  (Driscoll-Kraay): muchas compras en el mismo desplome no cuentan como datos independientes.
- PASA si en el tramo de diseño (hasta 2016) gana tras costes con t ≥ 3 y en el de comprobación (2017-2022) vuelve a
  ganar con t ≥ 2. Desde 2023 está PRECINTADO, como el tramo OOS de ``config/data``: solo se abre con ``--final
  señal:plazo`` y una vez, para la que haya pasado.
- ``control``: las mismas fechas con otra acción al azar. Tiene que dar ~0; si no, el método está mal.

Límites: las acciones son las grandes de HOY. Las empresas que se hundieron después de que sus directivos compraran no
están, y eso favorece a las compras: un resultado bueno aquí es necesario, no suficiente. Sin dividendos. Una empresa
que cambió de número en la SEC (Google → Alphabet) solo cuenta desde el cambio.

Uso: ``python -m tools.estudio_directivos --datos <carpeta> [--bajar] [--final compra:20] [--salida informe.md]``
"""

from __future__ import annotations

import argparse
import bisect
import csv
import io
import json
import math
import random
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from core.config import load_config
from core.contracts import AssetClass, Instrument
from data.config import load_data_config
from data.store import BarStore, ParquetBackend
from tools.validar_todo import UniverseItem, UniverseSpec, download_universe

SEC = "https://www.sec.gov/files"
SEC_FOLDERS = ("structureddata", "datastandardsinnovation")  # los trimestres más recientes están en la segunda
USER_AGENT = "insider-data-study/1.0"
FIRST_QUARTER = (2006, 1)
PRICES_FROM = date(2005, 12, 1)

MIN_VALUE = 25_000.0
MAX_DELAY_DAYS = 10
CLUSTER_DAYS = 30
HORIZONS = (5, 20, 60)
DESIGN_END = date(2016, 12, 31)
CHECK_END = date(2022, 12, 31)
LAGS = 10
MIN_STOCKS = 50  # sesiones con menos acciones no sirven para calcular la media del mercado

_MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")
_INSIDER = re.compile(r"director|officer", re.IGNORECASE)
_BOSS = re.compile(r"chief exec|\bceo\b|chief financ|\bcfo\b", re.IGNORECASE)
_NOT_COMMON = re.compile(r"\b(preferred|depositary|debentures?|senior notes?|bonds?|warrants?)\b", re.IGNORECASE)

# Columnas que se leen de cada tabla del ZIP trimestral.
_SUBMISSION = ("ACCESSION_NUMBER", "FILING_DATE", "DOCUMENT_TYPE", "ISSUERCIK")
_OWNER = ("ACCESSION_NUMBER", "RPTOWNERCIK", "RPTOWNER_RELATIONSHIP", "RPTOWNER_TITLE")
_TRANSACTION = (
    "ACCESSION_NUMBER",
    "SECURITY_TITLE",
    "TRANS_DATE",
    "TRANS_CODE",
    "EQUITY_SWAP_INVOLVED",
    "TRANS_SHARES",
    "TRANS_PRICEPERSHARE",
    "TRANS_ACQUIRED_DISP_CD",
)

HttpGet = Callable[[str], bytes]
Event = tuple[str, date]  # acción y día de presentación


@dataclass(frozen=True, slots=True)
class Trade:
    """Lo que un directivo compró (P) o vendió (S) en bolsa, según un formulario 4."""

    symbol: str
    filed: date
    traded: date
    owner: str
    boss: bool
    code: str
    value: float


@dataclass(frozen=True, slots=True)
class Result:
    """Una señal con un plazo en un tramo. En pb por operación; ``t`` del resultado neto."""

    trades: int
    gross: float
    net: float
    t: float


# ----------------------------------------------------------------------------------------------------- descarga


def _http_get(url: str) -> bytes:  # pragma: no cover - red real
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310 - URL https fija de la SEC
        return bytes(response.read())


def quarters(until: date) -> Iterator[tuple[int, int]]:
    """Trimestres completos desde 2006 hasta ``until``."""
    year, quarter = FIRST_QUARTER
    while (year, quarter) < (until.year, (until.month - 1) // 3 + 1):
        yield year, quarter
        year, quarter = (year, quarter + 1) if quarter < 4 else (year + 1, 1)


def fetch_quarter(year: int, quarter: int, http_get: HttpGet) -> bytes | None:
    """El ZIP de un trimestre, o ``None`` si aún no está publicado."""
    for folder in SEC_FOLDERS:
        try:
            return http_get(f"{SEC}/{folder}/data/insider-transactions-data-sets/{year}q{quarter}_form345.zip")
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
    return None


def company_ciks(symbols: Sequence[str], http_get: HttpGet) -> dict[int, str]:
    """Número de la SEC (CIK) de cada empresa → su símbolo. Con el CIK no confunde el cambio de símbolo (FB → META)
    ni un símbolo reutilizado por otra empresa. Dos clases de acciones de la misma empresa cuentan una vez."""
    rows = json.loads(http_get(f"{SEC}/company_tickers.json"))
    by_ticker = {str(r["ticker"]).upper(): int(r["cik_str"]) for r in rows.values()}
    out: dict[int, str] = {}
    for symbol in symbols:
        cik = by_ticker.get(symbol.upper().replace(".", "-"))
        if cik is not None:
            out.setdefault(cik, symbol)
    return out


def _table(archive: zipfile.ZipFile, name: str, columns: Sequence[str]) -> Iterator[list[str]]:
    """Filas de una tabla TSV del ZIP, solo con ``columns`` y en ese orden."""
    path = next(n for n in archive.namelist() if n.upper().endswith(f"{name}.TSV"))
    with archive.open(path) as raw:
        text = io.TextIOWrapper(raw, encoding="utf-8", errors="replace", newline="")
        reader = csv.reader(text, delimiter="\t", quoting=csv.QUOTE_NONE)
        header = [h.strip().upper() for h in next(reader)]
        index = [header.index(c) for c in columns]
        last = max(index)
        for row in reader:
            if len(row) > last:  # una fila cortada no se adivina
                yield [row[i].strip() for i in index]


def _sec_date(text: str) -> date | None:
    """``31-MAR-2024`` → fecha."""
    parts = text.split("-")
    try:
        return date(int(parts[2]), _MONTHS.index(parts[1].upper()) + 1, int(parts[0]))
    except (IndexError, ValueError):
        return None


def _number(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        return 0.0
    return value if math.isfinite(value) else 0.0


def read_trades(content: bytes, ciks: Mapping[int, str]) -> list[Trade]:
    """Compras y ventas en bolsa de directivos y consejeros en un ZIP trimestral, una por formulario y sentido."""
    out: list[Trade] = []
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        filings: dict[str, tuple[str, date]] = {}
        for accession, filed_text, kind, cik in _table(archive, "SUBMISSION", _SUBMISSION):
            symbol = ciks.get(int(cik)) if cik.isdigit() else None
            if kind == "4" and symbol is not None and (filed := _sec_date(filed_text)) is not None:
                filings[accession] = (symbol, filed)
        owners: dict[str, tuple[str, bool]] = {}  # el primero del formulario que sea directivo o consejero
        for accession, owner, relationship, title in _table(archive, "REPORTINGOWNER", _OWNER):
            if accession in filings and accession not in owners and _INSIDER.search(relationship):
                owners[accession] = (owner, _BOSS.search(title) is not None)
        values: dict[tuple[str, str], float] = defaultdict(float)
        traded: dict[tuple[str, str], date] = {}
        rows = _table(archive, "NONDERIV_TRANS", _TRANSACTION)
        for accession, security, day_text, code, swap, shares, price, side in rows:
            if accession not in owners or (code, side) not in {("P", "A"), ("S", "D")}:
                continue
            day = _sec_date(day_text)
            value = _number(shares) * _number(price)
            if day is None or value <= 0 or swap.lower() in {"1", "true"} or _NOT_COMMON.search(security):
                continue
            key = (accession, code)
            values[key] += value
            traded[key] = max(day, traded.get(key, day))
        for (accession, code), value in values.items():
            symbol, filed = filings[accession]
            owner, boss = owners[accession]
            day = traded[(accession, code)]
            if timedelta(0) <= filed - day <= timedelta(days=MAX_DELAY_DAYS):
                out.append(Trade(symbol, filed, day, owner, boss, code, value))
    return out


def save_trades(path: Path, trades: Iterable[Trade]) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps([asdict(t) for t in trades], default=str), encoding="utf-8")
    tmp.replace(path)


def load_trades(folder: Path) -> list[Trade]:
    out: list[Trade] = []
    for path in sorted(folder.glob("form4_*.json")):
        for row in json.loads(path.read_text(encoding="utf-8")):
            row["filed"], row["traded"] = date.fromisoformat(row["filed"]), date.fromisoformat(row["traded"])
            out.append(Trade(**row))
    return out


def download(
    folder: Path, symbols: Sequence[str], until: date, http_get: HttpGet = _http_get, pause: float = 0.3
) -> list[str]:
    """Baja lo que falte de la SEC a ``folder``. Devuelve los trimestres que aún no están publicados."""
    folder.mkdir(parents=True, exist_ok=True)
    ciks: dict[int, str] | None = None
    missing: list[str] = []
    for year, quarter in quarters(until):
        path = folder / f"form4_{year}q{quarter}.json"
        if path.exists():
            continue
        if ciks is None:
            ciks = company_ciks(symbols, http_get)
        content = fetch_quarter(year, quarter, http_get)
        if content is None:
            missing.append(f"{year}q{quarter}")
            continue
        trades = read_trades(content, ciks)
        save_trades(path, trades)
        print(f"{year}q{quarter}: {len(trades)} operaciones de directivos", flush=True)
        time.sleep(pause)  # la SEC pide no pasar de 10 peticiones por segundo
    return missing


def download_prices(store: BarStore, symbols: Sequence[str], end: datetime) -> list[str]:
    """Velas diarias de las acciones que falten. Devuelve las que no se pudieron bajar."""
    have = {i.symbol for i in store.instruments()}
    items = tuple(UniverseItem(_stock(s), "yahoo", PRICES_FROM) for s in symbols if s not in have)
    if not items:
        return []
    spec = UniverseSpec(PRICES_FROM, items, ())
    return download_universe(spec, store, load_data_config(), end=end, log=lambda _line: None)


def _stock(symbol: str) -> Instrument:
    return Instrument(symbol, AssetClass.STOCK, "USD")


# ------------------------------------------------------------------------------------------------------ señales


def without_routine(trades: Sequence[Trade]) -> list[Trade]:
    """Quita las de quien operó ese mismo mes en los tres años anteriores (solo mira hacia atrás)."""
    months: set[tuple[str, str, int, int]] = {(t.symbol, t.owner, t.traded.year, t.traded.month) for t in trades}
    return [
        t
        for t in trades
        if not all((t.symbol, t.owner, t.traded.year - n, t.traded.month) in months for n in (1, 2, 3))
    ]


def _daily(trades: Iterable[Trade]) -> list[Event]:
    """Días en que las operaciones presentadas de una empresa suman al menos ``MIN_VALUE``."""
    totals: dict[Event, float] = defaultdict(float)
    for t in trades:
        totals[(t.symbol, t.filed)] += t.value
    return sorted(event for event, value in totals.items() if value >= MIN_VALUE)


def _clusters(trades: Iterable[Trade], people: int) -> list[Event]:
    """Días en que se llega a ``people`` directivos distintos en los últimos ``CLUSTER_DAYS`` días."""
    by_symbol: dict[str, list[Trade]] = defaultdict(list)
    for t in trades:
        by_symbol[t.symbol].append(t)
    out: set[Event] = set()
    for symbol, own in by_symbol.items():
        own.sort(key=lambda t: t.filed)
        filed = [t.filed for t in own]
        for day in set(filed):
            first = bisect.bisect_right(filed, day - timedelta(days=CLUSTER_DAYS))
            recent = own[first : bisect.bisect_right(filed, day)]
            if len({t.owner for t in recent}) >= people and sum(t.value for t in recent) >= MIN_VALUE:
                out.add((symbol, day))
    return sorted(out)


def signals(trades: Sequence[Trade], symbols: Sequence[str], seed: int = 7) -> dict[str, list[Event]]:
    """Las cuatro señales y el control."""
    useful = without_routine(trades)
    buys = [t for t in useful if t.code == "P"]
    chosen = _daily(buys)
    rng = random.Random(seed)
    return {
        "compra": chosen,
        "varios": _clusters(buys, 2),
        "jefe": _daily(t for t in buys if t.boss),
        "ventas": _clusters([t for t in useful if t.code == "S"], 3),
        "control": sorted({(rng.choice(symbols), day) for _, day in chosen}),
    }


# ------------------------------------------------------------------------------------------------------- medida


class Market:
    """Rendimiento de cada acción menos la media de todas, sesión a sesión."""

    def __init__(self, bars: Mapping[str, Mapping[date, tuple[float, float]]]) -> None:
        """``bars``: símbolo → día → (apertura, cierre)."""
        count: dict[date, int] = defaultdict(int)
        for own in bars.values():
            for day in own:
                count[day] += 1
        need = min(MIN_STOCKS, len(bars))
        self.days = sorted(d for d, n in count.items() if n >= need)
        size = len(self.days)
        self.full: dict[str, list[float]] = {}  # de cierre a cierre
        self.entry: dict[str, list[float]] = {}  # de apertura a cierre: el día que se entra
        for symbol, own in bars.items():
            rows = [own.get(d) for d in self.days]
            full, entry = [math.nan] * size, [math.nan] * size
            for i, row in enumerate(rows):
                if row is None:
                    continue
                entry[i] = row[1] / row[0] - 1.0
                before = rows[i - 1] if i else None
                if before is not None:
                    full[i] = row[1] / before[1] - 1.0
            self.full[symbol], self.entry[symbol] = full, entry
        for table in (self.full, self.entry):
            for i in range(size):
                values = [v[i] for v in table.values() if not math.isnan(v[i])]
                mean = math.fsum(values) / len(values) if values else math.nan
                for v in table.values():
                    v[i] -= mean

    def holdings(self, events: Iterable[Event], sessions: int, start: date, end: date) -> list[tuple[str, int, int]]:
        """Operaciones (símbolo, primera sesión, última) de las señales presentadas en ``[start, end]``.

        Se entra en la primera sesión POSTERIOR al día de presentación. Nada se mide después de ``end``.
        """
        limit = bisect.bisect_right(self.days, end)
        out: list[tuple[str, int, int]] = []
        for symbol, filed in sorted(events):
            first = bisect.bisect_right(self.days, filed)
            if not start <= filed <= end or symbol not in self.full or first + sessions > limit:
                continue
            if math.isnan(self.entry[symbol][first]):
                continue  # aún no cotizaba (o no hay datos ese día)
            last = first + sessions - 1
            if out and out[-1][0] == symbol and first <= out[-1][2]:
                out[-1] = (symbol, out[-1][1], max(last, out[-1][2]))
            else:
                out.append((symbol, first, last))
        return out

    def measure(
        self, events: Iterable[Event], sessions: int, start: date, end: date, cost_bp: float, sign: int = 1
    ) -> Result:
        held = self.holdings(events, sessions, start, end)
        total: dict[int, float] = defaultdict(float)  # suma del día de todas las acciones en cartera (neto)
        names: dict[int, int] = defaultdict(int)
        gross = 0.0
        for symbol, first, last in held:
            for i in range(first, last + 1):
                value = (self.entry if i == first else self.full)[symbol][i]
                if math.isnan(value):
                    continue
                gross += sign * value
                total[i] += sign * value - (cost_bp / 2e4) * ((i == first) + (i == last))
                names[i] += 1
        n = sum(names.values())
        if not held or n == 0:
            return Result(0, math.nan, math.nan, math.nan)
        mean = math.fsum(total.values()) / n
        low, high = min(names), max(names)
        errors = [total[i] - mean * names[i] if i in names else 0.0 for i in range(low, high + 1)]
        variance = math.fsum(e * e for e in errors)
        for lag in range(1, LAGS + 1):
            weight = 1.0 - lag / (LAGS + 1)
            variance += 2 * weight * math.fsum(a * b for a, b in zip(errors[lag:], errors, strict=False))
        t = mean * n / math.sqrt(variance) if variance > 0 else math.nan
        return Result(len(held), gross / len(held) * 1e4, math.fsum(total.values()) / len(held) * 1e4, t)


def load_market(store: ParquetBackend) -> Market:
    bars: dict[str, dict[date, tuple[float, float]]] = {}
    for instrument in store.instruments():
        own = {b.timestamp.date(): (b.open, b.close) for b in store.load(instrument) if b.open > 0 and b.close > 0}
        if own:
            bars[instrument.symbol] = own
    return Market(bars)


# ------------------------------------------------------------------------------------------------------ informe


def passes(design: Result, check: Result) -> bool:
    return design.net > 0 and design.t >= 3.0 and check.net > 0 and check.t >= 2.0


def _cells(r: Result) -> str:
    return f"{r.trades} | {r.gross:+.0f} | {r.net:+.0f} | {r.t:+.2f}" if r.trades else "0 | - | - | -"


def report(market: Market, chosen: Mapping[str, Sequence[Event]], cost_bp: float, final: Sequence[str] = ()) -> str:
    text = [
        "# ¿Anticipan algo las compras de los directivos?",
        "",
        f"{len(market.full)} acciones, sesiones del {market.days[0]} al {market.days[-1]}. En pb por operación, frente "
        f"a la media de todas; «neto» resta {cost_bp:.0f} pb de costes (a las ventas no: frenar no cuesta).",
        "",
        "| señal | sesiones | ops 2006-16 | bruto | neto | t | ops 2017-22 | bruto | neto | t | ¿pasa? |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    passed: list[str] = []
    for name, events in chosen.items():
        sign, cost = (-1, 0.0) if name == "ventas" else (1, 0.0 if name == "control" else cost_bp)
        for sessions in HORIZONS:
            design = market.measure(events, sessions, market.days[0], DESIGN_END, cost, sign)
            check = market.measure(events, sessions, DESIGN_END + timedelta(days=1), CHECK_END, cost, sign)
            ok = name != "control" and passes(design, check)
            if ok:
                passed.append(f"{name}:{sessions}")
            verdict = "-" if name == "control" else ("**sí**" if ok else "no")
            text.append(f"| {name} | {sessions} | {_cells(design)} | {_cells(check)} | {verdict} |")
    text += ["", f"Pasan: {', '.join(passed)}." if passed else "**No pasa ninguna.**"]
    for spec in final:
        name, _, sessions_text = spec.partition(":")
        sign, cost = (-1, 0.0) if name == "ventas" else (1, cost_bp)
        r = market.measure(chosen[name], int(sessions_text), CHECK_END + timedelta(days=1), market.days[-1], cost, sign)
        text += ["", f"Tramo precintado (desde 2023), {spec}: ops | bruto | neto | t = {_cells(r)}"]
    return "\n".join(text)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.estudio_directivos", description=__doc__.splitlines()[0])
    parser.add_argument("--datos", type=Path, required=True, help="carpeta de los datos bajados")
    parser.add_argument("--bajar", action="store_true", help="baja lo que falte de la SEC y de Yahoo en vez de medir")
    parser.add_argument("--coste", type=float, default=55.0, help="pb de ida y vuelta por operación")
    parser.add_argument("--final", nargs="*", default=[], help="señal:plazo que abre el tramo precintado (una vez)")
    parser.add_argument("--salida", type=Path, default=None)
    args = parser.parse_args(argv)
    backend = ParquetBackend(args.datos / "velas", cache_bars=0)
    symbols = [str(s) for s in load_config("scanner")["fallback"]["stocks"]]
    if args.bajar:
        now = datetime.now(UTC)
        missing = download(args.datos, symbols, now.date())
        failures = download_prices(BarStore(backend), symbols, now)
        print(f"Trimestres sin publicar: {', '.join(missing) or 'ninguno'}")
        print(f"Acciones sin velas: {len(failures)}" + "".join(f"\n- {f[:160]}" for f in failures))
        return 0
    trades = load_trades(args.datos)
    market = load_market(backend)
    if not trades or not market.days:
        print(f"No hay datos en {args.datos}: ejecuta antes con --bajar", file=sys.stderr)
        return 2
    text = report(market, signals(trades, sorted(market.full)), args.coste, args.final)
    if args.salida:
        args.salida.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
