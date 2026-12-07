"""Revisión S5: el motor con IbkrBroker (cliente falso) y órdenes que IBKR no ejecuta."""

from __future__ import annotations

from datetime import datetime, timedelta

from core.contracts import AssetClass, Direction, Instrument
from engine.clock import GuardedReader
from engine.journal import MemoryJournal
from engine.runner import Engine, EngineConfig
from execution.ibkr_client import OrderStatus
from tests.helpers_engine import (
    DELAY,
    T0,
    FakeDirector,
    FakeKillSwitch,
    FakeRisk,
    ScriptedStrategy,
    make_bars,
    memory_reader,
)
from tests.helpers_execution import FakeIbkrClient, make_broker

SPY = Instrument("SPY", AssetClass.ETF)


def world(script: dict[datetime, Direction]) -> tuple[Engine, FakeIbkrClient, MemoryJournal]:
    bars = make_bars(SPY, [100.0] * 30)
    reader = GuardedReader(memory_reader(bars))
    broker, client = make_broker(cash=10_000.0)
    client.connect("h", 1, 1, 1.0)
    client.prices[broker._contract(SPY).key] = 100.0
    kill = FakeKillSwitch()
    journal = MemoryJournal()
    engine = Engine(
        reader=reader,
        universe=[SPY],
        strategies=[ScriptedStrategy("s1", script)],
        director=FakeDirector(reader),
        risk=FakeRisk(kill),
        broker=broker,
        journal=journal,
        kill_switch=kill,
        allocated_capital=10_000.0,
        mode="paper",
        config=EngineConfig(lookback_bars=20),
    )
    return engine, client, journal


def avail(i: int) -> datetime:
    return T0 + timedelta(days=i) + DELAY


def test_orden_cancelada_por_ibkr_no_bloquea_el_activo_para_siempre() -> None:
    script = {T0 + timedelta(days=i): Direction.LONG for i in range(3, 30)}
    engine, client, journal = world(script)
    engine.step(avail(3))
    assert SPY in engine.pending
    client.finish(client.last_ref(), OrderStatus.CANCELLED, "IOC sin ejecutar / DAY caducada")
    for i in range(4, 20):
        engine.step(avail(i))
    # Tras la cancelación, el motor debería poder volver a decidir sobre SPY.
    assert len(journal.decisions) > 1, f"pendiente atascada: {engine.pending}"


def test_flat_sin_nada_que_cerrar_en_el_libro() -> None:
    """FLAT aprobado por risk/ pero el libro de IBKR no tiene posición → no hay Fill → ¿pendiente para siempre?"""
    script = {T0 + timedelta(days=3): Direction.LONG}
    script.update({T0 + timedelta(days=i): Direction.SHORT for i in range(5, 30)})
    engine, client, journal = world(script)
    engine.step(avail(3))
    client.execute(client.last_ref(), price=100.0, at=avail(3) + timedelta(hours=16))
    engine.step(avail(4))
    assert SPY in engine.stops
    # alguien cierra a mano en TWS → el libro sigue creyendo la posición; ok, no es el caso. Rechazo del FLAT:
    engine.step(avail(5))
    assert SPY in engine.pending and engine.pending[SPY].direction is Direction.FLAT
    client.finish(client.last_ref(), OrderStatus.REJECTED, "rechazada")
    for i in range(6, 20):
        engine.step(avail(i))
    flats = [d for d in journal.decisions if d.verdict.proposal.direction is Direction.FLAT]
    assert len(flats) > 1, f"FLAT rechazado y nunca reintentado; pendiente: {engine.pending}"


def test_ejecucion_que_llega_despues_de_la_cancelacion_conserva_el_stop() -> None:
    """IOC parcial: IBKR confirma 'Cancelled' antes de mandar la ejecución (orden de eventos real en IBKR).
    El motor suelta la orden; cuando llega la ejecución, la posición debe quedar con su stop."""
    script = {T0 + timedelta(days=3): Direction.LONG}
    engine, client, journal = world(script)
    engine.step(avail(3))
    ref = client.last_ref()
    client.finish(ref, OrderStatus.CANCELLED, "IOC: resto anulado")
    engine.step(avail(3) + timedelta(minutes=5))
    assert SPY not in engine.pending
    client.execute(ref, quantity=4, price=100.0, at=avail(3) + timedelta(minutes=1))
    client.orders[ref].status = OrderStatus.CANCELLED
    engine.step(avail(4))
    assert SPY in engine.stops, "posición de 4 sin stop: risk/ la dimensionó suponiendo que el stop existe"


def test_ejecucion_durante_el_paso_no_rompe_el_motor_ni_pierde_el_stop() -> None:
    """La orden se ejecuta con hora posterior al ``now`` del paso (se ejecutó mientras corría, o el reloj de IBKR
    va por delante). Antes: LookAheadError en el motor y el Fill ya sacado del broker → perdido, posición sin stop."""
    engine, client, journal = world({T0 + timedelta(days=3): Direction.LONG})
    engine.step(avail(3))
    now = avail(4)
    client.execute(client.last_ref(), price=100.0, at=now + timedelta(seconds=1))
    engine.step(now)  # no debe lanzar LookAheadError
    assert SPY in engine.pending  # el Fill aún no se ha entregado
    engine.step(now + timedelta(minutes=1))
    assert len(journal.fills) == 1 and SPY in engine.stops and not engine.pending
    assert not any("orden manual" in n.message for n in journal.notes)


def test_ejecucion_parcial_de_un_cierre_conserva_la_pendiente_y_el_stop() -> None:
    """Revisión: un FLAT de 10 se ejecuta en parte (1) y sigue vivo en IBKR. El motor no debe soltar la pendiente
    (no avisa de una posición "sin stop" ni decide otro FLAT que el broker ignoraría)."""
    script = {T0 + timedelta(days=3): Direction.LONG}
    script.update({T0 + timedelta(days=i): Direction.SHORT for i in range(5, 30)})
    engine, client, journal = world(script)
    engine.step(avail(3))
    client.execute(client.last_ref(), price=100.0, at=avail(3) + timedelta(hours=16))
    engine.step(avail(4))
    engine.step(avail(5))
    flat_ref = client.last_ref()
    assert engine.pending[SPY].direction is Direction.FLAT
    client.execute(flat_ref, quantity=1, price=100.0, at=avail(5) + timedelta(hours=16))  # parcial
    engine.step(avail(6))
    assert engine.pending[SPY].direction is Direction.FLAT and SPY in engine.stops
    engine.step(avail(7))
    assert len(client.placed) == 2  # ningún FLAT de más
    assert not any("sin stop" in n.message for n in journal.notes)
