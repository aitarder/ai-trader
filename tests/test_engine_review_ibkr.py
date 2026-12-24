"""Revisión S5: el motor con IbkrBroker (cliente falso) y órdenes que IBKR no ejecuta."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Direction, Fill, Instrument
from engine.clock import GuardedReader
from engine.journal import MemoryJournal
from engine.runner import Engine, EngineConfig
from execution.ibkr_broker import IbkrBroker
from execution.ibkr_client import BrokerPosition, ContractSpec, OrderStatus, SecType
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
from tests.helpers_execution import ACCOUNT, FakeIbkrClient, make_broker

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


# --- Revisión del área IBKR (diciembre): reinicios, parciales y órdenes vivas -------------------------------------


def world_on_disk(
    script: dict[datetime, Direction], tmp: Path, client: FakeIbkrClient | None = None, *, adopt: bool = False
) -> tuple[Engine, FakeIbkrClient, MemoryJournal, FakeKillSwitch]:
    """Como ``world`` pero con libro y estado en disco (para simular reinicios) y el universo en el broker."""
    bars = make_bars(SPY, [100.0] * 30)
    reader = GuardedReader(memory_reader(bars))
    broker, client = make_broker(
        client, tmp=tmp, cash=10_000.0, universe=[SPY], on_startup_mismatch="adopt" if adopt else "halt"
    )
    if not client.connected:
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
        config=EngineConfig(lookback_bars=20, state_path=tmp / "state.json"),
    )
    return engine, client, journal, kill


def test_posicion_adoptada_de_ibkr_es_la_del_motor_y_se_puede_cerrar(tmp_path: Path) -> None:
    """Un ETF adoptado al arrancar es el mismo ``Instrument`` que el del motor: el motor ve la posición (no compra
    encima) y un FLAT la cierra (antes era una "acción" SPY y el FLAT del ETF no encontraba nada que cerrar)."""
    client = FakeIbkrClient()
    contract = ContractSpec(SecType.STOCK, "SPY", "USD", "SMART")
    client.broker_positions[contract.key] = BrokerPosition(ACCOUNT, contract, 10, 100.0)
    script = {T0 + timedelta(days=3): Direction.SHORT}  # el director vota en contra → FLAT
    engine, client, _, _ = world_on_disk(script, tmp_path, client, adopt=True)
    result = engine.step(avail(3))
    assert [p.instrument for p in result.state.positions] == [SPY]
    assert (client.placed[-1].action.value, client.placed[-1].quantity) == ("SELL", 10)


def test_entrada_soltada_por_el_kill_switch_recupera_su_stop_tras_reiniciar(tmp_path: Path) -> None:
    """La entrada anulada por el kill-switch se ejecuta igual (IBKR no llegó a cancelarla) y el proceso se reinicia
    antes de recibirla: la posición sigue teniendo su stop (las entradas soltadas se guardan en disco)."""
    script = {T0 + timedelta(days=3): Direction.LONG}
    engine, client, _, _ = world_on_disk(script, tmp_path)
    engine.step(avail(3))
    ref = client.last_ref()
    engine.activate_kill_switch("prueba", avail(3) + timedelta(hours=1))
    assert SPY not in engine.pending
    client.execute(ref, price=100.0, at=avail(3) + timedelta(hours=2))
    client.connected = False  # reinicio del proceso

    engine2, _, journal2, _ = world_on_disk(script, tmp_path, client)
    engine2.step(avail(4))
    assert SPY in engine2.stops
    assert not any("orden manual" in n.message for n in journal2.notes)


def test_ejecucion_parcial_no_suelta_la_pendiente_antes_de_tiempo() -> None:
    """Una orden ejecutada en dos partes (la segunda con hora posterior a ``now``) sigue pendiente hasta la última:
    el motor no decide otra orden en medio y la segunda parte no se anota como "¿orden manual?"."""
    script = {T0 + timedelta(days=3): Direction.LONG, T0 + timedelta(days=4): Direction.FLAT}
    engine, client, journal = world(script)
    engine.step(avail(3))
    ref = client.last_ref()
    qty = client.orders[ref].request.quantity
    client.execute(ref, quantity=4, price=100.0, at=avail(4) - timedelta(hours=1))
    client.execute(ref, quantity=qty - 4, price=100.0, at=avail(4) + timedelta(seconds=1))
    engine.step(avail(4))
    assert SPY in engine.pending and SPY in engine.stops  # la parte ejecutada ya tiene stop
    assert len(client.placed) == 1  # no se decide otra orden en medio
    engine.step(avail(4) + timedelta(minutes=1))
    assert SPY not in engine.pending and SPY in engine.stops
    assert not any("orden manual" in n.message for n in journal.notes)


def test_la_proyeccion_no_cuenta_dos_veces_lo_ya_ejecutado() -> None:
    """Con la ejecución ya en el libro pero su ``Fill`` aún sin entregar (hora posterior a ``now``), riesgo y
    director no deben ver el doble de posición."""
    engine, client, _ = world({T0 + timedelta(days=3): Direction.LONG})
    engine.step(avail(3))
    qty = client.orders[client.last_ref()].request.quantity
    now = avail(4)
    client.execute(client.last_ref(), price=100.0, at=now + timedelta(seconds=1))
    result = engine.step(now)
    assert SPY in engine.pending
    projected = engine._project(result.state, engine.pending)
    assert [p.quantity for p in projected.positions] == [qty]
    assert projected.cash == pytest.approx(result.state.cash)


def test_no_decide_si_el_broker_aun_tiene_una_orden_viva(tmp_path: Path) -> None:
    """Kill-switch activado y quitado antes de que IBKR confirme la cancelación: la entrada vieja sigue viva en el
    broker. El motor no anota una orden que el broker ignoraría (ni le cede el stop de otra propuesta)."""
    script = {T0 + timedelta(days=i): Direction.LONG for i in range(3, 30)}
    engine, client, journal, _ = world_on_disk(script, tmp_path)
    client.confirm_cancels = False
    engine.step(avail(3))
    decisions = len(journal.decisions)
    engine.activate_kill_switch("x", avail(3) + timedelta(hours=1))
    engine.deactivate_kill_switch(avail(3) + timedelta(hours=2), "sebas")
    engine.step(avail(4))
    assert len(journal.decisions) == decisions and SPY not in engine.pending
    assert any("orden viva" in n.message for n in journal.notes)


def test_lote_de_fills_no_se_pierde_ni_se_duplica_tras_un_reinicio(tmp_path: Path) -> None:
    """El broker repite tras un reinicio el lote que no se confirmó. Si el motor ya lo había apuntado y guardado,
    no lo apunta otra vez; si cayó antes de guardarlo, lo apunta (antes se perdía del diario)."""
    script = {T0 + timedelta(days=3): Direction.LONG}
    engine, client, journal, _ = world_on_disk(script, tmp_path)
    engine.step(avail(3))
    client.execute(client.last_ref(), price=100.0, at=avail(3) + timedelta(hours=2))
    broker = engine.broker
    assert isinstance(broker, IbkrBroker)
    broker.ack_fills = lambda *_: None  # type: ignore[method-assign]  # cae justo después de guardar el estado
    engine.step(avail(4))
    assert len(journal.fills) == 1
    client.connected = False
    engine2, _, journal2, _ = world_on_disk(script, tmp_path, client)
    engine2.step(avail(5))
    assert journal2.fills == []  # ya estaba apuntado: no se duplica
    assert SPY in engine2.stops

    tmp2 = tmp_path / "b"
    engine, client, journal, _ = world_on_disk(script, tmp2)
    engine.step(avail(3))
    client.execute(client.last_ref(), price=100.0, at=avail(3) + timedelta(hours=2))

    def crash(fill: Fill, mode: str) -> None:
        raise KeyboardInterrupt("cae antes de apuntar la ejecución")

    journal.record_fill = crash  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        engine.step(avail(4))
    client.connected = False
    engine2, _, journal2, _ = world_on_disk(script, tmp2, client)
    engine2.step(avail(5))
    assert len(journal2.fills) == 1  # se recupera
    assert SPY in engine2.stops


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
