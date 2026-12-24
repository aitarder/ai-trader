"""Revisión semanal de las estrategias (banquillo y validación continua) con el diario y el motor de verdad.

Banquillo (``portfolio.strategy_bench``):

- Lee las operaciones cerradas del diario de paper (``engine_state/journal.jsonl``), netas de costes.
- Para la simulación de recuperación usa ``engine.backtest.run_backtest`` con SOLO esa estrategia, las velas del
  almacén y los mismos costes, riesgo y director que el backtest (sin banquillo: tiene que poder votar).
- Cada cambio va al diario como nota en lenguaje llano (la app y los avisos lo leen de ahí).

Validación continua (``portfolio.strategy_selection``, apagada por defecto): ``run_weekly_selection`` sube o baja el
peso del voto de cada estrategia con esas mismas operaciones, también con una nota por cambio.

``engine.live --bucle`` (solo paper) las llama sola con los mercados cerrados; solo trabajan una vez por semana.
A mano: ``python -m engine.strategy_bench_job`` (ver el estado del banquillo) o ``--forzar`` (revisarlo ya).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Collection, Sequence
from datetime import UTC, datetime
from pathlib import Path

from core.contracts import Instrument
from core.interfaces import BarReader
from data.sessions import SessionCalendar
from engine.backtest import run_backtest
from engine.journal import EngineJournal, MemoryJournal, Note, read_journal
from engine.strategy_roster import (
    CORE_IDS,
    active_ids,
    approved_params,
    build_strategy,
    read_validation_results,
    roster_settings,
    validation_results_path,
)
from portfolio.meta_label import samples_from_journal
from portfolio.strategy_bench import BenchConfig, BenchState, Simulator, describe, is_due, run_bench
from portfolio.strategy_selection import SelectionConfig, SelectionState, run_selection
from portfolio.strategy_selection import is_due as selection_is_due
from strategies.base_strategy import BaseStrategy
from strategies.params import resolve_params


def backtest_simulator(
    base_reader: BarReader,
    universe: Sequence[Instrument],
    capital: float,
    *,
    sessions: SessionCalendar | None = None,
    beat: Callable[[], None] | None = None,
) -> Simulator:
    """Simulador para el banquillo: backtest de una estrategia sola entre dos fechas → R neto de cada operación."""

    def simulate(strategy_id: str, start: datetime, end: datetime) -> list[float]:
        if beat is not None:
            beat()

        def build(reader: BarReader, uni: Sequence[Instrument]) -> list[BaseStrategy]:
            strategy = build_strategy(strategy_id, reader, uni, approved_params(roster_settings()[0], strategy_id))
            if strategy is None:
                raise ValueError(f"estrategia {strategy_id} desconocida: no se puede simular")
            return [strategy]

        result = run_backtest(
            base_reader=base_reader,
            universe=universe,
            start=start,
            end=end,
            capital=capital,
            strategies=build,
            sessions=sessions,
        )
        samples = samples_from_journal(result.decisions, result.fills)
        if beat is not None:
            beat()
        return [s.net_r for s in sorted(samples, key=lambda s: s.closed_at)]

    return simulate


def run_weekly_bench(
    *,
    journal_path: Path,
    voting: Collection[str],
    simulate: Simulator,
    now: datetime,
    cfg: BenchConfig | None = None,
    journal: EngineJournal | None = None,
    mode: str = "paper",
    force: bool = False,
) -> list[str]:
    """Revisa el banquillo si toca (o si ``force``). Devuelve los cambios en lenguaje llano y los apunta en
    ``journal``. Apagado (``enabled: false``) → no hace nada."""
    cfg = cfg if cfg is not None else BenchConfig.from_config()
    if not cfg.enabled:
        return []
    state = BenchState.load(cfg.state_path)
    if not force and not is_due(cfg, state, now):
        return []
    memory = read_journal(journal_path) if journal_path.exists() else MemoryJournal()
    samples = samples_from_journal(memory.decisions, memory.fills)
    _, changes = run_bench(samples, voting, cfg, now, simulate, state=state, force=True)
    texts = [describe(c) for c in changes]
    if journal is not None:
        for text in texts:
            journal.record_note(Note(now, text), mode)
    return texts


def validated_ids(now: datetime) -> set[str]:
    """Estrategias que han pasado la validación: las aprobadas en vigor y las ★ con algún último resultado bueno.

    El de una ★ solo cuenta si se validó con los parámetros con los que vota (``config/strategies``): la validación
    prueba por defecto otros (los de I3), y que pasen esos no dice nada de los que están operando."""
    path, veto_hours = roster_settings()
    results = read_validation_results(validation_results_path(path))
    stars = {
        sid
        for sid in CORE_IDS
        if any(r["passed"] and r.get("params") == resolve_params(sid, None) for r in results.get(sid, {}).values())
    }
    return stars | set(active_ids(path, now, veto_hours))


def run_weekly_selection(
    *,
    journal_path: Path,
    now: datetime,
    cfg: SelectionConfig | None = None,
    approved: Collection[str] | None = None,
    journal: EngineJournal | None = None,
    mode: str = "paper",
) -> list[str]:
    """Validación continua si toca: cambia el peso de las estrategias según sus operaciones cerradas y lo apunta.

    Una que no ha pasado la validación solo puede bajar (``approved``: por defecto, ``validated_ids``). Apagada
    (``enabled: false``) → no hace nada."""
    cfg = cfg if cfg is not None else SelectionConfig.from_config()
    if not cfg.enabled:
        return []
    state = SelectionState.load(cfg.state_path)
    if cfg.every_n_trades == 0 and not selection_is_due(cfg, state, now, 0):
        return []
    memory = read_journal(journal_path) if journal_path.exists() else MemoryJournal()
    samples = samples_from_journal(memory.decisions, memory.fills)
    ids = approved if approved is not None else validated_ids(now)
    _, changes = run_selection(samples, ids, cfg, now, state=state)
    texts = [
        f"El voto de {c['strategy']} pesa ahora x{c['to']:.2f} (antes x{c['from']:.2f}): {c['reason']}" for c in changes
    ]
    if journal is not None:
        for text in texts:
            journal.record_note(Note(now, text), mode)
    return texts


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Banquillo de estrategias en mala racha")
    parser.add_argument("--forzar", action="store_true", help="revisar ya, aunque no haya pasado la semana")
    args = parser.parse_args(argv)
    cfg = BenchConfig.from_config()
    if args.forzar:
        from data.config import load_data_config
        from data.store import BarStore, PointInTimeReader
        from engine.live import LiveConfig
        from engine.runner import EngineConfig
        from engine.strategy_roster import default_strategies
        from engine.timeframes import TimeframeRoutedBackend
        from risk.limits import load_risk_limits

        live = LiveConfig.from_config()
        data_config = load_data_config()
        routes = TimeframeRoutedBackend(Path(live.store_path or data_config.store_path))
        routes.set_assets(live.assets)
        reader = PointInTimeReader(BarStore(routes))
        engine_config = EngineConfig.from_config()
        capital = engine_config.allocated_capital or load_risk_limits().allocated_capital
        voting = [s.strategy_id for s in default_strategies(reader, live.universe)]
        texts = run_weekly_bench(
            journal_path=engine_config.journal_path or Path("engine_state/journal.jsonl"),
            voting=voting,
            simulate=backtest_simulator(reader, live.universe, capital, sessions=data_config.sessions),
            now=datetime.now(UTC),
            cfg=BenchConfig(**{**{k: getattr(cfg, k) for k in cfg.__dataclass_fields__}, "enabled": True}),
            force=True,
        )
        print("\n".join(texts) or "Sin cambios.")
    state = BenchState.load(cfg.state_path)
    print("Banquillo " + ("encendido" if cfg.enabled else "APAGADO (config/strategy_bench: enabled)"))
    print(f"Última revisión: {state.last_run_at.isoformat(timespec='minutes') if state.last_run_at else 'nunca'}")
    for sid, line in sorted(state.last_report.items()):
        print(f"- {sid}: {line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
