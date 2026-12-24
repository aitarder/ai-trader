"""Estudio de directivos: ¿suben más las acciones del bot después de que sus directivos las compren?

Es información distinta del precio: los formularios 4 de la SEC, donde directivos y consejeros declaran en dos días
hábiles lo que compran o venden de su propia empresa. Gratis y desde 2006. Se leen de una copia pública en Hugging Face
(``DATASET``, licencia Apache-2.0) porque la SEC solo deja bajar sus archivos a quien se identifique con un contacto.

Dos pasos:

1. ``--bajar``: guarda en ``--datos`` las compras y ventas en bolsa (códigos P y S) de las acciones de
   ``config/scanner`` y sus velas diarias (Yahoo, con ``data.ingest``). Las velas que ya están no se vuelven a bajar.
2. Sin ``--bajar``: mide qué hizo cada acción después, frente a la media de todas las demás.

Reglas, fijadas ANTES de ver ningún resultado (cambiarlas después sería buscar el que salga bien):

- Cuentan consejeros y directivos (no quien solo tiene un 10 %), formularios 4 originales presentados como mucho 10
  días después de operar, y acciones ordinarias. La misma operación declarada por dos personas cuenta una vez. Fuera
  las de rutina: quien operó ese mismo mes en los tres años anteriores (Cohen, Malloy y Pomorski, 2012).
- Cuatro señales: ``compra`` (≥ 25.000 $ en un día), ``varios`` (≥ 2 directivos distintos en 30 días), ``jefe`` (la
  hace el CEO o el CFO) y ``ventas`` (≥ 3 directivos distintos vendiendo en 30 días; serviría para FRENAR compras).
  Tres plazos: 5, 20 y 60 sesiones. Son 12 pruebas, así que se exige mucho más que un t de 2.
- Sin mirar el futuro: muchos se presentan tras el cierre, así que se entra en la APERTURA de la sesión siguiente al
  día en que se publicó y se sale al cierre del plazo. Una señal nueva mientras se está dentro alarga el plazo.
- Resultado = rendimiento de la acción menos la media de todas en las mismas horas, menos ``--coste`` pb de ida y
  vuelta por operación (55: lo que paga el bot de verdad con sus tamaños, según ``tools/estudio_costes.py``).
- ``t`` sobre la media por acción y día en cartera, agrupando por día y con 10 días de autocorrelación
  (Driscoll-Kraay): muchas compras en el mismo desplome no cuentan como datos independientes.
- PASA si en el tramo de diseño (hasta 2016) gana tras costes con t ≥ 3 y en el de comprobación (2017-2022) vuelve a
  ganar con t ≥ 2. Desde 2023 está PRECINTADO, como el tramo OOS de ``config/data``: solo se abre con ``--final
  señal:plazo`` y una vez, para la que haya pasado.
- Control: ``DRAWS`` sorteos con las fechas de ``compra`` y acciones al azar. Su ``t`` tiene que salir con media ~0 y
  desviación ~1; si no, el método está mal.

Resultado del 24-12-2026: no pasa ninguna. La más cercana es ``jefe`` a 60 sesiones, +343 pb netos con t 2,2 hasta 2016
y +141 con t 0,9 en 2017-2022: no se distingue de la suerte. El tramo precintado sigue sin abrir.

Límites: las acciones son las grandes de HOY. Las empresas que se hundieron después de que sus directivos compraran no
están, y eso favorece a las compras: un resultado bueno aquí es necesario, no suficiente. Sin dividendos. Una empresa
que cambió de número en la SEC hace más de tres años (Google → Alphabet) solo cuenta desde el cambio.

Uso: ``python -m tools.estudio_directivos --datos <carpeta> [--bajar] [--final compra:20] [--salida informe.md]``
"""

from __future__ import annotations

import argparse
import bisect
import math
import random
import statistics
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl

from core.config import load_config
from core.contracts import AssetClass, Instrument
from core.files import utf8_output
from data.config import load_data_config
from data.store import BarStore, ParquetBackend
from tools.validar_todo import UniverseItem, UniverseSpec, download_universe

# Revisión fija: los mismos datos dan siempre el mismo resultado.
DATASET = (
    "hf://datasets/ZipLime/insider-trading@56fc3c1d2fc02eda5803ca0c5ce035ebded5e60f/data/transactions/**/*.parquet"
)
TRADES_FILE = "operaciones.parquet"
PRICES_FROM = date(2005, 12, 1)

