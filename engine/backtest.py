"""Backtest completo con el mismo motor que opera en paper/real.

Uso: ``python -m engine.backtest --desde 2015-01-01 [--hasta 2024-12-31] [--simbolos SPY QQQ ...]
[--capital 10000] [--acciones acciones.csv] [--salida runs/mi_prueba]``

- Datos: almacén Parquet de ``data/`` (``config/data``: ``store_path``). Velas anteriores a ``--desde`` se usan
  solo como historia (calentamiento de indicadores); las decisiones empiezan en ``--desde``.
- Reloj: cada instante en que se publica una vela nueva de algún activo (``available_at``), en orden.
- Acciones corporativas (C3): CSV de ``--acciones`` o ``corporate_actions_path`` de ``config/data``. Estrategias y
  director ven precios ajustados point-in-time; el simulador ejecuta a precios reales y ajusta posiciones.
- Piezas reales: estrategias ★ (C2), ``VotingDirector`` (S2), ``RiskEngine`` + ``CostModel`` + ``KillSwitch`` (S1)
  y ``SimBroker`` (S3). Estrategias y director leen del mismo ``GuardedReader`` (ajustado si hay acciones
  corporativas); el ``SimBroker``, de otro también vigilado pero sin ajustar (precios reales).
- Salida (``--salida``, por defecto ``runs/backtest-<fecha>``): ``journal.jsonl`` (diario completo),
  ``equity.csv`` (curva diaria), ``engine_state.json`` (estado final; nunca el del modo paper/live).

El kill-switch del backtest es propio de la prueba: si salta por drawdown, sigue activo hasta el final (igual que
en real, donde solo una persona lo quita) y no afecta al kill-switch real.
"""

from __future__ import annotations

import argparse
import bisect
import csv
import math
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from pathlib import Path

from backtest_and_sim.sim_broker import SimBroker
from core.contracts import Bar, DecisionRecord, Direction, Fill, Instrument, RiskDecision
from core.files import utf8_output
from core.interfaces import BarReader, CostEstimator
from data.config import load_data_config
from data.corporate_actions import AdjustedReader, CorporateActionSource, MemoryCorporateActions, load_actions_csv
from data.sessions import SessionCalendar
from data.store import BarStore, ParquetBackend, PointInTimeReader
from engine.clock import GuardedReader
from engine.delisting import DelistingSource
from engine.journal import EquityPoint, JsonlJournal, MemoryJournal, Note
from engine.runner import Engine, EngineConfig
from engine.strategy_roster import core_strategies
from engine.strategy_roster import default_strategies as roster_default_strategies
from execution.order_style import OrderStyle
from portfolio.director import VotingDirector
from portfolio.params import PortfolioParams
from risk.costs import CostModel
from risk.entry_filters import EntryFilters
from risk.kill_switch import KillSwitch
from risk.limits import RiskLimits, load_risk_limits
from risk.risk_engine import RiskEngine
from risk.vol_target import PortfolioVolTarget
from strategies.base_strategy import BaseStrategy
from validation.config import load_validation_settings
from validation.report import build_report


def default_strategies(reader: BarReader, universe: Sequence[Instrument]) -> list[BaseStrategy]:
    """Estrategias de paper y real: las 3 ★ + las aprobadas por la validación en vigor (``engine.strategy_roster``).
    El backtest no las usa (``core_strategies``): tiene que ser reproducible."""
    return roster_default_strategies(reader, universe)


@dataclass(frozen=True, slots=True)
class BacktestResult:
    """Lo que sale de un backtest (formato que pide ``validation/``)."""

    start: datetime
    end: datetime
    initial_equity: float
    equity_curve: list[tuple[datetime, float]]  # una por paso del motor
    daily_equity: list[tuple[datetime, float]]  # última equity de cada día UTC
    fills: list[Fill]
    decisions: list[DecisionRecord]
    kill_switch_active: bool
    output_dir: Path | None
    broker_stops: int = 0  # stops que ejecutó el broker (decisión #29); los del motor van en ``decisions``


def step_times(reader: BarReader, universe: Sequence[Instrument], start: datetime, end: datetime) -> list[datetime]:
    """Instantes de publicación de velas en ``[start, end]``. Saber CUÁNDO llega una vela no revela su contenido."""
    times: set[datetime] = set()
    for instrument in universe:
        for bar in reader.latest(instrument, as_of=end, count=10**9):
            if start <= bar.available_at <= end:
                times.add(bar.available_at)
    return sorted(times)


