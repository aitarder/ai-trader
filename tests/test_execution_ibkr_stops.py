"""Stop vivo en IBKR (decisión #29, S15) con el cliente falso: se coloca tras la entrada, se mantiene y no estorba."""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path

import pytest

from core.contracts import Direction, StopKind
from execution.ibkr_broker import IbkrBroker
from execution.ibkr_client import (
    BrokerConnectionError,
    BrokerError,
    ContractSpec,
    OrderAction,
    OrderStatus,
    SecType,
)
from tests.helpers_execution import AAPL, BTC, SPY, T0, FakeCosts, FakeIbkrClient, make_broker, make_settings, verdict

T1 = T0 + timedelta(minutes=5)
T2 = T0 + timedelta(minutes=10)
T3 = T0 + timedelta(minutes=15)
SPY_C = ContractSpec(SecType.STOCK, "SPY", "USD", "SMART")
BTC_C = ContractSpec(SecType.CRYPTO, "BTC", "USD", "PAXOS")


def stop_world(client: FakeIbkrClient | None = None, *, tmp: Path | None = None) -> tuple[IbkrBroker, FakeIbkrClient]:
    return make_broker(client, tmp=tmp, protective_stops=True)


def enter(
    broker: IbkrBroker,
    client: FakeIbkrClient,
    *,
    direction: Direction = Direction.LONG,
    quantity: float = 10,
    price: float = 100.0,
    kind: StopKind = StopKind.FIXED,
    distance: float = 0.05,
) -> None:
    broker.submit(verdict(SPY, direction, quantity, stop_distance=distance, stop_kind=kind), T0)
    client.execute(client.last_ref(), price=price)
    broker.fills(T1)


def live_stops(broker: IbkrBroker) -> list[str]:
    return [o.order_ref for o in broker.protective_orders()]


def test_the_entry_fill_leaves_a_fixed_stop_alive() -> None:
    broker, client = stop_world()
    enter(broker, client)
    stop = client.placed[-1]
    assert (stop.order_type, stop.action, stop.quantity, stop.tif) == ("STP", OrderAction.SELL, 10, "GTC")
    assert stop.stop_price == 95.0 and stop.contract == SPY_C
    assert live_stops(broker) == [stop.order_ref]
    assert broker.open_orders() == [] and broker.pending_instruments() == frozenset()


def test_trailing_uses_a_native_trailing_order() -> None:
    broker, client = stop_world()
    enter(broker, client, kind=StopKind.TRAILING, distance=0.04)
    stop = client.placed[-1]
    assert (stop.order_type, stop.trailing_percent, stop.stop_price) == ("TRAIL", 4.0, None)


def test_short_stop_buys_above_the_entry() -> None:
    broker, client = stop_world()
    enter(broker, client, direction=Direction.SHORT)
    stop = client.placed[-1]
    assert (stop.action, stop.order_type, stop.stop_price) == (OrderAction.BUY, "STP", 105.0)


def test_stop_level_is_rounded_to_the_tick_never_looser() -> None:
    broker, client = stop_world()
    client.ticks[SPY_C.key] = 0.05
    enter(broker, client, price=100.03, distance=0.05)  # 95,0285 → 95,05 (largo: hacia arriba)
    assert client.placed[-1].stop_price == pytest.approx(95.05)


def test_crypto_uses_a_stop_limit_and_falls_back_to_fixed_for_trailing(caplog: pytest.LogCaptureFixture) -> None:
    client = FakeIbkrClient(prices={BTC_C.key: 50_000.0}, ticks={BTC_C.key: 0.25})
    broker, _ = stop_world(client)
    broker.submit(verdict(BTC, Direction.LONG, 0.01, stop_distance=0.05, stop_kind=StopKind.TRAILING), T0)
    client.execute(client.last_ref(), price=50_000.0)
    with caplog.at_level(logging.WARNING):
        broker.fills(T1)
    stop = client.placed[-1]
    assert (stop.order_type, stop.tif, stop.stop_price) == ("STP LMT", "GTC", 47_500.0)
    assert stop.limit_price == 47_025.0  # 47.500 − 1 % de tope de deslizamiento
    assert "trailing" in caplog.text


def test_partial_fill_is_covered_and_the_stop_is_replaced_when_the_position_grows() -> None:
    broker, client = stop_world()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    entry = client.last_ref()
    client.execute(entry, quantity=4, price=100.0)
    broker.fills(T1)
    first = client.placed[-1]
    assert (first.order_type, first.quantity) == ("STP", 4)
    client.execute(entry, quantity=6, price=100.0)
    broker.fills(T2)  # pide cancelar el stop de 4
    assert client.cancel_requests == [first.order_ref]
    broker.fills(T3)  # IBKR confirmó: repone por 10
    assert client.placed[-1].quantity == 10 and client.placed[-1] is not first
    assert live_stops(broker) == [client.placed[-1].order_ref]


