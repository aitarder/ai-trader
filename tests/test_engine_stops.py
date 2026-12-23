"""Motor con el stop del broker (decisión #29, S15): sin cierres duplicados, respaldo trailing y estado guardado."""

from __future__ import annotations

from datetime import timedelta

import pytest

from backtest_and_sim.sim_broker import SimBroker
from core.contracts import Bar, Direction, StopKind
from engine.journal import MemoryJournal
from engine.runner import Engine
from engine.state import EngineState, PendingOrder, StopInfo
from tests.helpers_engine import T0, make_bars, stock
from tests.test_engine_review import avail, sim_world

AAA = stock("AAA")
LONG, SHORT = Direction.LONG, Direction.SHORT


def run(
    closes: list[float], *, broker_stops: bool, kind: StopKind, wicks: dict[int, tuple[float, float]] | None = None
) -> tuple[Engine, SimBroker, MemoryJournal]:
    bars = make_bars(AAA, closes)
    for i, (high, low) in (wicks or {}).items():
        b = bars[i]
        bars[i] = Bar(AAA, b.timestamp, b.available_at, b.open, high, low, b.close, b.volume)
    engine, broker, journal = sim_world(
        bars, {T0 + timedelta(days=3): Direction.LONG}, [AAA], broker_stops=broker_stops, stop_kind=kind
    )
    for i in range(len(closes)):
        engine.step(avail(i))
    return engine, broker, journal


# --------------------------------------------------------------------------------------------- StopInfo


def test_fixed_stop_info_is_unchanged() -> None:
    stop = StopInfo(LONG, 0.05)
    assert stop.level(100.0) == pytest.approx(95.0) and stop.hit(100.0, 95.0) and not stop.hit(100.0, 95.1)
    assert stop.advanced(100.0, 150.0) is stop


def test_trailing_stop_info_follows_the_best_close() -> None:
    stop = StopInfo(LONG, 0.05, StopKind.TRAILING)
    assert stop.level(100.0) == pytest.approx(95.0)  # sin mejor cierre aún: como el fijo
    stop = stop.advanced(100.0, 120.0)
    assert stop.level(100.0) == pytest.approx(114.0) and stop.hit(100.0, 113.0)
    assert stop.advanced(100.0, 110.0) is stop  # un cierre peor no baja el nivel
    short = StopInfo(SHORT, 0.05, StopKind.TRAILING).advanced(100.0, 80.0).advanced(100.0, 90.0)
    assert short.level(100.0) == pytest.approx(84.0)


def test_trailing_level_survives_a_split_because_it_is_a_ratio() -> None:
    stop = StopInfo(LONG, 0.05, StopKind.TRAILING).advanced(400.0, 440.0)  # +10 %
    assert stop.level(100.0) == pytest.approx(100.0 * 1.1 * 0.95)  # tras un 4×1 el precio medio es 100


def test_state_round_trip_and_old_files_load_as_fixed() -> None:
    state = EngineState(allocated_capital=1_000.0)
    state.stops[AAA] = StopInfo(LONG, 0.05, StopKind.TRAILING, 1.12)
    state.pending[AAA] = PendingOrder(T0, LONG, 5, 100.0, 0.05, StopKind.TRAILING)
    again = EngineState.from_dict(state.to_dict())
    assert again.stops[AAA] == StopInfo(LONG, 0.05, StopKind.TRAILING, 1.12)
    assert again.pending[AAA].stop_kind is StopKind.TRAILING
    data = state.to_dict()
    for entry in data["stops"]:
        del entry["kind"], entry["best_ratio"]
    for entry in data["pending"]:
        del entry["stop_kind"]
    old = EngineState.from_dict(data)
    assert old.stops[AAA] == StopInfo(LONG, 0.05) and old.pending[AAA].stop_kind is StopKind.FIXED


# ------------------------------------------------------------------------------------- motor + simulador