class PreloadedReader:
    """``BarReader`` que carga UNA vez las velas del universo hasta ``end`` y responde con búsqueda binaria.

    ``PointInTimeReader`` relee el Parquet entero en cada ``latest``: con un almacén en disco eso era ~95 % del
    tiempo del backtest (no el Monte Carlo) y crecía con el cuadrado de la historia. Devuelve exactamente lo
    mismo que el lector de abajo (las velas con ``available_at <= as_of``, las ``count`` últimas por cierre) y el
    ``GuardedReader`` de encima sigue vigilando el reloj, así que no abre ninguna puerta al futuro.
    """

    def __init__(self, inner: BarReader, universe: Sequence[Instrument], end: datetime) -> None:
        if getattr(inner, "adjusted", False) is True:
            # Precargar un lector AJUSTADO a ``end`` fijaría los ajustes conocidos al final del backtest: cada día
            # vería splits y dividendos futuros (look-ahead). Se precarga el lector sin ajustar y se ajusta encima
            # con ``data.corporate_actions.AdjustedReader``.
            raise ValueError("PreloadedReader necesita un lector SIN ajustar (ajusta encima con AdjustedReader)")
        self._inner = inner
        self._end = end
        self._bars: dict[Instrument, list[Bar]] = {}
        self._avail: dict[Instrument, list[datetime] | None] = {}
        for instrument in universe:
            bars = inner.latest(instrument, as_of=end, count=10**9)
            avail = [b.available_at for b in bars]
            monotonic = all(a <= b for a, b in zip(avail, avail[1:], strict=False))
            self._bars[instrument] = bars
            self._avail[instrument] = avail if monotonic else None

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
        if count <= 0:
            raise ValueError("count debe ser positivo")
        bars = self._bars.get(instrument)
        if bars is None or as_of > self._end:
            return self._inner.latest(instrument, as_of=as_of, count=count)
        avail = self._avail[instrument]
        if avail is None:  # retrasos que cambian el orden: filtro lineal, igual que el lector de abajo
            return [b for b in bars if b.available_at <= as_of][-count:]
        k = bisect.bisect_right(avail, as_of)
        return bars[max(0, k - count) : k]


def daily_last(curve: Sequence[tuple[datetime, float]]) -> list[tuple[datetime, float]]:
    """Última equity de cada día UTC, fechada en ese instante."""
    by_day: dict[date, tuple[datetime, float]] = {}
    for at, equity in curve:
        by_day[at.astimezone(UTC).date()] = (at, equity)
    return [by_day[d] for d in sorted(by_day)]


StrategiesArg = Sequence[BaseStrategy] | Callable[[BarReader, Sequence[Instrument]], Sequence[BaseStrategy]]