MIN_VALUE = 25_000.0
MAX_DELAY_DAYS = 10
CLUSTER_DAYS = 30
HORIZONS = (5, 20, 60)
DESIGN_END = date(2016, 12, 31)
CHECK_END = date(2022, 12, 31)
LAGS = 10
DRAWS = 200
JUMP = 0.5  # un cambio diario mayor se enseña en el informe: puede ser un split sin ajustar
MIN_STOCKS = 50  # sesiones con menos acciones no sirven para calcular la media del mercado

_BOSS = r"(?i)chief exec|\bceo\b|chief financ|\bcfo\b"
_NOT_COMMON = r"(?i)\b(preferred|depositary|debentures?|senior notes?|bonds?|warrants?)\b"

Event = tuple[str, date]  # acción y día en que se publicó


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


def read_trades(symbols: Sequence[str], source: str = DATASET) -> pl.DataFrame:
    """Compras y ventas en bolsa de directivos y consejeros de esas empresas, con las columnas de ``Trade``."""
    rows = (
        pl.scan_parquet(source)
        .filter(
            pl.col("form_type") == "4",  # las correcciones (4/A) repiten lo ya contado
            pl.col("economic_type").is_in(["open_market_purchase", "open_market_sale"]),
            pl.concat_str("transaction_code", "acquired_disposed").is_in(["PA", "SD"]),
            pl.col("is_director") | pl.col("is_officer"),
            pl.col("price") > 0,
            pl.col("shares") > 0,
            pl.col("price_quality") != "implausible",
            ~pl.col("is_derivative"),
            ~pl.col("security_title").fill_null("").str.contains(_NOT_COMMON),
        )
        .select(
            "accession_number",
            "issuer_cik",
            "ticker",
            pl.max_horizontal(
                "filing_date", pl.col("knowledge_date").dt.convert_time_zone("America/New_York").dt.date()
            ).alias("filed"),
            pl.col("transaction_date").alias("traded"),
            pl.col("insider_cik").alias("owner"),
            pl.col("officer_title").fill_null("").str.contains(_BOSS).alias("boss"),
            pl.col("transaction_code").alias("code"),
            (pl.col("price") * pl.col("shares")).alias("value"),
        )
        .collect()
    )
    # La empresa se sigue por su número (CIK): así no se pierde lo de antes de cambiar de símbolo (FB → META) ni se
    # mezcla con otra que lo usó años atrás.
    recent = pl.col("filed") > pl.col("filed").max().dt.offset_by("-3y")
    companies = (
        rows.filter(recent)
        .filter(pl.col("ticker").is_in(list(symbols)))
        .select("issuer_cik", pl.col("ticker").alias("symbol"))
        .unique("issuer_cik")
    )
    delay = (pl.col("filed") - pl.col("traded")).dt.total_days()
    return (
        rows.join(companies, on="issuer_cik")
        .group_by("accession_number", "symbol", "filed", "owner", "code")
        .agg(pl.col("traded").max(), pl.col("boss").any(), pl.col("value").sum())
        .filter(delay.is_between(0, MAX_DELAY_DAYS))
        .sort("filed", "symbol", "accession_number", "owner", "code")
        .unique(["symbol", "traded", "code", "value"], keep="first", maintain_order=True)
        .select("symbol", "filed", "traded", "owner", "boss", "code", "value")
    )


def load_trades(folder: Path) -> list[Trade]:
    path = folder / TRADES_FILE
    return [Trade(*row) for row in pl.read_parquet(path).iter_rows()] if path.exists() else []


def download_prices(store: BarStore, symbols: Sequence[str], end: datetime) -> list[str]:
    """Velas diarias de las acciones que falten. Devuelve las que no se pudieron bajar."""
    have = {i.symbol for i in store.instruments()}
    items = tuple(UniverseItem(Instrument(s, AssetClass.STOCK), "yahoo", PRICES_FROM) for s in symbols if s not in have)
    if not items:
        return []
    spec = UniverseSpec(PRICES_FROM, items, ())
    return download_universe(spec, store, load_data_config(), end=end, log=lambda _line: None)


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