def test_the_broker_stop_closes_once_and_the_engine_does_not_duplicate_it() -> None:
    closes = [100.0] * 6 + [93.0] * 6  # la vela 6 abre ~100 y cierra 93: cruza el stop del 5 %
    engine, broker, journal = run(closes, broker_stops=True, kind=StopKind.FIXED, wicks={6: (100.5, 92.0)})
    entry, stop_fill = journal.fills
    assert entry.quantity > 0 and stop_fill.quantity == -entry.quantity
    assert stop_fill.filled_at == T0 + timedelta(days=6) and stop_fill.price == pytest.approx(entry.price * 0.95)
    assert any("stop fixed ejecutado en el broker" in n.message for n in journal.notes)
    assert not [d for d in journal.decisions if d.verdict.proposal.reason.startswith("stop:")]
    assert engine.stops == {} and broker.state(avail(11)).positions == ()
    assert len(journal.fills) == 2  # ni segundo cierre ni entrada fantasma
    assert not any("sin orden pendiente" in n.message for n in journal.notes)


def test_the_broker_stop_executes_even_on_a_wick_the_engine_would_ignore() -> None:
    engine, broker, journal = run([100.0] * 12, broker_stops=True, kind=StopKind.FIXED, wicks={6: (101.0, 90.0)})
    assert len(journal.fills) == 2 and journal.fills[1].quantity < 0  # con solo el respaldo del motor no cerraba


def test_engine_backup_enforces_the_trailing_level_when_the_broker_has_no_stop() -> None:
    closes = [100.0] * 5 + [110.0, 120.0, 130.0, 120.0, 118.0, 118.0, 118.0]  # sube y devuelve un 9 % desde 130
    engine, broker, journal = run(closes, broker_stops=False, kind=StopKind.TRAILING)
    stops = [d for d in journal.decisions if d.verdict.proposal.reason.startswith("stop:")]
    assert len(stops) == 1 and "trailing" in stops[0].verdict.proposal.reason
    assert journal.fills[-1].quantity < 0


def test_with_a_fixed_stop_the_same_path_does_not_close() -> None:
    closes = [100.0] * 5 + [110.0, 120.0, 130.0, 120.0, 118.0, 118.0, 118.0]
    engine, broker, journal = run(closes, broker_stops=False, kind=StopKind.FIXED)
    assert len(journal.fills) == 1


def test_trailing_state_is_kept_between_steps() -> None:
    closes = [100.0] * 5 + [110.0, 120.0, 130.0, 130.0]
    engine, broker, journal = run(closes, broker_stops=False, kind=StopKind.TRAILING)
    stop = engine.stops[AAA]
    assert stop.kind is StopKind.TRAILING and stop.best_ratio is not None and stop.best_ratio > 1.2


def test_journal_keeps_the_stop_kind_of_the_proposal() -> None:
    from engine.journal import proposal_from_dict, proposal_to_dict
    from tests.helpers_engine import FakeDirector, memory_reader

    director = FakeDirector(memory_reader(make_bars(AAA, [100.0] * 3)), stop_kind=StopKind.TRAILING)
    proposal = director._proposal(AAA, LONG, [], T0, "x")
    data = proposal_to_dict(proposal)
    assert data["stop_kind"] == "trailing" and proposal_from_dict(data) == proposal
    del data["stop_kind"]  # diarios antiguos
    assert proposal_from_dict(data).stop_kind is StopKind.FIXED


def test_breakeven_floor_keeps_the_level_at_the_entry() -> None:
    """Tras la salida parcial el nivel que ve la app no queda por debajo de la entrada, como en el broker."""
    long = StopInfo(LONG, 0.05, StopKind.TRAILING, 1.02, breakeven=True)
    assert long.level(100.0) == 100.0
    assert long.advanced(100.0, 120.0).advanced(100.0, 110.0).level(100.0) == pytest.approx(114.0)
    assert StopInfo(SHORT, 0.05, StopKind.TRAILING, 0.98, breakeven=True).level(100.0) == 100.0
    state = EngineState(allocated_capital=1_000.0)
    state.stops[AAA] = long
    assert EngineState.from_dict(state.to_dict()).stops[AAA] == long


def test_the_engine_tells_the_broker_the_best_ratio(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[float] = []
    monkeypatch.setattr(
        SimBroker, "note_trailing_best", lambda self, instrument, best_ratio: seen.append(best_ratio), raising=False
    )
    closes = [100.0] * 5 + [110.0, 120.0, 119.0]
    engine, _, _ = run(closes, broker_stops=True, kind=StopKind.TRAILING)
    assert seen and seen == sorted(seen) and seen[-1] == engine.stops[AAA].best_ratio
