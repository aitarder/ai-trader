"""Tests de los controles antes de cada entrada (#49): tendencia del activo y del mercado y tope por sentido."""

from __future__ import annotations

from datetime import timedelta

import pytest

from core.contracts import AssetClass, Bar, Direction, Instrument, LookAheadError, RiskDecision
from risk.entry_filters import EntryFilterParams, EntryFilters, load_entry_filter_params
from risk.quantity import QuantityRules
from risk.risk_engine import RiskEngine
from tests.helpers_risk import NOW, ZeroCosts, limits, position_of, proposal, state
from tests.helpers_strategies import FakeReader, make_bars

PARAMS = EntryFilterParams(sma_days=20, min_days=10, breadth_block=0.6, min_breadth_assets=3, max_same_direction=2)
UP = [100.0 + i for i in range(30)]
DOWN = [130.0 - i for i in range(30)]


def stock(name: str) -> Instrument:
    return Instrument(name, AssetClass.STOCK)


A, B, C, D, E = (stock(n) for n in "ABCDE")


def reader(series: dict[Instrument, list[float]]) -> FakeReader:
    return FakeReader({i: make_bars(i, c, NOW - timedelta(days=len(c) - 1, hours=1)) for i, c in series.items()})


def filters(series: dict[Instrument, list[float]], params: EntryFilterParams = PARAMS) -> EntryFilters:
    return EntryFilters(reader(series), list(series), params)


def test_example_config_loads_and_bad_values_fail() -> None:
    p = load_entry_filter_params()
    assert p.enabled and p.sma_days == 50 and p.max_same_direction == 5
    assert EntryFilterParams.from_dict(None).enabled is False
    with pytest.raises(ValueError):
        EntryFilterParams.from_dict({"sma_days": 10, "min_days": 20})
    with pytest.raises(ValueError):
        EntryFilterParams.from_dict({"breadth_block": 0.4})
    with pytest.raises(ValueError):
        EntryFilterParams.from_dict({"max_same_direction": True})


def test_short_against_the_asset_trend_is_blocked() -> None:
    f = filters({A: UP, B: DOWN, C: DOWN, D: DOWN})  # mercado a la baja: solo cuenta la tendencia de A
    reason = f.check(state(), A, Direction.SHORT, NOW)
    assert reason is not None and "contra su tendencia" in reason
    assert f.check(state(), B, Direction.SHORT, NOW) is None


def test_long_against_the_asset_trend_is_blocked() -> None:
    f = filters({A: DOWN, B: UP, C: UP, D: UP})
    assert f.check(state(), A, Direction.LONG, NOW) is not None
    assert f.check(state(), B, Direction.LONG, NOW) is None


def test_rising_market_blocks_shorts_even_on_a_falling_asset() -> None:
    f = filters({A: DOWN, B: UP, C: UP, D: UP, E: UP})  # 80 % al alza
    reason = f.check(state(), A, Direction.SHORT, NOW)
    assert reason is not None and "el mercado sube" in reason


def test_falling_market_blocks_longs_even_on_a_rising_asset() -> None:
    f = filters({A: UP, B: DOWN, C: DOWN, D: DOWN, E: DOWN})  # 20 % al alza
    reason = f.check(state(), A, Direction.LONG, NOW)
    assert reason is not None and "el mercado baja" in reason


def test_cap_per_direction_counts_other_assets_only() -> None:
    f = filters({A: DOWN, B: DOWN, C: DOWN, D: DOWN})
    two_shorts = state(position_of(B, -5), position_of(C, -5))
    reason = f.check(two_shorts, A, Direction.SHORT, NOW)
    assert reason is not None and "tope 2" in reason
    assert f.check(two_shorts, B, Direction.SHORT, NOW) is None  # ampliar una que ya existe no es una nueva
    assert f.check(state(position_of(B, -5), position_of(C, 5)), A, Direction.SHORT, NOW) is None


def test_without_history_the_trend_checks_do_not_apply() -> None:
    f = filters({A: UP[:5], B: UP[:5], C: UP[:5]})
    assert f.trend(A, NOW) is None and f.breadth(NOW) is None
    assert f.check(state(), A, Direction.SHORT, NOW) is None


def test_intraday_bars_use_the_last_bar_of_each_day() -> None:
    bars: list[Bar] = []
    start = NOW - timedelta(days=29, hours=1)
    for day, close in enumerate(DOWN):
        for hour in range(7):  # el cierre del día baja; dentro del día sube
            ts = start + timedelta(days=day, hours=hour - 6)
            bars.append(make_bars(A, [close - 6 + hour], ts)[0])
    f = EntryFilters(FakeReader({A: bars}), [A], PARAMS)
    assert f.trend(A, NOW) == -1


def test_disabled_or_flat_never_blocks() -> None:
    f = filters({A: UP, B: UP, C: UP}, EntryFilterParams(enabled=False))
    assert f.check(state(), A, Direction.SHORT, NOW) is None
    assert filters({A: UP, B: UP, C: UP}).check(state(), A, Direction.FLAT, NOW) is None


class LeakyReader:
    """Lector roto que devuelve velas del futuro."""

    def __init__(self, bars: list[Bar]) -> None:
        self.bars = bars

    def latest(self, instrument: Instrument, *, as_of: object, count: int) -> list[Bar]:
        return self.bars[-count:]


def test_future_bars_raise() -> None:
    future = make_bars(A, UP, NOW - timedelta(days=28))  # las últimas velas llegan después de NOW
    with pytest.raises(LookAheadError):
        EntryFilters(LeakyReader(future), [A], PARAMS).trend(A, NOW)


def test_risk_engine_blocks_with_the_filter_reason_and_still_allows_closes() -> None:
    f = filters({A: UP, B: UP, C: UP, D: UP})
    engine = RiskEngine(limits(allow_short=True), ZeroCosts(), quantity_rules=QuantityRules(), entry_filters=f)
    blocked = engine.evaluate(proposal(A, Direction.SHORT), state(), 100.0, NOW)
    assert blocked.decision is RiskDecision.BLOCK
    assert any("el mercado sube" in r or "contra su tendencia" in r for r in blocked.reasons)
    assert engine.evaluate(proposal(A, Direction.LONG), state(), 100.0, NOW).decision is not RiskDecision.BLOCK
    close = engine.evaluate(proposal(A, Direction.FLAT), state(position_of(A, -5)), 100.0, NOW)
    assert close.decision is RiskDecision.APPROVE