def signals(trades: Sequence[Trade]) -> dict[str, list[Event]]:
    useful = without_routine(trades)
    buys = [t for t in useful if t.code == "P"]
    return {
        "compra": _daily(buys),
        "varios": _clusters(buys, 2),
        "jefe": _daily(t for t in buys if t.boss),
        "ventas": _clusters([t for t in useful if t.code == "S"], 3),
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
        self.jumps: list[str] = []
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
                    if abs(full[i]) > JUMP:
                        self.jumps.append(f"{symbol} {self.days[i]} {full[i]:+.0%}")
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


def summary(trades: Sequence[Trade]) -> str:
    """Compras y ventas por año: para ver de un vistazo que no falta ningún tramo."""
    count: dict[tuple[int, str], int] = defaultdict(int)
    for t in trades:
        count[(t.filed.year, t.code)] += 1
    years = sorted({year for year, _ in count})
    return "\n".join(f"{y}: {count[(y, 'P')]} compras y {count[(y, 'S')]} ventas de directivos" for y in years)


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


def _periods(market: Market) -> tuple[tuple[date, date], tuple[date, date]]:
    """Diseño y comprobación."""
    return (market.days[0], DESIGN_END), (DESIGN_END + timedelta(days=1), CHECK_END)


def control(market: Market, events: Sequence[Event], sessions: int, seed: int = 7) -> list[tuple[float, float]]:
    """Media y desviación del ``t`` en cada tramo con las mismas fechas y acciones al azar."""
    rng, symbols = random.Random(seed), sorted(market.full)
    found: list[list[float]] = [[], []]
    for _ in range(DRAWS):
        drawn = sorted({(rng.choice(symbols), day) for _, day in events})
        for values, (start, end) in zip(found, _periods(market), strict=True):
            r = market.measure(drawn, sessions, start, end, 0.0)
            if not math.isnan(r.t):
                values.append(r.t)
    return [(statistics.fmean(v), statistics.pstdev(v)) if v else (math.nan, math.nan) for v in found]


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
        sign, cost = (-1, 0.0) if name == "ventas" else (1, cost_bp)
        for sessions in HORIZONS:
            design, check = (market.measure(events, sessions, a, b, cost, sign) for a, b in _periods(market))
            ok = passes(design, check)
            if ok:
                passed.append(f"{name}:{sessions}")
            text.append(f"| {name} | {sessions} | {_cells(design)} | {_cells(check)} | {'**sí**' if ok else 'no'} |")
    text += ["", f"Pasan: {', '.join(passed)}." if passed else "**No pasa ninguna.**", ""]
    text.append(f"Control ({DRAWS} sorteos de acciones al azar en las mismas fechas), t medio ± desviación:")
    for sessions in HORIZONS:
        cells = [f"{mean:+.2f} ± {deviation:.2f}" for mean, deviation in control(market, chosen["compra"], sessions)]
        text.append(f"- {sessions} sesiones: {cells[0]} en 2006-16 y {cells[1]} en 2017-22")
    text += ["", f"Cambios diarios de más del {JUMP:.0%}: {len(market.jumps)}. {'; '.join(market.jumps[:40])}"]
    for spec in final:
        name, _, sessions_text = spec.partition(":")
        sign, cost = (-1, 0.0) if name == "ventas" else (1, cost_bp)
        r = market.measure(chosen[name], int(sessions_text), CHECK_END + timedelta(days=1), market.days[-1], cost, sign)
        text += ["", f"Tramo precintado (desde 2023), {spec}: ops | bruto | neto | t = {_cells(r)}"]
    return "\n".join(text)


def main(argv: Sequence[str] | None = None) -> int:
    utf8_output()
    parser = argparse.ArgumentParser(prog="python -m tools.estudio_directivos", description=__doc__.splitlines()[0])
    parser.add_argument("--datos", type=Path, required=True, help="carpeta de los datos bajados")
    parser.add_argument("--bajar", action="store_true", help="baja lo que falte en vez de medir")
    parser.add_argument("--coste", type=float, default=55.0, help="pb de ida y vuelta por operación")
    parser.add_argument("--final", nargs="*", default=[], help="señal:plazo que abre el tramo precintado (una vez)")
    parser.add_argument("--salida", type=Path, default=None)
    args = parser.parse_args(argv)
    backend = ParquetBackend(args.datos / "velas", cache_bars=0)
    symbols = [str(s) for s in load_config("scanner")["fallback"]["stocks"]]
    if args.bajar:
        args.datos.mkdir(parents=True, exist_ok=True)
        read_trades(symbols).write_parquet(args.datos / TRADES_FILE)
        failures = download_prices(BarStore(backend), symbols, datetime.now(UTC))
        print(summary(load_trades(args.datos)))
        print(f"Acciones sin velas: {len(failures)}" + "".join(f"\n- {f[:160]}" for f in failures))
        return 0
    trades = load_trades(args.datos)
    market = load_market(backend)
    if not trades or not market.days:
        print(f"No hay datos en {args.datos}: ejecuta antes con --bajar", file=sys.stderr)
        return 2
    text = report(market, signals(trades), args.coste, args.final)
    if args.salida:
        args.salida.write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