def run_backtest(
    *,
    base_reader: BarReader,
    universe: Sequence[Instrument],
    start: datetime,
    end: datetime,
    capital: float,
    limits: RiskLimits | None = None,
    costs: CostEstimator | None = None,
    output_dir: Path | None = None,
    config: EngineConfig | None = None,
    broker_reader: BarReader | None = None,
    actions: CorporateActionSource | None = None,
    director_params: PortfolioParams | None = None,
    broker_stops: bool = True,
    sessions: SessionCalendar | None = None,
    delistings: DelistingSource | None = None,
    strategies: StrategiesArg | None = None,
    order_style: OrderStyle | None = None,
) -> BacktestResult:
    """Ejecuta un backtest y devuelve el resultado. Sin ``output_dir`` no escribe nada en disco.

    ``base_reader``: velas SIN ajustar del almacén; es lo que ven estrategias y director (ajustado encima si hay
    ``actions``).
    ``delistings``: deslistados (S13, p. ej. ``engine.delisting.UniverseDelistings`` sobre el universo de C16/C17):
    el motor cierra esas posiciones al precio de baja y deja de decidir sobre ellas.
    ``director_params``: parámetros del director (por defecto, los de ``config/portfolio``).
    ``broker_stops``: el simulador deja un stop vivo por entrada, como el broker real (decisión #29); ``False`` para
    que ``validation/`` compare con y sin él.
    ``sessions``: calendario de sesiones (decisión #32): una vela diaria solo se descarta por tardía si la siguiente
    sesión de su mercado ya abrió. El CLI pasa el de ``config/data``; sin él, regla por periodos.
    ``broker_reader``: precios reales para ejecutar y valorar (sin ajustar); por defecto, ``base_reader``.
    ``actions`` (C3): splits y dividendos. Con ellos, ``base_reader`` debe ir SIN ajustar: estrategias y director
    leen precios ajustados point-in-time (cada paso, con lo conocido en ese paso) y el simulador ejecuta a precios
    reales y aplica splits y dividendos a las posiciones.
    ``strategies``: estrategias a usar. ``None`` = las ★ de siempre (``default_strategies``). Puede ser una lista ya
    construida o una función ``(reader, universe) -> estrategias``; esta última recibe el lector del motor (con
    guarda y ajuste point-in-time), que es lo correcto cuando la estrategia lee precios por su cuenta.
    ``order_style``: estilo de las órdenes (S31); por defecto, el de ``config/execution``.
    """
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("start y end deben llevar zona horaria")
    if start >= end:
        raise ValueError("--desde debe ser anterior a --hasta")
    limits = limits or load_risk_limits()
    costs = costs or CostModel.from_config()
    base_cfg = config or EngineConfig.from_config()
    engine_cfg = EngineConfig(
        lookback_bars=base_cfg.lookback_bars,
        enforce_stops=base_cfg.enforce_stops,
        pending_order_timeout=base_cfg.pending_order_timeout,
        state_path=output_dir / "engine_state.json" if output_dir else None,
        reentry_cooldown_hours=base_cfg.reentry_cooldown_hours,
        direction_pause_stops=base_cfg.direction_pause_stops,
        earnings_blackout_days=base_cfg.earnings_blackout_days,
    )

    raw = PreloadedReader(base_reader, universe, end)
    if actions is not None:
        reader = GuardedReader(AdjustedReader(raw, actions))
        exec_raw = PreloadedReader(broker_reader, universe, end) if broker_reader is not None else raw
        exec_reader = GuardedReader(exec_raw)
    else:
        reader = GuardedReader(raw)
        exec_reader = (
            GuardedReader(PreloadedReader(broker_reader, universe, end)) if broker_reader is not None else reader
        )
    if strategies is None:
        chosen: Sequence[BaseStrategy] = core_strategies(reader, universe)
    elif callable(strategies):
        chosen = strategies(reader, universe)
    else:
        chosen = strategies
    kill_switch = KillSwitch()
    memory = MemoryJournal()
    disk = JsonlJournal(output_dir / "journal.jsonl", durable=False) if output_dir else None
    if disk is not None and disk.path.exists():
        raise FileExistsError(f"{disk.path} ya existe: usa otra carpeta de salida")
    journal = _Tee(memory, disk)
    broker = SimBroker(
        exec_reader,
        costs,
        initial_cash=capital,
        actions=actions,
        broker_stops=broker_stops,
        order_style=order_style or OrderStyle.from_config(),  # S31: apagado por defecto
    )
    engine = Engine(
        reader=reader,
        universe=universe,
        strategies=chosen,
        director=VotingDirector(reader, costs, director_params, allow_short=limits.allow_short),
        risk=RiskEngine(
            limits,
            costs,
            kill_switch,
            vol_target=PortfolioVolTarget(reader),
            entry_filters=EntryFilters(reader, universe),
        ),
        broker=broker,
        journal=journal,
        kill_switch=kill_switch,
        allocated_capital=capital,
        mode="backtest",
        config=engine_cfg,
        other_readers=(exec_reader,) if exec_reader is not reader else (),
        sessions=sessions,
        delistings=delistings,
    )
    times = step_times(broker_reader or base_reader, universe, start, end)
    if not times:
        raise ValueError("no hay velas en el periodo pedido")
    try:
        for now in times:
            engine.step(now)
    finally:
        if disk is not None:
            disk.close()

    curve = [(p.at, p.equity) for p in memory.equity]
    daily = daily_last(curve)
    if output_dir is not None:
        with (output_dir / "equity.csv").open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["at", "equity"])
            writer.writerows((at.isoformat(), f"{eq:.6f}") for at, eq in daily)
    return BacktestResult(
        start=times[0],
        end=times[-1],
        initial_equity=capital,
        equity_curve=curve,
        daily_equity=daily,
        fills=memory.fills,
        decisions=memory.decisions,
        kill_switch_active=kill_switch.active,
        output_dir=output_dir,
        broker_stops=sum(1 for n in memory.notes if n.message.startswith("stop ") and "en el broker" in n.message),
    )


