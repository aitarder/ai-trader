"""Tests de los contratos comunes y de la plantilla de estrategias."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest

from core.contracts import (
    AssetClass,
    Bar,
    Direction,
    Horizon,
    Instrument,
    LookAheadError,
    RiskDecision,
    RiskVerdict,
    Signal,
    TradeProposal,
)
from strategies.base_strategy import BaseStrategy, StrategyMetadata

SPY = Instrument("SPY", AssetClass.ETF, exchange="ARCA")
T0 = datetime(2026, 1, 5, 21, 0, tzinfo=UTC)


def make_bar(i: int, close: float = 100.0, delay: timedelta = timedelta(0)) -> Bar:
    ts = T0 + timedelta(days=i)
    return Bar(SPY, ts, ts + delay, close, close + 1, close - 1, close, 1_000)


class AlwaysLong(BaseStrategy):
    """Estrategia de juguete para probar la plantilla."""

    def __init__(self) -> None:
        super().__init__(StrategyMetadata("toy_long", "test", Horizon.SHORT, "siempre larga", min_history=3))

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        return Signal(self.strategy_id, instrument, now, Direction.LONG, 0.5, 0.5, Horizon.SHORT, "test")


def test_bar_rejects_naive_datetime() -> None:
    with pytest.raises(ValueError):
        Bar(SPY, datetime(2026, 1, 1), datetime(2026, 1, 1), 1, 1, 1, 1, 0)


def test_bar_rejects_incoherent_ohlc() -> None:
    with pytest.raises(ValueError):
        Bar(SPY, T0, T0, 100, 99, 98, 100, 0)


def test_bar_available_before_close_is_invalid() -> None:
    with pytest.raises(ValueError):
        Bar(SPY, T0, T0 - timedelta(minutes=1), 100, 101, 99, 100, 0)


def test_signal_requires_reason_and_unit_ranges() -> None:
    with pytest.raises(ValueError):
        Signal("s", SPY, T0, Direction.LONG, 0.5, 0.5, Horizon.SHORT, "  ")
    with pytest.raises(ValueError):
        Signal("s", SPY, T0, Direction.LONG, 1.5, 0.5, Horizon.SHORT, "x")


def test_blocked_verdict_cannot_have_quantity() -> None:
    proposal = TradeProposal(SPY, T0, Direction.LONG, 0.6, 0.01, 0.05, (), "test")
    with pytest.raises(ValueError):
        RiskVerdict(proposal, RiskDecision.BLOCK, 10, ("drawdown",), 0.0)


def test_strategy_votes_with_enough_history() -> None:
    bars = [make_bar(i) for i in range(5)]
    signal = AlwaysLong().on_bars(SPY, bars, now=bars[-1].available_at)
    assert signal.direction is Direction.LONG


def test_strategy_is_flat_without_enough_history() -> None:
    bars = [make_bar(0)]
    signal = AlwaysLong().on_bars(SPY, bars, now=bars[-1].available_at)
    assert signal.direction is Direction.FLAT


def test_strategy_rejects_future_data() -> None:
    bars = [make_bar(i) for i in range(5)]
    with pytest.raises(LookAheadError):
        AlwaysLong().on_bars(SPY, bars, now=bars[2].available_at)


def test_delayed_data_counts_as_future() -> None:
    """Una vela cerrada pero aún no publicada por el proveedor tampoco se puede usar."""
    bars = [make_bar(i) for i in range(3)] + [make_bar(3, delay=timedelta(hours=2))]
    with pytest.raises(LookAheadError):
        AlwaysLong().on_bars(SPY, bars, now=bars[-1].timestamp)


def test_portfolio_state_drawdown_and_daily_loss() -> None:
    from core.contracts import PortfolioState

    s = PortfolioState(T0, 10_000, 9_000, 9_000, peak_equity=10_000, day_start_equity=9_500)
    assert abs(s.drawdown - 0.10) < 1e-9
    assert abs(s.daily_loss - 0.05) < 1e-9


def test_open_proposal_requires_stop_distance() -> None:
    with pytest.raises(ValueError):
        TradeProposal(SPY, T0, Direction.LONG, 0.6, 0.01, 0.0, (), "sin stop")
    TradeProposal(SPY, T0, Direction.FLAT, 0.6, 0.0, 0.0, (), "cerrar no necesita stop")