def test_an_executed_stop_comes_out_as_a_fill_and_clears_the_position() -> None:
    broker, client = stop_world()
    enter(broker, client)
    stop_ref = client.last_ref()
    client.execute(stop_ref, price=94.0, at=T0 + timedelta(minutes=7))
    (fill,) = broker.fills(T2)
    assert (fill.quantity, fill.price) == (-10, 94.0)
    assert broker.state(T2).positions == ()
    broker.fills(T3)
    assert live_stops(broker) == [] and len(client.placed) == 2  # no se repone un stop sin posición


def test_flat_cancels_the_stop_first_and_closes_after_the_confirmation() -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, _ = stop_world(client)
    enter(broker, client)
    stop_ref = client.last_ref()
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    assert client.cancel_requests == [stop_ref]
    assert len(client.placed) == 2  # el cierre espera: con el stop vivo se podría abrir un corto
    assert SPY in broker.pending_instruments()
    client.finish(stop_ref, OrderStatus.CANCELLED)
    broker.fills(T3)
    close = client.placed[-1]
    assert (close.order_type, close.action, close.quantity) == ("MKT", OrderAction.SELL, 10)
    client.execute(close.order_ref, price=99.0)
    broker.fills(T3)
    broker.fills(T3)
    assert live_stops(broker) == [] and len(client.placed) == 3  # ni se repone el stop ni queda la especificación


def test_flat_with_instant_cancellation_closes_in_the_same_call() -> None:
    broker, client = stop_world()
    enter(broker, client)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    assert (client.placed[-1].order_type, client.placed[-1].quantity) == ("MKT", 10)


def test_a_stop_that_fires_while_the_flat_waits_leaves_nothing_to_close() -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, _ = stop_world(client)
    enter(broker, client)
    stop_ref = client.last_ref()
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    client.execute(stop_ref, price=94.0, at=T0 + timedelta(minutes=6))  # se ejecutó antes de la cancelación
    (fill,) = broker.fills(T3)
    assert fill.quantity == -10
    assert len(client.placed) == 2  # no hay segundo cierre: el libro ya está en 0


def test_kill_switch_does_not_cancel_the_stop() -> None:
    broker, client = stop_world()
    enter(broker, client)
    broker.configure(allocated_capital=10_000.0, kill_switch_active=True)
    broker.fills(T2)
    assert client.cancel_requests == [] and len(live_stops(broker)) == 1


def test_a_new_entry_is_allowed_with_a_live_stop_and_the_stop_follows() -> None:
    broker, client = stop_world()
    enter(broker, client)
    broker.submit(verdict(SPY, Direction.LONG, 5, stop_distance=0.1), T2)
    add = client.last_ref()
    client.execute(add, price=110.0)
    broker.fills(T3)
    broker.fills(T3 + timedelta(minutes=1))
    stop = client.placed[-1]
    # precio medio (10×100 + 5×110) / 15 = 103,33 y distancia nueva 10 % → 93,0
    assert (stop.quantity, stop.stop_price) == (15, 93.0)


def test_without_the_setting_no_stop_is_placed() -> None:
    broker, client = make_broker()  # los tests de otras piezas lo apagan
    enter(broker, client)
    assert len(client.placed) == 1 and broker.protective_orders() == []


def test_a_rejected_stop_is_retried_on_the_next_sync(caplog: pytest.LogCaptureFixture) -> None:
    broker, client = stop_world()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    client.place_error = BrokerError("precio fuera de rango")
    with caplog.at_level(logging.ERROR):
        broker.fills(T1)
    assert "stop de STK:SPY:USD no enviado" in caplog.text and broker.protective_orders() == []
    ((instrument, note),) = broker.take_notes()  # también al diario: hasta que lo haya, IBKR no protege nada
    assert instrument == SPY and note.startswith("no se pudo dejar puesto el stop") and "fuera de rango" in note
    broker.fills(T2)
    assert len(live_stops(broker)) == 1 and client.placed[-1].order_type == "STP"


def test_a_stop_without_a_valid_tick_is_retried_until_ibkr_gives_one(caplog: pytest.LogCaptureFixture) -> None:
    broker, client = stop_world()
    client.ticks[SPY_C.key] = 0.0
    enter(broker, client)
    assert "stop de STK:SPY:USD no enviado" in caplog.text and broker.protective_orders() == []
    client.ticks[SPY_C.key] = 0.01
    broker.fills(T2)
    assert [o.quantity for o in broker.protective_orders()] == [10]