class _Tee:
    """Escribe en el diario en memoria y, si hay, en el de disco."""

    def __init__(self, memory: MemoryJournal, disk: JsonlJournal | None) -> None:
        self._targets: list[MemoryJournal | JsonlJournal] = [memory] if disk is None else [memory, disk]

    def record(self, record: DecisionRecord) -> None:
        for t in self._targets:
            t.record(record)

    def record_fill(self, fill: Fill, mode: str) -> None:
        for t in self._targets:
            t.record_fill(fill, mode)

    def record_equity(self, point: EquityPoint, mode: str) -> None:
        for t in self._targets:
            t.record_equity(point, mode)

    def record_note(self, note: Note, mode: str) -> None:
        for t in self._targets:
            t.record_note(note, mode)


def summary(result: BacktestResult) -> str:
    """Resumen legible del backtest (equity, drawdown, ejecuciones, costes). No es una validación: el informe
    oficial (aprobado/rechazado) es el de ``validation_summary``."""
    final = result.daily_equity[-1][1] if result.daily_equity else result.initial_equity
    peak, max_dd = result.initial_equity, 0.0
    for _, eq in result.daily_equity:
        peak = max(peak, eq)
        max_dd = max(max_dd, 1 - eq / peak)
    # En segundos, no en días: un periodo de menos de 24 h daba 0 días y la potencia desbordaba (OverflowError).
    years = max((result.end - result.start).total_seconds() / (365.25 * 86_400), 1e-9)
    try:
        cagr = (final / result.initial_equity) ** (1 / years) - 1 if final > 0 else -1.0
    except OverflowError:
        cagr = math.inf  # periodo demasiado corto para anualizar: se muestra solo la equity final
    costs = sum(f.costs for f in result.fills)
    counts: dict[str, int] = {}
    for d in result.decisions:
        key = f"{d.verdict.proposal.direction.value}/{d.verdict.decision.value}"
        counts[key] = counts.get(key, 0) + 1
    entries = sum(
        1
        for d in result.decisions
        if d.verdict.proposal.direction is not Direction.FLAT and d.verdict.decision is not RiskDecision.BLOCK
    )
    stops = sum(1 for d in result.decisions if d.verdict.proposal.reason.startswith("stop:")) + result.broker_stops
    lines = [
        f"Backtest {result.start.date()} → {result.end.date()} ({years:.1f} años)",
        f"Equity: {result.initial_equity:,.2f} → {final:,.2f} ({final / result.initial_equity - 1:+.2%}, "
        f"anual {cagr:+.2%})"
        if math.isfinite(cagr)
        else f"Equity final {final:,.2f}",
        f"Drawdown máximo (diario): {max_dd:.2%}",
        f"Ejecuciones: {len(result.fills)} · entradas aprobadas: {entries} · cierres por stop: {stops}",
        f"Costes pagados: {costs:,.2f}",
        "Decisiones: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())),
        f"Kill-switch al final: {'ACTIVO' if result.kill_switch_active else 'inactivo'}",
    ]
    if result.output_dir is not None:
        lines.append(f"Diario y curva en: {result.output_dir}")
    return "\n".join(lines)


def validation_summary(result: BacktestResult, universe: Sequence[Instrument]) -> str:
    """Informe de ``validation/`` (C4) sobre la curva diaria y las ejecuciones del backtest. Un solo backtest no
    es un walk-forward, así que suspende si la configuración de ``validation/`` lo exige (es lo correcto)."""
    settings = load_validation_settings()
    try:
        report = build_report(
            result.daily_equity,
            result.fills,
            periods_per_year=settings.periods_per_year_for(i.asset_class for i in universe),
            thresholds=settings.thresholds,
        )
    except ValueError as exc:  # p. ej. curva demasiado corta para calcular métricas
        return f"Informe de validation/: no se puede calcular ({exc})"
    return report.summary()


def suspicious_jumps(
    reader: BarReader, universe: Sequence[Instrument], end: datetime, max_abs_return: float
) -> list[str]:
    """Saltos de cierre a cierre por encima de ``max_abs_return`` (``config/data``: ``cleaning``).

    Un split sin su acción corporativa (C3) parece un desplome, dispara stops y kill-switch y el resultado del
    backtest no vale. Pásale un lector ajustado para que solo salgan los saltos que ninguna acción explica.
    """
    found: list[str] = []
    for instrument in universe:
        bars = reader.latest(instrument, as_of=end, count=10**9)
        for prev, cur in zip(bars, bars[1:], strict=False):
            if abs(cur.close / prev.close - 1) > max_abs_return:
                found.append(f"{instrument.symbol} {cur.timestamp.date()} ({cur.close / prev.close - 1:+.0%})")
    return found


def _parse_day(value: str) -> datetime:
    return datetime.combine(date.fromisoformat(value), time(0), tzinfo=UTC)


