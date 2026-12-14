"""S31 en el simulador: órdenes limitadas y al cierre, modelo de llenado, tiempo de espera y ahorro medido."""

from __future__ import annotations

import pytest

from backtest_and_sim.sim_broker import SimBroker
from core.contracts import Bar, Direction
from execution.order_style import CloseConfig, LimitConfig, OrderStyle, summarize
from tests.helpers_backtest_and_sim import AAPL, DAY, T0, FakeCosts, SpyReader, at, verdict

NO_COSTS = FakeCosts(rate=0.0, fixed=0.0)


def candle(i: int, open_: float, high: float, low: float, close: float) -> Bar:
    ts = T0 + i * DAY
    return Bar(AAPL, ts, ts, open_, high, low, close, 1e6)


def flat(i: int, price: float = 100.0) -> Bar:
    return candle(i, price, price, price, price)


def limit_style(**kw: object) -> OrderStyle:
    return OrderStyle(limit=LimitConfig(enabled=True, margin=0.01, **kw))  # type: ignore[arg-type]


def make(bars: list[Bar], style: OrderStyle) -> SimBroker:
    return SimBroker(SpyReader({AAPL: bars}), NO_COSTS, initial_cash=100_000.0, order_style=style, broker_stops=False)


def test_buy_limit_fills_at_the_limit_when_the_bar_trades_through_it() -> None:
    broker = make([flat(0), candle(1, 100, 101, 98, 100)], limit_style())
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    (fill,) = broker.fills(at(1))
    assert fill.price == pytest.approx(99.0)  # 100 × (1 − 1 %)
    (rec,) = broker.take_execution_records()
    assert rec.kind == "limit" and rec.saving == pytest.approx(10 * 1.0)  # mercado habría dado 100


def test_buy_limit_fills_at_the_open_when_it_gaps_below() -> None:
    broker = make([flat(0), candle(1, 97, 98, 96, 97)], limit_style())
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    (fill,) = broker.fills(at(1))
    assert fill.price == 97.0


def test_touching_the_limit_is_not_a_fill() -> None:
    broker = make([flat(0), candle(1, 100, 101, 99.0, 100)], limit_style(on_timeout="cancel"))
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    assert broker.fills(at(1)) == []
    assert broker.pending_instruments() == frozenset()  # una vela de vida: cancelada
    (rec,) = broker.take_execution_records()
    assert rec.kind == "limit_cancelled" and rec.saving is None


def test_timeout_to_market_fills_at_the_next_open_and_measures_the_cost_of_waiting() -> None:
    bars = [flat(0), candle(1, 100, 101, 99.5, 100), candle(2, 103, 104, 102, 103)]
    broker = make(bars, limit_style(on_timeout="market"))
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    assert broker.fills(at(1)) == []
    (fill,) = broker.fills(at(2))
    assert fill.price == 103.0
    (rec,) = broker.take_execution_records()
    assert rec.kind == "limit_market" and rec.saving == pytest.approx(-30.0)


def test_short_entry_uses_a_sell_limit_above() -> None:
    broker = make([flat(0), candle(1, 100, 102, 99, 100)], limit_style())
    broker.submit(verdict(AAPL, Direction.SHORT, 10), at(0))
    (fill,) = broker.fills(at(1))
    assert fill.quantity == -10 and fill.price == pytest.approx(101.0)


def test_exits_stay_at_market_by_default() -> None:
    broker = make([flat(0), flat(1), flat(2, 90)], limit_style())
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    broker.fills(at(1))  # no se llena (vela plana a 100 no baja de 99)
    market = make([flat(0), flat(1), flat(2, 90)], OrderStyle())
    market.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    market.fills(at(1))
    market.submit(verdict(AAPL, Direction.FLAT, 10), at(1))
    (fill,) = market.fills(at(2))
    assert fill.price == 90.0 and market.take_execution_records() == []


def test_disabled_style_changes_nothing() -> None:
    broker = make([flat(0), flat(1)], OrderStyle())
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    (fill,) = broker.fills(at(1))
    assert fill.price == 100.0 and broker.take_execution_records() == []


def test_moc_fills_at_the_close_of_the_next_daily_bar() -> None:
    style = OrderStyle(close=CloseConfig(enabled=True))
    broker = make([flat(0), flat(1), candle(2, 100, 106, 99, 105)], style)
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(1))
    (fill,) = broker.fills(at(2))
    assert fill.price == 105.0
    assert broker.take_execution_records()[0].kind == "moc"


def test_loc_is_cancelled_when_the_close_breaks_the_cap() -> None:
    style = OrderStyle(close=CloseConfig(enabled=True, kind="loc", loc_margin=0.01))
    broker = make([flat(0), flat(1), candle(2, 100, 106, 99, 105)], style)
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(1))
    assert broker.fills(at(2)) == []
    assert broker.take_execution_records()[0].kind == "loc_cancelled"


def test_summary_counts_saving_and_fill_rate() -> None:
    broker = make([flat(0), candle(1, 100, 101, 98, 100)], limit_style())
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    broker.fills(at(1))
    summary = summarize(broker.take_execution_records())
    assert summary["llenadas"] == 1 and summary["ahorro_total"] == pytest.approx(10.0)
    assert summary["tasa_llenado_limitadas"] == 1.0
