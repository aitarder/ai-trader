"""S17 (decisión #31): splits en real. El motor ajusta sus órdenes pendientes y cuadra la posición con el broker;
si no cuadra, el activo no opera ese día y queda un aviso en el diario. Broker falso (``FakeSimBroker``)."""

from __future__ import annotations

from datetime import datetime, timedelta

from core.contracts import Direction
from data.corporate_actions import ActionKind, CorporateAction, MemoryCorporateActions
from engine.clock import GuardedReader
from engine.journal import MemoryJournal
from engine.runner import Engine, EngineConfig
from engine.state import PendingOrder
from tests.helpers_engine import (
    T0,
    FakeCosts,
    FakeDirector,
    FakeKillSwitch,
    FakeRisk,
    FakeSimBroker,
    ScriptedStrategy,
    make_bars,
    memory_reader,
    step_times,
    stock,
)

AAA = stock("AAA")
CLOSES = [100.0] * 12


def build(ratio: float = 2.0, split_day: int = 6) -> tuple[Engine, FakeSimBroker, MemoryJournal, list[datetime]]:
    bars = make_bars(AAA, CLOSES)
    reader = GuardedReader(memory_reader(bars))
    kill = FakeKillSwitch()
    broker = FakeSimBroker(reader, FakeCosts(), 10_000.0)
    journal = MemoryJournal()
    effective = T0 + timedelta(days=split_day) - timedelta(hours=12)
    actions = MemoryCorporateActions([CorporateAction(AAA, ActionKind.SPLIT, effective, effective, ratio)])
    engine = Engine(
        reader=reader,
        universe=[AAA],
        strategies=[ScriptedStrategy("s1", {T0 + timedelta(days=2): Direction.LONG})],
        director=FakeDirector(reader, fraction=0.05, stop=0.05),
        risk=FakeRisk(kill),
        broker=broker,
        journal=journal,
        kill_switch=kill,
        allocated_capital=10_000.0,
        mode="paper",
        config=EngineConfig(lookback_bars=50, enforce_stops=False),
        corporate_actions=actions,
    )
    return engine, broker, journal, step_times(bars)


def run_until_split(engine: Engine, times: list[datetime]) -> int:
    """Pasos hasta justo antes del split; devuelve el índice del primer paso con split."""
    for i, now in enumerate(times):
        if now >= T0 + timedelta(days=6) - timedelta(hours=12):
            return i
        engine.step(now)
    raise AssertionError("sin split")


def adjust_broker(broker: FakeSimBroker, ratio: float) -> None:
    for inst in list(broker.qty):
        broker.qty[inst] *= ratio
        broker.avg[inst] /= ratio


def test_split_que_cuadra_con_el_broker_no_bloquea() -> None:
    engine, broker, journal, times = build()
    i = run_until_split(engine, times)
    before = broker.qty[AAA]
    assert before > 0
    adjust_broker(broker, 2.0)
    engine.step(times[i])
    assert any("cuadra con el broker" in n.message for n in journal.notes)
    assert not any("AVISO" in n.message for n in journal.notes)
    assert not engine._is_blocked_by_actions(AAA, times[i])


def test_split_que_no_cuadra_bloquea_el_activo_ese_dia_y_avisa() -> None:
    engine, broker, journal, times = build()
    i = run_until_split(engine, times)
    # el broker aún no ha ajustado: la posición sigue igual
    engine.step(times[i])
    avisos = [n for n in journal.notes if "AVISO split" in n.message]
    assert len(avisos) == 1 and "no opera hoy" in avisos[0].message
    assert engine._is_blocked_by_actions(AAA, times[i])
    n_decisions = len(journal.decisions)
    engine.step(times[i] + timedelta(hours=1))  # mismo día: sigue sin operar
    assert len(journal.decisions) == n_decisions
    assert engine._is_blocked_by_actions(AAA, times[i] + timedelta(hours=1))
    assert not engine._is_blocked_by_actions(AAA, times[i] + timedelta(days=1))  # al día siguiente se libera


def test_el_split_ajusta_la_orden_pendiente() -> None:
    engine, broker, journal, times = build()
    i = run_until_split(engine, times)
    engine._state.pending[AAA] = PendingOrder(
        submitted_at=times[i - 1], direction=Direction.LONG, quantity=10.0, price=100.0, stop_distance=0.05,
        base_quantity=3.0,
    )  # fmt: skip
    adjust_broker(broker, 2.0)
    engine.step(times[i])
    order = engine._state.pending[AAA]
    assert (order.quantity, order.price, order.base_quantity) == (20.0, 50.0, 6.0)


def test_la_accion_se_procesa_una_sola_vez() -> None:
    engine, broker, journal, times = build()
    i = run_until_split(engine, times)
    adjust_broker(broker, 2.0)
    engine.step(times[i])
    engine.step(times[i + 1])
    assert sum("cuadra con el broker" in n.message for n in journal.notes) == 1


def test_posicion_desconocida_antes_del_split_no_se_puede_cuadrar() -> None:
    engine, broker, journal, times = build()
    i = run_until_split(engine, times)
    engine._state.known_positions.clear()  # p. ej. estado guardado sin esa información
    adjust_broker(broker, 2.0)
    engine.step(times[i])
    assert any("no conocía" in n.message for n in journal.notes)
    assert engine._is_blocked_by_actions(AAA, times[i])


def test_el_bloqueo_se_guarda_en_disco(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from engine.state import load_state

    engine, broker, journal, times = build()
    engine.config = EngineConfig(lookback_bars=50, enforce_stops=False, state_path=tmp_path / "s.json")
    i = run_until_split(engine, times)
    engine.step(times[i])
    saved = load_state(tmp_path / "s.json")
    assert saved is not None and AAA in saved.action_blocked and AAA in saved.known_positions