def test_a_connection_lost_while_sending_the_stop_leaves_exactly_one() -> None:
    broker, client = stop_world()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    client.drop_on_place = True
    with pytest.raises(BrokerConnectionError):
        broker.fills(T1)
    broker.fills(T2)
    broker.fills(T3)
    alive = [o for o in client.orders.values() if o.request.order_type == "STP" and not o.status.is_terminal]
    assert len(alive) == 1 and live_stops(broker) == [alive[0].request.order_ref]


def test_a_stop_lost_after_reconnecting_is_replaced() -> None:
    client = FakeIbkrClient(forget_orders_on_reconnect=True)
    broker, _ = stop_world(client)
    enter(broker, client)
    first = client.last_ref()
    client.connected = False  # se cae la conexión; IBKR olvida la orden
    broker.fills(T2)  # reconecta: la marca perdida
    broker.fills(T3)
    assert broker.protective_orders() and broker.protective_orders()[0].order_ref != first


def test_restart_keeps_the_stop_and_does_not_duplicate_it(tmp_path: Path) -> None:
    broker, client = stop_world(tmp=tmp_path)
    enter(broker, client)
    broker.ack_fills()
    broker.disconnect()
    reborn = IbkrBroker(client, FakeCosts(), make_settings(tmp_path, protective_stops=True))
    reborn.configure(allocated_capital=10_000, kill_switch_active=False)
    reborn.fills(T2)
    assert len(client.placed) == 2 and len(reborn.protective_orders()) == 1
    reborn.submit(verdict(SPY, Direction.FLAT, 10), T3)  # y el FLAT sigue sabiendo cancelarlo
    assert len(client.cancel_requests) == 1


def test_two_instruments_have_their_own_stops() -> None:
    broker, client = stop_world()
    enter(broker, client)
    broker.submit(verdict(AAPL, Direction.LONG, 3, stop_distance=0.1), T1)
    client.execute(client.last_ref(), price=200.0)
    broker.fills(T2)
    stops = {o.instrument.symbol: o for o in broker.protective_orders()}
    assert set(stops) == {"SPY", "AAPL"}
    assert {r.stop_price for r in client.placed if r.order_type == "STP"} == {95.0, 180.0}


def test_the_stop_survives_a_blocked_entry_attempt_with_the_kill_switch() -> None:
    broker, client = stop_world()
    enter(broker, client)
    broker.configure(allocated_capital=10_000.0, kill_switch_active=True)
    broker.submit(verdict(SPY, Direction.LONG, 5), T2)  # ignorada
    broker.fills(T3)
    assert len(live_stops(broker)) == 1 and len(client.placed) == 2


class AutoFillClient(FakeIbkrClient):
    """IBKR en horario: ejecuta las entradas a mercado en cuanto procesa mensajes (o las rechaza)."""

    reject: bool = False

    def pump(self) -> None:
        super().pump()
        for ref, order in list(self.orders.items()):
            if order.request.order_type == "MKT" and not order.status.is_terminal:
                if self.reject:
                    self.finish(ref, OrderStatus.REJECTED, "sin KID")
                else:
                    self.execute(ref, price=100.0 if len(self.execs) == 0 else 110.0)


def test_the_stop_goes_out_in_the_same_step_as_the_entry() -> None:
    # 16-12: el stop de UNH salió en el paso siguiente al de su entrada y la posición estuvo ~10 min sin stop en IBKR.
    sleeps: list[float] = []
    broker, client = make_broker(AutoFillClient(), protective_stops=True, sleeps=sleeps)
    broker.submit(verdict(SPY, Direction.SHORT, 5, stop_distance=0.05), T0)
    stop = client.placed[-1]
    assert (stop.order_type, stop.action, stop.quantity, stop.stop_price) == ("STP", OrderAction.BUY, 5, 105.0)
    assert live_stops(broker) == [stop.order_ref] and sleeps == []
    # El Fill llega al motor en el paso siguiente, como siempre, y el stop no se duplica.
    assert len(broker.fills(T1)) == 1 and live_stops(broker) == [stop.order_ref] and len(client.placed) == 2


