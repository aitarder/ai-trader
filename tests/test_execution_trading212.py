"""S49: ``IbkrBroker`` contra la demo de Trading 212 (falsa), con el mismo libro, stops y reconciliación que IBKR."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from core.contracts import AssetClass, Direction, Instrument, StopKind
from execution.ibkr_broker import IbkrBroker
from execution.ibkr_client import BrokerConnectionError, BrokerError
from execution.settings import IbkrSettings
from execution.trading212_client import DEMO_URL, Trading212Client
from risk.quantity import QuantityRules
from tests.helpers_execution import AAPL, FakeCosts, verdict
from tests.helpers_trading212 import FakeTrading212

RULES = QuantityRules.from_dict({"stock": {"step": 0.001, "min": 0.001}})
META = Instrument("META", AssetClass.STOCK)


def settings(tmp: Path) -> IbkrSettings:
    base = IbkrSettings.load(env={}, config={"broker": "trading212", "ibkr": {}}, root=tmp)
    return replace(base, ledger_path=tmp / "ledger.json", entry_fill_wait_s=12.0)


def client_for(server: FakeTrading212, tmp: Path) -> Trading212Client:
    return Trading212Client(
        "clave",
        "secreto",
        orders_path=tmp / "ordenes.json",
        instruments_path=tmp / "activos.json",
        http=server.http,
        clock=server.clock,
        monotonic=server.monotonic,
        sleep=server.sleep,
    )


def world(tmp: Path, server: FakeTrading212 | None = None) -> tuple[IbkrBroker, FakeTrading212]:
    server = server or FakeTrading212()
    broker = IbkrBroker(
        client_for(server, tmp),
        FakeCosts(),
        settings(tmp),
        initial_cash=230.0,
        sleep=server.sleep,
        quantity_rules=RULES,
        universe=[AAPL, META],
    )
    broker.configure(allocated_capital=230.0, kill_switch_active=False)
    return broker, server


def buy(broker: IbkrBroker, server: FakeTrading212, quantity: float = 0.4, **kw: Any) -> None:
    broker.submit(verdict(AAPL, Direction.LONG, quantity, stop_distance=0.05, **kw), server.now)


def later(server: FakeTrading212, minutes: float = 5) -> None:
    server.sleep(minutes * 60)


def test_buys_a_fraction_with_its_cost_and_leaves_the_stop(tmp_path: Path) -> None:
    broker, server = world(tmp_path)
    buy(broker, server)
    (stop,) = server.live()
    assert stop["quantity"] == -0.4
    assert server.bodies[-1]["stopPrice"] == 95.0 and server.bodies[-1]["timeValidity"] == "GOOD_TILL_CANCEL"
    later(server)
    (fill,) = broker.fills(server.now)
    assert (fill.quantity, fill.price) == (0.4, 100.0)
    assert fill.costs == pytest.approx(0.06)  # 0,15 % de 40 $, pasado de euros a dólares
    state = broker.state(server.now)
    assert state.cash == pytest.approx(230 - 40 - 0.06) and broker.halted_reason is None
    assert server.urls == {DEMO_URL.split("/api")[0]} == {"https://demo.trading212.com"}


def test_closing_cancels_the_stop_first(tmp_path: Path) -> None:
    broker, server = world(tmp_path)
    buy(broker, server)
    later(server)
    broker.fills(server.now)
    broker.submit(verdict(AAPL, Direction.FLAT, 0.4), server.now)
    later(server)
    broker.fills(server.now)
    assert server.held["AAPL_US_EQ"] == 0 and not server.pending
    assert broker.state(server.now).positions == () and broker.halted_reason is None


def test_market_closed_the_order_waits_for_the_open(tmp_path: Path) -> None:
    broker, server = world(tmp_path)
    server.open = False
    buy(broker, server)
    assert AAPL in broker.pending_instruments() and not server.live()
    later(server, 600)
    (order,) = server.live("MARKET")
    server.fill(order["id"], price=102.0)
    later(server)
    assert broker.fills(server.now)[0].price == 102.0
    assert len(server.live()) == 1


def test_a_lost_answer_never_sends_the_order_twice(tmp_path: Path) -> None:
    broker, server = world(tmp_path)
    broker.connect(server.now)
    server.drop_answer = True
    with pytest.raises(BrokerConnectionError):
        buy(broker, server)
    later(server)
    assert [f.quantity for f in broker.fills(server.now)] == [0.4]
    assert [b["kind"] for b in server.bodies] == ["market", "stop"]
    assert broker.state(server.now).positions[0].quantity == 0.4 and broker.halted_reason is None


def test_an_order_that_never_arrived_is_given_up_and_can_be_repeated(tmp_path: Path) -> None:
    broker, server = world(tmp_path)
    broker.connect(server.now)
    real = server._place
    server._place = lambda kind, body: (503, {}, "")  # type: ignore[method-assign]
    with pytest.raises(BrokerConnectionError):
        buy(broker, server)
    server._place = real  # type: ignore[method-assign]
    later(server)
    assert broker.fills(server.now) == [] and broker.pending_instruments() == frozenset()
    buy(broker, server)
    assert server.held["AAPL_US_EQ"] == 0.4


def test_trailing_stop_follows_the_price_up_and_never_down(tmp_path: Path) -> None:
    broker, server = world(tmp_path)
    buy(broker, server, stop_kind=StopKind.TRAILING)
    assert [b["stopPrice"] for b in server.bodies if b["kind"] == "stop"] == [95.0]
    for price in (100.2, 110.0, 104.0):
        server.prices["AAPL_US_EQ"] = price
        for _ in range(3):
            later(server)
            broker.fills(server.now)
            broker.state(server.now)
        assert len(server.live()) == 1
    assert [b["stopPrice"] for b in server.bodies if b["kind"] == "stop"] == [95.0, 104.5]


def test_a_stop_that_fires_while_the_computer_is_off(tmp_path: Path) -> None:
    broker, server = world(tmp_path)
    buy(broker, server)
    later(server)
    broker.fills(server.now)
    broker.ack_fills()
    broker.state(server.now)
    (stop,) = server.live()
    server.fill(stop["id"], price=94.0)
    later(server, 60 * 24 * 12)  # doce días apagado: más de lo que se guardan las órdenes terminadas
    again, _ = world(tmp_path, server)
    (fill,) = again.fills(server.now)
    assert (fill.quantity, fill.price) == (-0.4, 94.0)
    assert again.halted_reason is None and again.state(server.now).positions == ()


def test_never_goes_short(tmp_path: Path) -> None:
    broker, server = world(tmp_path)
    with pytest.raises(BrokerError, match="corto"):
        broker.submit(verdict(AAPL, Direction.SHORT, 0.4, stop_distance=0.05), server.now)
    assert server.bodies == []


def test_old_tickers_and_unknown_symbols(tmp_path: Path) -> None:
    broker, server = world(tmp_path)
    broker.submit(verdict(META, Direction.LONG, 0.05, stop_distance=0.05), server.now)
    assert server.bodies[0]["ticker"] == "FB_US_EQ"
    assert broker.state(server.now).positions[0].instrument == META
    spy = Instrument("SPY", AssetClass.STOCK)
    with pytest.raises(BrokerError, match="no está en Trading 212"):
        broker.submit(verdict(spy, Direction.LONG, 0.05, stop_distance=0.05), server.now)


def test_going_too_fast_waits_and_repeats(tmp_path: Path) -> None:
    server = FakeTrading212()
    client = client_for(server, tmp_path)
    reset = str(int((server.now + timedelta(seconds=7)).timestamp()))
    server.next_error = (429, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": reset}, "")
    client.connect("", 0, 0, 1.0)
    assert client.is_connected() and server.mono >= 7


def test_a_wrong_key_says_so_without_showing_it(tmp_path: Path) -> None:
    server = FakeTrading212(next_error=(401, {}, ""))
    with pytest.raises(BrokerError, match="demo") as info:
        client_for(server, tmp_path).connect("", 0, 0, 1.0)
    assert "secreto" in str(info.value) and "clave:" not in str(info.value)
    with pytest.raises(ValueError, match="falta la clave"):
        Trading212Client("", "")


def test_the_key_is_not_written_to_disk(tmp_path: Path) -> None:
    broker, server = world(tmp_path)
    buy(broker, server)
    text = "".join(p.read_text() for p in tmp_path.glob("*.json"))
    assert "Basic" not in text and "secreto" not in text
    assert json.loads((tmp_path / "ordenes.json").read_text())["orders"]


def test_settings_only_accept_the_demo(tmp_path: Path) -> None:
    demo = settings(tmp_path)
    assert demo.paper_account_prefixes == ("T212DEMO",)
    with pytest.raises(ValueError, match="demo"):
        replace(demo, real_money=True)
    with pytest.raises(ValueError, match="prefijos"):
        replace(demo, broker="ibkr")
    with pytest.raises(ValueError, match="broker"):
        replace(demo, broker="otro")
