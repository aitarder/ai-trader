"""Ejecuciones partidas, stops que saltan a mitad de paso y salidas parciales canceladas (revisión del 24-12).

Motor real con ``IbkrBroker`` y el cliente falso: lo que IBKR hace en la realidad (una orden en varias ejecuciones, un
stop que salta mientras corre el paso, una orden cancelada) no debe dejar al motor sin stop, sin pausa ni con avisos
falsos de «orden manual».
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Direction, Instrument, StopKind
from engine.clock import GuardedReader
from engine.journal import MemoryJournal
from engine.runner import Engine, EngineConfig
from engine.state import EngineState, PendingOrder
from execution.ibkr_broker import IbkrBroker
from execution.ibkr_client import (
    BrokerConnectionError,
    BrokerError,
    OrderAction,
    OrderRequest,
    OrderStatus,
)
from portfolio.trade_plan import PartialExit, TradePlan
from product_api.notificaciones import messages_from_entries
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
from tests.helpers_execution import IGNORED, FakeIbkrClient, make_broker, surface_account

SPY = Instrument("SPY", AssetClass.ETF)
AAPL = Instrument("AAPL", AssetClass.STOCK)
MIN = timedelta(minutes=1)


def avail(i: int) -> datetime:
    return T0 + timedelta(days=i) + DELAY


def _day(i: int) -> datetime:
    return T0 + timedelta(days=i)


@dataclass
class World:
    engine: Engine
    client: FakeIbkrClient
    journal: MemoryJournal

    @property
    def broker(self) -> IbkrBroker:
        assert isinstance(self.engine.broker, IbkrBroker)
        return self.engine.broker

    def notes(self, text: str) -> list[str]:
        return [n.message for n in self.journal.notes if text in n.message]

    def last(self, action: OrderAction, order_type: str = "MKT") -> OrderRequest:
        return next(r for r in reversed(self.client.placed) if r.action is action and r.order_type == order_type)


def world(
    script: dict[datetime, Direction],
    closes: list[float] | None = None,
    *,
    stop_kind: StopKind = StopKind.FIXED,
    cooldown: float = 72.0,
    partials: bool = False,
    tmp: Path | None = None,
    client: FakeIbkrClient | None = None,
) -> World:
    """Un activo (SPY), entradas de 10 a 100 con stop del 5 % vivo en IBKR y, con ``partials``, la mitad fuera a +1R."""
    bars = make_bars(SPY, closes or [100.0] * 30)
    reader = GuardedReader(memory_reader(bars))
    broker, client = make_broker(
        client, tmp=tmp, cash=10_000.0, universe=[SPY], protective_stops=True, ignore_symbols=IGNORED
    )
    if not client.connected:
        client.connect("h", 1, 1, 1.0)
    client.prices.setdefault(broker._contract(SPY).key, 100.0)
    kill = FakeKillSwitch()
    journal = MemoryJournal()
    director = FakeDirector(reader, stop_kind=stop_kind)
    if partials:
        director.plans = {SPY: _plan()}  # type: ignore[attr-defined]
    engine = Engine(
        reader=reader,
        universe=[SPY],
        strategies=[ScriptedStrategy("s1", script)],
        director=director,
        risk=FakeRisk(kill),
        broker=broker,
        journal=journal,
        kill_switch=kill,
        allocated_capital=10_000.0,
        mode="paper",
        config=EngineConfig(
            lookback_bars=20, reentry_cooldown_hours=cooldown, state_path=tmp / "state.json" if tmp else None
        ),
    )
    return World(engine, client, journal)


def _plan() -> TradePlan:
    return TradePlan(
        instrument=SPY,
        created_at=T0,
        direction=Direction.LONG,
        entry=100.0,
        stop=95.0,
        target=115.0,
        stop_distance=0.05,
        target_distance=0.15,
        cost_fraction=0.001,
        reward_risk=2.9,
        partials=(PartialExit(at_price=105.0, at_r=1.0, close_fraction=0.5),),
        move_stop_to_breakeven=True,
        trail_after_partial=True,
    )


def open_long(w: World, i: int = 3, *, price: float = 100.0) -> None:
    """Entrada decidida con la vela ``i``, ejecutada un minuto después y ya vista por el motor."""
    w.engine.step(avail(i))
    w.client.execute(w.client.last_ref(), price=price, at=avail(i) + MIN)
    w.engine.step(avail(i) + 5 * MIN)
    assert SPY in w.engine.stops and SPY not in w.engine.pending
    assert [o.quantity for o in w.broker.protective_orders()] == [10]


# --- el stop del broker salta mientras corre el paso ----------------------------------------------------------------


def test_stop_que_salta_durante_el_paso_cuenta_como_stop_y_abre_la_pausa() -> None:
    """La ejecución del stop tiene una hora posterior al ``now`` del paso: IBKR ya no tiene la posición, pero su
    ``Fill`` se entrega en el paso siguiente. Antes el motor olvidaba el stop entre medias: apuntaba «¿orden manual?» y
    se saltaba la pausa de 72 h, así que podía volver a comprar lo que le acababa de sacar el stop."""
    w = world({_day(i): Direction.LONG for i in range(3, 9)})
    open_long(w)
    stop = w.last(OrderAction.SELL, "STP")
    now = avail(4)
    w.client.execute(stop.order_ref, price=94.0, at=now + timedelta(seconds=30))
    w.engine.step(now)
    w.engine.step(now + 5 * MIN)
    assert w.notes("stop fixed ejecutado en el broker") == ["stop fixed ejecutado en el broker: -10 a 94"]
    assert w.notes("orden manual") == []
    w.engine.step(avail(5))  # la estrategia sigue votando largo: la pausa manda
    assert len(w.notes("pausa tras el stop")) == 1 and SPY not in w.engine.pending
    assert SPY not in w.engine.stops


def test_stop_trailing_en_ganancia_durante_el_paso_no_abre_la_pausa() -> None:
    closes = [100.0] * 4 + [120.0] * 26
    w = world({_day(3): Direction.LONG}, closes, stop_kind=StopKind.TRAILING)
    open_long(w)
    w.engine.step(avail(4))  # cierre a 120: el trailing ya va por 114
    now = avail(5)
    w.client.execute(w.last(OrderAction.SELL, "TRAIL").order_ref, price=114.0, at=now + timedelta(seconds=30))
    w.engine.step(now)
    w.engine.step(now + 5 * MIN)
    assert len(w.notes("stop trailing ejecutado en el broker")) == 1
    assert w.engine._state.stopped_out == {}  # ganó dinero: no hay pausa


def test_entrada_y_su_stop_entre_dos_pasos() -> None:
    """La entrada se ejecuta y su stop salta poco después, ya pasado el ``now`` del paso siguiente: ni es una entrada
    cancelada (no se devuelve su hueco del día) ni una segunda entrada."""
    w = world({_day(i): Direction.LONG for i in range(3, 6)})
    released: list[Instrument] = []
    w.engine.director.release_entry = lambda i, now: released.append(i)  # type: ignore[attr-defined]
    w.engine.step(avail(3))
    w.client.execute(w.client.last_ref(), price=100.0, at=avail(3) + MIN)
    w.broker.state(avail(3) + 2 * MIN)  # deja el stop vivo en IBKR
    now = avail(3) + 5 * MIN
    w.client.execute(w.last(OrderAction.SELL, "STP").order_ref, price=95.0, at=now + timedelta(seconds=20))
    w.engine.step(now)
    w.engine.step(now + 5 * MIN)
    assert w.notes("cancelada") == [] and w.notes("orden manual") == [] and released == []
    assert len(w.notes("stop fixed ejecutado en el broker")) == 1 and SPY in w.engine._state.stopped_out
    assert w.engine.stops == {} and w.engine.pending == {}


# --- una orden que el broker rechaza ---------------------------------------------------------------------------------


def _two_assets(client: FakeIbkrClient) -> World:
    """AAPL (primero de la lista, IBKR la rechaza) y SPY: las dos estrategias votan largo con la vela 3."""
    bars = [*make_bars(AAPL, [100.0] * 30), *make_bars(SPY, [100.0] * 30)]
    reader = GuardedReader(memory_reader(bars))
    broker, _ = make_broker(client, universe=[AAPL, SPY], protective_stops=True)
    kill, journal = FakeKillSwitch(), MemoryJournal()
    engine = Engine(
        reader=reader,
        universe=[AAPL, SPY],
        strategies=[ScriptedStrategy("s1", {_day(i): Direction.LONG for i in range(3, 9)})],
        director=FakeDirector(reader),
        risk=FakeRisk(kill),
        broker=broker,
        journal=journal,
        kill_switch=kill,
        allocated_capital=10_000.0,
        mode="paper",
        config=EngineConfig(lookback_bars=20),
    )
    return World(engine, client, journal)


class RefusesAapl(FakeIbkrClient):
    def place_order(self, request: OrderRequest) -> int:
        if request.contract.symbol == "AAPL":
            raise BrokerError("IBKR no reconoce el contrato STK:AAPL:USD")
        return super().place_order(request)


def test_una_orden_que_el_broker_rechaza_no_deja_sin_decidir_a_los_demas() -> None:
    """Antes el paso se cortaba en ese activo y su vela volvía a contar como nueva: todos los pasos morían ahí y los
    activos que van detrás en la lista no recibían ni decisiones ni stops."""
    w = _two_assets(RefusesAapl())
    released: list[Instrument] = []
    w.engine.director.release_entry = lambda i, now: released.append(i)  # type: ignore[attr-defined]
    w.engine.step(avail(3))
    assert [r.contract.symbol for r in w.client.placed] == ["SPY"]
    assert len(w.notes("orden no enviada, el broker no la acepta")) == 1
    w.engine.step(avail(3) + 5 * MIN)  # la misma vela no se vuelve a intentar y el hueco del día se devuelve
    assert released == [AAPL] and AAPL not in w.engine.pending
    assert len(w.notes("orden no enviada")) == 1


def test_sin_conexion_el_paso_si_se_corta_y_se_reintenta() -> None:
    client = FakeIbkrClient(drop_on_place=True)
    w = _two_assets(client)
    with pytest.raises(BrokerConnectionError):
        w.engine.step(avail(3))
    assert [r.contract.symbol for r in client.placed] == ["AAPL"]  # llegó a IBKR justo antes del corte
    w.engine.step(avail(3) + 5 * MIN)  # al volver la conexión: SPY se decide y AAPL no se envía dos veces
    assert [r.contract.symbol for r in client.placed] == ["AAPL", "SPY"]


# --- una orden en varias ejecuciones ---------------------------------------------------------------------------------


def test_entrada_en_dos_ejecuciones_del_mismo_lote() -> None:
    w = world({_day(3): Direction.LONG})
    w.engine.step(avail(3))
    ref = w.client.last_ref()
    w.client.execute(ref, quantity=4, price=100.0, at=avail(3) + MIN)
    w.client.execute(ref, quantity=6, price=100.1, at=avail(3) + MIN + timedelta(seconds=1))
    w.engine.step(avail(3) + 5 * MIN)
    assert [f.quantity for f in w.journal.fills] == [4, 6]
    assert w.notes("orden manual") == []
    assert SPY in w.engine.stops and SPY not in w.engine.pending


def test_cierre_en_dos_ejecuciones_del_mismo_lote() -> None:
    w = world({_day(3): Direction.LONG, _day(4): Direction.SHORT})
    open_long(w)
    w.engine.step(avail(4))  # votación en contra → FLAT
    w.engine.step(avail(4) + MIN)
    ref = w.last(OrderAction.SELL).order_ref
    w.client.execute(ref, quantity=3, price=101.0, at=avail(4) + 2 * MIN)
    w.client.execute(ref, quantity=7, price=101.0, at=avail(4) + 3 * MIN)
    w.engine.step(avail(4) + 5 * MIN)
    assert w.notes("orden manual") == [] and w.notes("ejecutado en el broker") == []
    assert SPY not in w.engine.stops and SPY not in w.engine.pending


def _reach_partial(w: World) -> OrderRequest:
    """Lleva la posición a +1R y devuelve la venta parcial que sale hacia IBKR."""
    open_long(w)
    w.engine.step(avail(4))  # cierre a 106: cruza +1R
    w.engine.step(avail(4) + MIN)
    order = w.last(OrderAction.SELL)
    assert order.quantity == 5
    return order


UP = [100.0] * 4 + [106.0] * 26


def test_la_parcial_y_el_stop_del_resto_salen_en_el_mismo_paso() -> None:
    """23-12, parcial de DIS: el stop se canceló en un paso y la venta salió en el siguiente, unos 3 minutos después
    sin stop en IBKR. El stop del resto sale ya siguiendo al precio y con suelo en la entrada."""
    w = world({_day(3): Direction.LONG}, UP, partials=True, client=FakeIbkrClient(cancel_after_pumps=3))
    open_long(w)
    sent = len(w.client.placed)
    w.engine.step(avail(4))  # cierre a 106: cruza +1R
    partial, stop = w.client.placed[sent:]
    assert (partial.order_type, partial.action, partial.quantity) == ("MKT", OrderAction.SELL, 5)
    assert (stop.order_type, stop.quantity, stop.trail_stop_price) == ("TRAIL", 5, 100.7)  # 106 − 5 %
    assert w.engine.stops[SPY].breakeven and w.engine.stops[SPY].kind is StopKind.TRAILING


def test_el_cierre_sale_en_el_mismo_paso_que_cancela_el_stop() -> None:
    client = FakeIbkrClient(cancel_after_pumps=3)
    w = world({_day(3): Direction.LONG, _day(4): Direction.SHORT}, client=client)
    open_long(w)
    w.engine.step(avail(4))  # votación en contra → FLAT
    assert (client.placed[-1].order_type, client.placed[-1].quantity) == ("MKT", 10)


def test_salida_parcial_en_dos_ejecuciones_deja_el_resto_con_su_stop_y_su_plan() -> None:
    """Antes la segunda ejecución de la parcial se tomaba por un stop del broker: el motor borraba el stop de respaldo
    y el plan de la mitad que seguía abierta."""
    w = world({_day(3): Direction.LONG}, UP, partials=True)
    order = _reach_partial(w)
    w.client.execute(order.order_ref, quantity=2, price=106.0, at=avail(4) + 2 * MIN)
    w.client.execute(order.order_ref, quantity=3, price=106.0, at=avail(4) + 2 * MIN + timedelta(seconds=1))
    w.engine.step(avail(4) + 5 * MIN)
    assert w.notes("ejecutado en el broker") == [] and w.notes("orden manual") == []
    assert SPY in w.engine.stops and SPY not in w.engine.pending
    assert w.engine._state.partials[SPY]["done"] == 1
    assert [p.quantity for p in w.broker.state(avail(4) + 6 * MIN).positions] == [5]


def test_parcial_y_stop_del_resto_en_el_mismo_lote() -> None:
    w = world({_day(3): Direction.LONG}, UP, partials=True)
    order = _reach_partial(w)
    w.client.execute(order.order_ref, price=106.0, at=avail(4) + 2 * MIN)
    w.engine.step(avail(4) + 3 * MIN)
    stop = w.broker.protective_orders()[0]
    assert stop.quantity == 5
    w.client.execute(stop.order_ref, quantity=1, price=100.5, at=avail(4) + 4 * MIN)
    w.client.execute(stop.order_ref, quantity=4, price=100.5, at=avail(4) + 4 * MIN + timedelta(seconds=1))
    w.engine.step(avail(4) + 5 * MIN)
    assert w.notes("ejecutado en el broker") == ["stop trailing ejecutado en el broker: -5 a 100.5"]
    assert w.notes("orden manual") == []
    assert SPY not in w.engine.stops and w.engine._state.partials == {}


def test_stop_en_varias_ejecuciones_es_un_solo_stop() -> None:
    w = world({_day(3): Direction.LONG})
    open_long(w)
    stop = w.last(OrderAction.SELL, "STP")
    w.client.execute(stop.order_ref, quantity=4, price=95.0, at=avail(3) + 6 * MIN)
    w.client.execute(stop.order_ref, quantity=6, price=94.5, at=avail(3) + 6 * MIN + timedelta(seconds=1))
    w.engine.step(avail(3) + 10 * MIN)
    assert w.notes("ejecutado en el broker") == ["stop fixed ejecutado en el broker: -10 a 94.7"]
    assert w.notes("orden manual") == []
    assert SPY not in w.engine.stops and SPY in w.engine._state.stopped_out


def test_stop_a_medio_ejecutar_no_deja_el_resto_sin_respaldo() -> None:
    w = world({_day(3): Direction.LONG})
    open_long(w)
    stop = w.last(OrderAction.SELL, "STP")
    w.client.execute(stop.order_ref, quantity=4, price=95.0, at=avail(3) + 6 * MIN)
    w.engine.step(avail(3) + 10 * MIN)
    assert SPY in w.engine.stops  # quedan 6 abiertas: su stop sigue en el motor
    w.client.execute(stop.order_ref, quantity=6, price=94.5, at=avail(3) + 12 * MIN)
    w.engine.step(avail(3) + 15 * MIN)
    assert len(w.notes("ejecutado en el broker")) == 2 and w.notes("orden manual") == []
    assert SPY not in w.engine.stops


def test_ejecucion_tardia_en_dos_partes_se_apunta_una_vez() -> None:
    w = world({_day(3): Direction.LONG})
    w.engine.step(avail(3))
    ref = w.client.last_ref()
    w.client.finish(ref, OrderStatus.CANCELLED, "anulada")
    w.engine.step(avail(3) + 5 * MIN)
    assert SPY not in w.engine.pending
    w.client.execute(ref, quantity=2, price=100.0, at=avail(3) + MIN)
    w.client.execute(ref, quantity=3, price=100.0, at=avail(3) + MIN + timedelta(seconds=1))
    w.client.orders[ref].status = OrderStatus.CANCELLED
    w.engine.step(avail(3) + 10 * MIN)
    assert len(w.notes("ejecución tardía")) == 1 and w.notes("orden manual") == []
    assert SPY in w.engine.stops


# --- salida parcial que IBKR no ejecuta ------------------------------------------------------------------------------


def test_salida_parcial_cancelada_se_vuelve_a_intentar() -> None:
    """El nivel se daba por hecho al enviar la orden: si IBKR la cancelaba, la posición se quedaba sin su salida
    parcial para siempre."""
    w = world({_day(3): Direction.LONG}, UP, partials=True)
    order = _reach_partial(w)
    w.client.finish(order.order_ref, OrderStatus.CANCELLED, "sin liquidez")
    w.engine.step(avail(4) + 5 * MIN)
    assert len(w.notes("salida parcial cancelada")) == 1
    w.engine.step(avail(5))
    w.engine.step(avail(5) + MIN)
    again = w.last(OrderAction.SELL)
    assert again.order_ref != order.order_ref and again.quantity == 5
    w.client.execute(again.order_ref, price=106.0, at=avail(5) + 2 * MIN)
    w.engine.step(avail(5) + 5 * MIN)
    w.engine.step(avail(6))
    assert w.engine._state.partials[SPY]["done"] == 1  # hecha: no se repite otra vez
    assert [r.quantity for r in w.client.placed if r.action is OrderAction.SELL and r.order_type == "MKT"] == [5, 5]


def test_salida_parcial_ejecutada_en_parte_y_cancelada_cuenta_como_hecha() -> None:
    w = world({_day(3): Direction.LONG}, UP, partials=True)
    order = _reach_partial(w)
    w.client.execute(order.order_ref, quantity=2, price=106.0, at=avail(4) + 2 * MIN)
    w.engine.step(avail(4) + 3 * MIN)
    w.client.finish(order.order_ref, OrderStatus.CANCELLED, "cierre del mercado")
    w.engine.step(avail(4) + 5 * MIN)
    assert SPY not in w.engine.pending
    assert w.engine._state.partials[SPY]["done"] == 1
    w.engine.step(avail(5))
    assert [r.quantity for r in w.client.placed if r.action is OrderAction.SELL and r.order_type == "MKT"] == [5]


def test_entrada_cancelada_con_posicion_previa_no_le_cambia_el_stop() -> None:
    """Una ampliación cancelada sin ejecutarse no puede darse por buena ni dejar su stop a la posición que ya había."""
    w = world({_day(3): Direction.LONG})
    open_long(w)
    before = w.engine.stops[SPY]
    w.engine._state.pending[SPY] = PendingOrder(avail(3), Direction.LONG, 5, 100.0, 0.2, base_quantity=10.0)
    w.engine.step(avail(3) + 10 * MIN)
    assert w.engine.stops[SPY] == before
    assert len(w.notes("entrada long cancelada")) == 1


# --- lo ejecutado de una orden sobrevive a un reinicio ---------------------------------------------------------------


def test_lo_ejecutado_de_la_pendiente_se_guarda() -> None:
    state = EngineState(allocated_capital=1000.0)
    state.pending[SPY] = PendingOrder(T0, Direction.FLAT, 5.0, 105.0, 0.0, base_quantity=10.0, partial=True, filled=2.0)
    back = EngineState.from_dict(state.to_dict())
    assert back.pending[SPY].filled == 2.0
    old = state.to_dict()
    for entry in old["pending"]:
        del entry["filled"]  # estado de una versión anterior
    assert EngineState.from_dict(old).pending[SPY].filled == 0.0


def test_parcial_a_medias_tras_un_reinicio_no_se_confunde_con_un_stop(tmp_path: Path) -> None:
    w = world({_day(3): Direction.LONG}, UP, partials=True, tmp=tmp_path)
    order = _reach_partial(w)
    w.client.execute(order.order_ref, quantity=2, price=106.0, at=avail(4) + 2 * MIN)
    w.engine.step(avail(4) + 3 * MIN)
    assert SPY in w.engine.pending
    w.client.connected = False  # reinicio del proceso a mitad de la venta

    again = world({_day(3): Direction.LONG}, UP, partials=True, tmp=tmp_path, client=w.client)
    w.client.execute(order.order_ref, quantity=1, price=106.0, at=avail(4) + 4 * MIN)
    w.client.execute(order.order_ref, quantity=2, price=106.0, at=avail(4) + 4 * MIN + timedelta(seconds=1))
    again.engine.step(avail(4) + 5 * MIN)
    assert again.notes("ejecutado en el broker") == [] and again.notes("orden manual") == []
    assert SPY in again.engine.stops and SPY not in again.engine.pending
    assert [p.quantity for p in again.broker.state(avail(4) + 6 * MIN).positions] == [5]


@pytest.mark.parametrize("stop_kind", [StopKind.FIXED, StopKind.TRAILING])
def test_posicion_cerrada_por_el_stop_no_deja_restos(stop_kind: StopKind) -> None:
    w = world({_day(3): Direction.LONG}, partials=True, stop_kind=stop_kind)
    open_long(w)
    assert SPY in w.engine._state.partials
    stop = w.broker.protective_orders()[0]
    w.client.execute(stop.order_ref, price=95.0, at=avail(3) + 6 * MIN)
    w.engine.step(avail(3) + 10 * MIN)
    assert w.engine.stops == {} and w.engine._state.partials == {}


# --- apagones con las ejecuciones en la mano -------------------------------------------------------------------------


def _reborn(w: World, script: dict[datetime, Direction], tmp: Path) -> World:
    w.client.connected = False
    return world(script, tmp=tmp, client=w.client)


def test_dos_ejecuciones_identicas_con_un_reinicio_en_medio_cuentan_las_dos(tmp_path: Path) -> None:
    """IBKR reparte una orden en trozos iguales (mismo segundo, cantidad y precio). Al volver a arrancar, el segundo
    se tomaba por una repetición del primero: el diario y el resultado de la operación se quedaban cortos."""
    script = {_day(3): Direction.LONG}
    w = world(script, tmp=tmp_path)
    w.engine.step(avail(3))
    entry = w.client.last_ref()
    w.client.execute(entry, quantity=5, at=avail(3) + MIN)
    w.engine.step(avail(3) + 5 * MIN)
    w.client.execute(entry, quantity=5, at=avail(3) + MIN)
    again = _reborn(w, script, tmp_path)
    again.engine.step(avail(3) + 10 * MIN)
    assert [f.quantity for f in w.journal.fills + again.journal.fills] == [5, 5]
    assert SPY not in again.engine.pending and again.engine.ledger.to_dict()["open"][0]["quantity"] == 10


def test_un_lote_igual_al_anterior_que_no_llego_a_apuntarse_se_repite(tmp_path: Path) -> None:
    script = {_day(3): Direction.LONG}
    w = world(script, tmp=tmp_path)
    w.engine.step(avail(3))
    entry = w.client.last_ref()
    w.client.execute(entry, quantity=5, at=avail(3) + MIN)
    w.engine.step(avail(3) + 5 * MIN)
    w.client.execute(entry, quantity=5, at=avail(3) + MIN)
    assert len(w.broker.fills(avail(3) + 10 * MIN)) == 1  # entregado, pero se va la luz antes de apuntarlo
    again = _reborn(w, script, tmp_path)
    again.engine.step(avail(3) + 15 * MIN)
    assert [f.quantity for f in again.journal.fills] == [5]


def test_un_stop_que_salta_con_el_ordenador_apagado_hasta_otro_dia(tmp_path: Path) -> None:
    """IB Gateway ya no repite esa ejecución. El motor no arrancaba («descuadre de posiciones») hasta que una persona lo
    mirase; ahora sigue como si hubiera visto saltar el stop: lo apunta, hace la pausa y no manda nada."""
    script = {_day(i): Direction.LONG for i in range(3, 9)}
    w = world(script, tmp=tmp_path, client=surface_account())
    open_long(w)
    w.client.execute(w.last(OrderAction.SELL, "STP").order_ref, price=94.8, at=avail(3) + 60 * MIN)
    sent = len(w.client.placed)
    w.client.midnight()
    again = _reborn(w, script, tmp_path)
    again.engine.step(avail(4))
    assert [(f.instrument, f.quantity, f.price) for f in again.journal.fills] == [(SPY, -10, 95.0)]
    assert again.notes("stop fixed ejecutado en el broker") == ["stop fixed ejecutado en el broker: -10 a 95"]
    assert len(again.notes("los costes son estimados")) == 1 and again.notes("orden manual") == []
    assert SPY not in again.engine.stops and SPY in again.engine._state.stopped_out
    again.engine.step(avail(5))
    assert len(again.notes("pausa tras el stop")) >= 1 and len(w.client.placed) == sent


def test_una_posicion_vendida_a_mano_en_ibkr_detiene_el_bot_y_se_avisa(tmp_path: Path) -> None:
    """El bot dejaba de abrir posiciones sin decirlo en ningún sitio, con el stop de lo vendido aún vivo; y si el precio
    llegaba al nivel del stop, vendía otra vez: un corto que nadie había decidido."""
    w = world({_day(3): Direction.LONG}, [100.0] * 5 + [90.0] * 10, tmp=tmp_path, client=surface_account())
    open_long(w)
    stop, sent = w.last(OrderAction.SELL, "STP").order_ref, len(w.client.placed)
    w.client.manual_trade(w.broker._contract(SPY), -10, 101.0)
    for minutes in (0, 5, 10):
        w.engine.step(avail(4) + minutes * MIN)
    (note,) = w.notes("sistema detenido")
    assert "libro 10 vs IBKR 0" in note and w.client.cancel_requests == [stop]
    (alert,) = messages_from_entries([{"tipo": "note", "at": avail(4).isoformat(), "mensaje": note}])
    assert (alert.title, alert.priority) == ("Aviso del motor", "high")
    for i in (5, 6, 7):  # el precio cae por debajo del stop
        w.engine.step(avail(i))
    assert len(w.client.placed) == sent and len(w.notes("sistema detenido")) == 1


def test_un_cierre_que_se_queda_a_medias_deja_el_resto_con_su_stop() -> None:
    """Una venta del día ejecutada solo en parte al cerrar la bolsa: el motor olvidaba el stop de lo que quedaba."""
    w = world({_day(3): Direction.LONG, _day(5): Direction.SHORT})
    open_long(w)
    w.engine.step(avail(5))
    close = w.client.last_ref()
    w.client.execute(close, quantity=6, at=avail(5) + MIN)
    w.client.finish(close, OrderStatus.CANCELLED, "fin de sesión")
    w.engine.step(avail(5) + 5 * MIN)
    assert SPY not in w.engine.pending and w.engine.stops[SPY].direction is Direction.LONG
    assert [o.quantity for o in w.broker.protective_orders()] == [4]
    assert not w.notes("sin stop conocido")