def test_an_entry_that_grows_the_position_replaces_the_stop_in_the_same_step() -> None:
    sleeps: list[float] = []
    broker, client = make_broker(AutoFillClient(), protective_stops=True, sleeps=sleeps)
    broker.submit(verdict(SPY, Direction.LONG, 10, stop_distance=0.05), T0)
    broker.submit(verdict(SPY, Direction.LONG, 5, stop_distance=0.1, at=T2), T2)
    stop = client.placed[-1]
    # precio medio (10×100 + 5×110) / 15 = 103,33 y distancia nueva 10 % → 93,0; el viejo se canceló antes
    assert (stop.order_type, stop.quantity, stop.stop_price) == ("STP", 15, 93.0)
    assert live_stops(broker) == [stop.order_ref] and sum(sleeps) <= 1.0


def test_an_entry_that_does_not_fill_in_time_gets_its_stop_on_the_next_sync() -> None:
    sleeps: list[float] = []
    broker, client = make_broker(protective_stops=True, sleeps=sleeps, entry_fill_wait_s=1.0)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)  # mercado cerrado: la orden espera a la apertura
    assert live_stops(broker) == [] and sum(sleeps) == pytest.approx(1.0)
    client.execute(client.last_ref(), price=100.0)
    broker.fills(T1)
    assert len(live_stops(broker)) == 1


def test_a_rejected_entry_does_not_wait_nor_place_a_stop() -> None:
    sleeps: list[float] = []
    rejecting = AutoFillClient()
    rejecting.reject = True
    broker, client = make_broker(rejecting, protective_stops=True, sleeps=sleeps)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    assert sleeps == [] and live_stops(broker) == [] and len(client.placed) == 1


def test_without_waiting_the_stop_comes_on_the_next_sync_as_before() -> None:
    broker, client = make_broker(AutoFillClient(), protective_stops=True, entry_fill_wait_s=0)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    assert live_stops(broker) == []
    broker.fills(T1)
    assert len(live_stops(broker)) == 1


def test_a_resent_trailing_stop_never_goes_back() -> None:
    """Largo a 100 con trailing del 5 %: sube a 120 (stop 114) y baja a 116. Reponer el stop lo deja en 114."""
    broker, client = stop_world()
    enter(broker, client, kind=StopKind.TRAILING)
    client.prices[SPY_C.key] = 120.0
    broker.state(T2)
    client.prices[SPY_C.key] = 116.0
    broker.state(T2)
    client.finish(client.last_ref(), OrderStatus.CANCELLED)
    broker.fills(T3)
    stop = client.placed[-1]
    assert (stop.order_type, stop.trailing_percent, stop.trail_stop_price) == ("TRAIL", 5.0, 114.0)


def test_a_resent_trailing_stop_of_a_short_never_goes_back() -> None:
    broker, client = stop_world()
    enter(broker, client, direction=Direction.SHORT, kind=StopKind.TRAILING)
    for price in (80.0, 83.0):
        client.prices[SPY_C.key] = price
        broker.state(T2)
    client.finish(client.last_ref(), OrderStatus.CANCELLED)
    broker.fills(T3)
    assert client.placed[-1].trail_stop_price == 84.0


def test_the_best_trailing_level_survives_a_restart(tmp_path: Path) -> None:
    broker, client = stop_world(tmp=tmp_path)
    enter(broker, client, kind=StopKind.TRAILING)
    client.prices[SPY_C.key] = 120.0
    broker.state(T2)
    again, _ = stop_world(client, tmp=tmp_path)
    client.prices[SPY_C.key] = 116.0
    again.state(T3)
    client.finish(client.last_ref(), OrderStatus.CANCELLED)
    again.fills(T3)
    assert client.placed[-1].trail_stop_price == 114.0


def test_a_partial_exit_keeps_the_level_a_trailing_stop_had_reached() -> None:
    broker, client = stop_world()
    enter(broker, client, kind=StopKind.TRAILING)
    for price in (120.0, 116.0):
        client.prices[SPY_C.key] = price
        broker.state(T2)
    assert broker.trail_stop(SPY)
    broker.submit_partial(verdict(SPY, Direction.FLAT, 4), T2)
    stop = client.placed[-1]
    assert (stop.quantity, stop.trail_stop_price) == (6, 114.0)  # antes volvía a la entrada (100)


def test_the_engine_best_price_raises_the_level_of_a_resent_stop() -> None:
    """Posición de antes de apuntar el mejor precio: el motor sabe que llegó a 120 y el stop se repone en 114."""
    broker, client = stop_world()
    enter(broker, client, kind=StopKind.TRAILING)
    client.prices[SPY_C.key] = 110.0
    broker.state(T2)
    broker.note_trailing_best(SPY, 1.2)
    broker.note_trailing_best(SPY, 1.05)  # uno peor no lo baja
    client.finish(client.last_ref(), OrderStatus.CANCELLED)
    broker.fills(T3)
    assert client.placed[-1].trail_stop_price == 114.0
