"""IBKR con órdenes limitadas / al cierre (S31) y salidas parciales con el stop redimensionado (S38)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from core.contracts import Direction, RiskVerdict
from execution.ib_async_client import _IB_DATA_TYPES, SOURCE_HISTORY
from execution.ibkr_broker import _STALE_SOURCES, IbkrBroker
from execution.ibkr_client import BrokerConnectionError, BrokerError, OrderAction, OrderStatus
from execution.order_style import OrderStyle
from tests.helpers_execution import BTC, SPY, T0, FakeCosts, FakeIbkrClient, make_settings, verdict

T1 = T0 + timedelta(minutes=5)
T2 = T0 + timedelta(minutes=10)
T3 = T0 + timedelta(minutes=40)
T4 = T0 + timedelta(minutes=45)


def style(**limit: object) -> OrderStyle:
    base = {"enabled": True, "margin": 0.001, "timeout_minutes": 30, "on_timeout": "cancel"}
    return OrderStyle.from_dict({"limit": {**base, **limit}})


def world(
    order_style: OrderStyle | None = None,
    *,
    client: FakeIbkrClient | None = None,
    tmp: Path | None = None,
    stops: bool = False,
) -> tuple[IbkrBroker, FakeIbkrClient]:
    client = client or FakeIbkrClient()
    client.prices.setdefault("STK:SPY:USD", 100.0)
    broker = IbkrBroker(
        client,
        FakeCosts(),
        make_settings(tmp, protective_stops=stops),
        initial_cash=10_000.0,
        sleep=lambda _: None,
        order_style=order_style,
    )
    broker.configure(allocated_capital=10_000.0, kill_switch_active=False)
    return broker, client


def partial_verdict(quantity: float) -> RiskVerdict:
    return verdict(SPY, Direction.FLAT, quantity)


# ---------------------------------------------------------------------------------------------- S31


def test_without_style_everything_stays_at_market() -> None:
    broker, client = world()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    assert client.placed[-1].order_type == "MKT"


def test_limit_entry_goes_below_the_known_price_and_measures_the_saving() -> None:
    broker, client = world(style())
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    order = client.placed[-1]
    assert (order.order_type, order.limit_price, order.action) == ("LMT", 99.9, OrderAction.BUY)
    client.execute(order.order_ref, price=99.9)
    broker.fills(T1)
    [record] = broker.take_execution_records()
    assert record.kind == "limit" and record.ref_price == 100.0 and record.price == 99.9
    assert abs((record.saving or 0) - 1.0) < 1e-9
    assert broker.take_execution_records() == []


@pytest.mark.parametrize("source", ["ibkr_ultimo_cierre", "ibkr_diferido", "ibkr_diferido_congelado", "ibkr_congelado"])
def test_a_price_that_is_not_live_never_sets_the_limit(source: str) -> None:
    broker, client = world(style())
    client.price_sources["STK:SPY:USD"] = source  # sin datos de EE. UU. IBKR da el cierre de ayer
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    assert (client.placed[-1].order_type, client.placed[-1].limit_price) == ("MKT", None)


def test_the_stale_sources_are_the_ones_the_real_client_reports() -> None:
    reported = {SOURCE_HISTORY, *(name for kind, name in _IB_DATA_TYPES.items() if kind != 1)}
    assert reported == _STALE_SOURCES


def test_an_unfilled_limit_is_cancelled_when_it_expires() -> None:
    broker, client = world(style())
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    ref = client.last_ref()
    broker.fills(T1)
    assert client.cancel_requests == []
    broker.fills(T3)  # 40 min > 30: se pide cancelar
    assert client.cancel_requests == [ref]
    broker.fills(T4)
    [record] = broker.take_execution_records()
    assert record.kind == "limit_cancelled" and record.price is None
    assert broker.pending_instruments() == frozenset()
    assert len(client.placed) == 1  # con on_timeout: cancel no se manda nada más


def test_on_timeout_market_sends_the_rest_at_market() -> None:
    broker, client = world(style(on_timeout="market"))
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    ref = client.last_ref()
    client.execute(ref, quantity=4, price=99.9)
    broker.fills(T1)
    broker.fills(T3)
    broker.fills(T4)
    rest = client.placed[-1]
    assert (rest.order_type, rest.quantity, rest.action) == ("MKT", 6, OrderAction.BUY)
    [record] = broker.take_execution_records()
    assert record.kind == "limit_market" and record.quantity == 4
    broker.fills(T4 + timedelta(minutes=5))
    assert len(client.placed) == 2  # el resto sale una sola vez


def test_kill_switch_does_not_send_the_rest_of_an_entry() -> None:
    broker, client = world(style(on_timeout="market"))
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    broker.fills(T1)
    broker.configure(allocated_capital=10_000.0, kill_switch_active=True)
    broker.fills(T4)
    broker.fills(T4 + timedelta(minutes=5))
    assert len(client.placed) == 1


def test_a_flat_while_the_limit_expires_sells_what_was_bought_and_no_rest_goes_out() -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, client = world(style(on_timeout="market"), client=client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    entry = client.last_ref()
    client.execute(entry, quantity=4, price=99.9)
    broker.fills(T3)  # caducada: se pide su cancelación
    broker.submit(verdict(SPY, Direction.FLAT, 4), T3)
    client.finish(entry, OrderStatus.CANCELLED)
    broker.fills(T4)
    assert [(o.action, o.quantity) for o in client.placed] == [(OrderAction.BUY, 10), (OrderAction.SELL, 4)]


def test_a_rest_that_ibkr_refuses_does_not_break_the_step(caplog: pytest.LogCaptureFixture) -> None:
    broker, client = world(style(on_timeout="market"))
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.place_error = BrokerError("sin poder de compra")
    broker.fills(T3)
    broker.fills(T4)
    assert "resto de" in caplog.text and "sin poder de compra" in caplog.text
    assert len(client.placed) == 1 and broker.pending_instruments() == frozenset()


def test_a_connection_lost_while_sending_the_rest_is_not_swallowed() -> None:
    broker, client = world(style(on_timeout="market"))
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.drop_on_place = True
    with pytest.raises(BrokerConnectionError):
        broker.fills(T3)
    rest = client.last_ref()
    client.execute(rest, price=100.0)  # la orden sí había llegado a IBKR
    broker.fills(T4)
    assert [p.quantity for p in broker.state(T4).positions] == [10]
    assert len(client.placed) == 2


@pytest.mark.parametrize("filled,expected", [(True, ("loc", 10.0, 100.2)), (False, ("loc_cancelled", 10.0, None))])
def test_a_limit_on_close_is_measured_filled_or_not(filled: bool, expected: tuple[str, float, float | None]) -> None:
    loc = OrderStyle.from_dict({"close": {"enabled": True, "kind": "loc", "loc_margin": 0.005, "daily_only": False}})
    broker, client = world(loc)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    if filled:
        client.execute(client.last_ref(), price=100.2)
    else:
        client.finish(client.last_ref(), OrderStatus.CANCELLED)
    broker.fills(T1)
    [record] = broker.take_execution_records()
    assert (record.kind, record.quantity, record.price) == expected


def test_a_market_on_close_is_measured_only_if_it_fills() -> None:
    moc = OrderStyle.from_dict({"close": {"enabled": True, "kind": "moc", "daily_only": False}})
    broker, client = world(moc)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.finish(client.last_ref(), OrderStatus.CANCELLED)
    broker.fills(T1)
    assert broker.take_execution_records() == []
    broker.submit(verdict(SPY, Direction.LONG, 10), T2)
    client.execute(client.last_ref(), price=100.1)
    broker.fills(T3)
    assert [(r.kind, r.price) for r in broker.take_execution_records()] == [("moc", 100.1)]


def test_a_limit_without_a_valid_tick_is_not_sent() -> None:
    broker, client = world(style())
    client.ticks["STK:SPY:USD"] = 0.0
    with pytest.raises(BrokerError, match="tick mínimo inválido"):
        broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    assert client.placed == [] and broker.pending_instruments() == frozenset()


def test_exits_stay_at_market_unless_configured() -> None:
    broker, client = world(style())
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=99.9)
    broker.fills(T1)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    assert client.placed[-1].order_type == "MKT"


def test_close_orders_only_for_daily_assets() -> None:
    moc = OrderStyle.from_dict({"close": {"enabled": True, "kind": "moc"}})
    broker, client = world(moc.with_daily([SPY]))
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    assert (client.placed[-1].order_type, client.placed[-1].tif) == ("MOC", "DAY")
    broker2, client2 = world(moc)
    broker2.submit(verdict(SPY, Direction.LONG, 10), T0)
    assert client2.placed[-1].order_type == "MKT"


def test_loc_has_a_cap_on_the_tick() -> None:
    loc = OrderStyle.from_dict({"close": {"enabled": True, "kind": "loc", "loc_margin": 0.005, "daily_only": False}})
    broker, client = world(loc)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    assert (client.placed[-1].order_type, client.placed[-1].limit_price) == ("LOC", 100.5)


def test_crypto_keeps_its_marketable_ioc_limit() -> None:
    client = FakeIbkrClient()
    client.prices["CRYPTO:BTC:USD"] = 50_000.0
    broker, client = world(style(), client=client)
    broker.submit(verdict(BTC, Direction.LONG, 0.01), T0)
    assert (client.placed[-1].order_type, client.placed[-1].tif) == ("LMT", "IOC")


def test_without_a_known_price_the_order_goes_at_market() -> None:
    client = FakeIbkrClient()
    client.prices["STK:SPY:USD"] = float("nan")
    broker, client = world(style(), client=client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    assert client.placed[-1].order_type == "MKT"


# ---------------------------------------------------------------------------------------------- S38


def enter(broker: IbkrBroker, client: FakeIbkrClient, quantity: float = 10) -> str:
    broker.submit(verdict(SPY, Direction.LONG, quantity), T0)
    client.execute(client.last_ref(), price=100.0)
    broker.fills(T1)
    stop = client.placed[-1]
    assert stop.order_type == "STP" and stop.quantity == quantity
    return stop.order_ref


def test_partial_exit_resizes_the_broker_stop_first() -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, client = world(client=client, stops=True)
    old_stop = enter(broker, client)
    sent = len(client.placed)
    broker.submit_partial(partial_verdict(4), T2)
    assert client.cancel_requests == [old_stop] and len(client.placed) == sent  # IBKR aún no lo ha confirmado
    assert SPY in broker.pending_instruments()  # el motor no la da por perdida mientras espera
    client.finish(old_stop, OrderStatus.CANCELLED)
    broker.fills(T2 + timedelta(minutes=1))  # IBKR confirmó: salen la parcial y el stop del resto
    partial, stop = client.placed[sent:]
    assert (partial.order_type, partial.action, partial.quantity) == ("MKT", OrderAction.SELL, 4)
    assert (stop.order_type, stop.quantity, stop.stop_price) == ("STP", 6, 95.0)
    client.execute(partial.order_ref, price=110.0)
    fills = broker.fills(T3)
    assert [f.quantity for f in fills] == [-4]
    assert len(client.placed) == sent + 2  # el stop de 6 ya cubre lo que queda
    assert [o.quantity for o in broker.protective_orders()] == [6]


def test_breakeven_moves_the_resized_stop_to_the_entry() -> None:
    broker, client = world(stops=True)
    enter(broker, client)
    assert broker.move_stop_to_breakeven(SPY)
    broker.submit_partial(partial_verdict(4), T2)
    assert client.placed[-1].stop_price == 100.0


def test_a_cancelled_partial_gives_the_whole_position_its_stop_back() -> None:
    broker, client = world(stops=True)
    enter(broker, client)
    broker.submit_partial(partial_verdict(4), T2)
    broker.fills(T2 + timedelta(minutes=1))
    partial = next(o for o in client.placed if o.action is OrderAction.SELL and o.order_type == "MKT")
    client.finish(partial.order_ref, OrderStatus.CANCELLED, "rechazada")
    broker.fills(T3)
    broker.fills(T4)
    assert [o.quantity for o in broker.protective_orders()] == [10]


def test_flat_cancels_a_waiting_partial_and_closes_everything() -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, client = world(client=client, stops=True)
    old_stop = enter(broker, client)
    broker.submit_partial(partial_verdict(4), T2)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    client.finish(old_stop, OrderStatus.CANCELLED)
    broker.fills(T3)
    close = client.placed[-1]
    assert (close.action, close.quantity, close.order_type) == (OrderAction.SELL, 10, "MKT")


def test_flat_during_a_live_partial_cancels_it_and_closes_the_rest() -> None:
    broker, client = world()  # sin stop del broker: la parcial sale al momento
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    broker.fills(T1)
    broker.submit_partial(partial_verdict(4), T2)
    partial = client.placed[-1]
    assert partial.quantity == 4
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    assert client.cancel_requests == [partial.order_ref]
    broker.fills(T3)
    assert (client.placed[-1].quantity, client.placed[-1].action) == (10, OrderAction.SELL)


def test_a_partial_that_would_close_everything_is_ignored() -> None:
    broker, client = world()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    broker.fills(T1)
    sent = len(client.placed)
    broker.submit_partial(partial_verdict(10), T2)
    assert len(client.placed) == sent


def test_a_partial_needs_a_flat_with_a_quantity() -> None:
    broker, client = world()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    broker.fills(T1)
    for bad in (verdict(SPY, Direction.LONG, 4), partial_verdict(0)):
        with pytest.raises(ValueError, match="FLAT con cantidad positiva"):
            broker.submit_partial(bad, T2)
    assert len(client.placed) == 1


def test_a_connection_lost_while_sending_a_partial_neither_repeats_nor_loses_it() -> None:
    broker, client = world(stops=True)
    enter(broker, client)
    client.drop_on_place = True
    broker.submit_partial(partial_verdict(4), T2)
    assert not client.connected
    partial = client.last_ref()
    client.execute(partial, price=110.0)  # la orden sí había llegado a IBKR
    broker.fills(T3)
    assert [p.quantity for p in broker.state(T3).positions] == [6]
    assert [o.quantity for o in broker.protective_orders()] == [6]
    assert sum(o.action is OrderAction.SELL and o.order_type == "MKT" for o in client.placed) == 1


def test_a_partial_that_never_reached_ibkr_is_left_to_the_engine_and_the_stop_comes_back() -> None:
    client = FakeIbkrClient(forget_orders_on_reconnect=True)
    broker, client = world(client=client, stops=True)
    enter(broker, client)
    client.drop_on_place = True
    broker.submit_partial(partial_verdict(4), T2)
    broker.fills(T3)
    assert broker.pending_instruments() == frozenset()  # el motor la da por no hecha y la repite
    assert [o.quantity for o in broker.protective_orders()] == [10]


def test_the_waiting_partial_survives_a_restart(tmp_path: Path) -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, client = world(client=client, tmp=tmp_path, stops=True)
    old_stop = enter(broker, client)
    broker.submit_partial(partial_verdict(4), T2)
    again, _ = world(client=client, tmp=tmp_path, stops=True)
    assert SPY in again.pending_instruments()
    client.finish(old_stop, OrderStatus.CANCELLED)
    again.fills(T3)
    assert [r.quantity for r in client.placed[-2:]] == [4, 6]


def test_limit_fields_survive_a_restart(tmp_path: Path) -> None:
    broker, client = world(style(), tmp=tmp_path)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    again, _ = world(style(), client=client, tmp=tmp_path)
    again.fills(T3)
    assert client.cancel_requests == [client.last_ref()]


def test_ibkr_broker_counts_as_a_partial_exit_broker() -> None:
    from engine.partial_exits import SupportsPartialExit

    broker, _ = world()
    assert isinstance(broker, SupportsPartialExit)


def test_trail_stop_sends_a_trail_with_its_floor_at_the_entry() -> None:
    """Decisión #50: tras el primer parcial el stop del resto es un TRAIL que arranca en la entrada."""
    broker, client = world(stops=True)
    enter(broker, client)
    sent = len(client.placed)
    assert broker.move_stop_to_breakeven(SPY)
    assert broker.trail_stop(SPY)
    broker.submit_partial(partial_verdict(4), T2)
    _, stop = client.placed[sent:]
    assert (stop.order_type, stop.quantity, stop.trailing_percent, stop.trail_stop_price) == ("TRAIL", 6, 5.0, 100.0)


def test_trail_stop_without_a_position_does_nothing() -> None:
    broker, _ = world(stops=True)
    assert not broker.trail_stop(SPY)
    assert not broker.move_stop_to_breakeven(SPY)