def main(argv: Sequence[str] | None = None) -> int:
    utf8_output()
    parser = argparse.ArgumentParser(prog="python -m engine.backtest", description="Backtest completo del motor")
    parser.add_argument("--desde", required=True, type=_parse_day, help="primer día de decisiones (AAAA-MM-DD)")
    parser.add_argument("--hasta", type=_parse_day, default=None, help="último día (por defecto, hoy)")
    parser.add_argument("--simbolos", nargs="*", default=None, help="símbolos del almacén (por defecto, todos)")
    parser.add_argument("--capital", type=float, default=None, help="capital asignado (por defecto, risk_limits)")
    parser.add_argument("--salida", type=Path, default=None, help="carpeta de resultados")
    parser.add_argument("--store", type=Path, default=None, help="almacén Parquet (por defecto, config/data)")
    parser.add_argument(
        "--acciones",
        type=Path,
        default=None,
        help="CSV de splits y dividendos (por defecto, corporate_actions_path de config/data si existe)",
    )
    args = parser.parse_args(argv)
    # Errores del usuario: mensaje claro (sin traceback) y antes de crear la carpeta de salida.
    if args.hasta is not None and args.hasta < args.desde:
        print("--hasta no puede ser anterior a --desde", file=sys.stderr)
        return 2
    if args.capital is not None and not (math.isfinite(args.capital) and args.capital > 0):
        print("--capital debe ser un número positivo", file=sys.stderr)
        return 2

    data_config = load_data_config()
    store_path = args.store or data_config.store_path
    store = BarStore(ParquetBackend(store_path))
    instruments = store.instruments()
    if args.simbolos:
        wanted = set(args.simbolos)
        instruments = [i for i in instruments if i.symbol in wanted]
        missing = wanted - {i.symbol for i in instruments}
        if missing:
            print(f"No están en el almacén {store_path}: {', '.join(sorted(missing))}", file=sys.stderr)
            return 2
    if not instruments:
        print(f"El almacén {store_path} está vacío: descarga datos con data/ primero.", file=sys.stderr)
        return 2

    # C3: estrategias y director con precios ajustados point-in-time; simulador con precios reales.
    actions_path = args.acciones or data_config.corporate_actions_path
    if args.acciones is not None and not args.acciones.exists():
        print(f"No existe el archivo de acciones corporativas {args.acciones}", file=sys.stderr)
        return 2
    if actions_path is not None and actions_path.exists():
        try:
            actions: MemoryCorporateActions = load_actions_csv(
                actions_path, store.instruments(), sessions=data_config.sessions
            )
        except ValueError as exc:
            print(f"Acciones corporativas no válidas: {exc}", file=sys.stderr)
            return 2
        print(f"Acciones corporativas: {actions_path}", file=sys.stderr)
    else:
        actions = MemoryCorporateActions()
        print(
            f"AVISO: no hay archivo de acciones corporativas ({actions_path}): los precios NO se ajustan por splits "
            "ni dividendos; con acciones que hayan tenido splits el backtest no es fiable.",
            file=sys.stderr,
        )
    reader = PointInTimeReader(store)
    end = args.hasta.replace(hour=23, minute=59, second=59) if args.hasta else datetime.now(UTC)
    limits = load_risk_limits()
    engine_capital = EngineConfig.from_config().allocated_capital  # config/engine; None = el de risk_limits
    capital = args.capital or engine_capital or limits.allocated_capital
    # Solo para avisar (no decide nada): saltos que siguen ahí con todo lo conocido al final.
    jumps = suspicious_jumps(AdjustedReader(reader, actions), instruments, end, data_config.max_abs_return)
    if jumps:
        print(
            "AVISO: saltos sospechosos sin acción corporativa que los explique (¿falta un split en el CSV?); "
            "el resultado NO es fiable: " + ", ".join(jumps[:20]) + (" ..." if len(jumps) > 20 else ""),
            file=sys.stderr,
        )
    out = args.salida or Path("runs") / f"backtest-{datetime.now(UTC):%Y%m%d-%H%M%S}"
    out.mkdir(parents=True, exist_ok=True)
    try:
        result = run_backtest(
            base_reader=reader,
            universe=instruments,
            start=args.desde,
            end=end,
            capital=capital,
            limits=limits,
            output_dir=out,
            actions=actions,
            sessions=data_config.sessions,
        )
    except ValueError as exc:  # p. ej. ninguna vela entre --desde y --hasta
        print(f"No se pudo lanzar el backtest: {exc}", file=sys.stderr)
        return 2
    print(summary(result))
    print(validation_summary(result, instruments))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
