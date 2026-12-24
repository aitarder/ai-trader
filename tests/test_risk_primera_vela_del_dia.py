"""Los controles de ``risk/`` con la primera vela del día, cuando la vela anterior es de la víspera (o del viernes).

Hasta el 24-12 el marco se medía con las dos últimas velas: a primera hora parecían velas diarias, se leían tres o
cuatro días y ni la tendencia ni la volatilidad se comprobaban. En la Surface entraban casi todas las operaciones ahí.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from core.bars import usual_spacing
from core.contracts import AssetClass, Bar, Direction, Instrument, RiskDecision
from risk.daily_history import bars_covering, daily_closes
from risk.entry_filters import EntryFilterParams, EntryFilters
from risk.quantity import QuantityRules
from risk.risk_engine import RiskEngine
from risk.vol_target import PortfolioVolTarget, VolTargetParams
from tests.helpers_risk import ZeroCosts, limits, position_of, session_bars, state
from tests.helpers_strategies import FakeReader, make_bars

M15, M30, H1 = timedelta(minutes=15), timedelta(minutes=30), timedelta(hours=1)
FIRST_BARS = [
    pytest.param(M15, datetime(2026, 12, 22, 14, 45, tzinfo=UTC), id="15m-martes"),
    pytest.param(M30, datetime(2026, 12, 22, 15, 0, tzinfo=UTC), id="30m-martes"),
    pytest.param(H1, datetime(2026, 12, 22, 15, 30, tzinfo=UTC), id="1h-martes"),
    pytest.param(M30, datetime(2026, 12, 21, 15, 0, tzinfo=UTC), id="30m-lunes"),
    pytest.param(H1, datetime(2026, 12, 28, 15, 30, tzinfo=UTC), id="1h-lunes-tras-festivo"),
]
UP = [100.0 + i for i in range(60)]
DOWN = [160.0 - i for i in range(60)]


def stock(name: str) -> Instrument:
    return Instrument(name, AssetClass.STOCK)


A, B, C = (stock(n) for n in "ABC")


@pytest.mark.parametrize(("step", "now"), FIRST_BARS)
def test_trend_and_market_filters_also_work_on_the_first_bar_of_the_day(step: timedelta, now: datetime) -> None:
    series = {A: UP, B: UP, C: UP}
    bars = {i: session_bars(i, closes, step, now) for i, closes in series.items()}
    assert bars[A][-1].timestamp == now and bars[A][-1].timestamp - bars[A][-2].timestamp > timedelta(hours=17)
    filters = EntryFilters(FakeReader(bars), list(series), EntryFilterParams(min_breadth_assets=3))
    assert filters.trend(A, now) == 1
    assert filters.breadth(now) == 1.0
    reason = filters.check(state(), A, Direction.SHORT, now)
    assert reason is not None and "contra su tendencia" in reason


@pytest.mark.parametrize(("step", "now"), FIRST_BARS)
def test_portfolio_volatility_is_also_limited_on_the_first_bar_of_the_day(step: timedelta, now: datetime) -> None:
    swing = [100.0 * (1.04 if i % 2 else 1.0) for i in range(40)]  # ±4 % al día: ~60 % anual
    reader = FakeReader({A: session_bars(A, swing, step, now)})
    limit = PortfolioVolTarget(reader, VolTargetParams(target_vol=0.10)).limit(state(), A, 60, 100.0, now)
    assert limit.after is not None and limit.after <= 0.10 + 1e-9
    assert 0 < limit.scale < 0.5


def test_risk_engine_reduces_the_first_entry_of_the_day() -> None:
    now = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    swing = [100.0 * (1.04 if i % 2 else 1.0) for i in range(40)]
    reader = FakeReader({A: session_bars(A, swing, M30, now)})
    engine = RiskEngine(
        limits(),
        ZeroCosts(),
        quantity_rules=QuantityRules(),
        vol_target=PortfolioVolTarget(reader, VolTargetParams(target_vol=0.05)),
    )
    from core.contracts import TradeProposal

    verdict = engine.evaluate(TradeProposal(A, now, Direction.LONG, 0.6, 0.005, 0.03, (), "x"), state(), 100.0, now)
    assert verdict.decision is RiskDecision.REDUCE
    assert any("volatilidad de la cartera" in r for r in verdict.reasons)


def test_open_positions_count_in_the_volatility_on_the_first_bar() -> None:
    """Una posición abierta en un valor de 30 min no contaba nada a primera hora: cabía otra entera encima."""
    now = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    swing = [100.0 * (1.02 if i % 2 else 1.0) for i in range(40)]
    reader = FakeReader({i: session_bars(i, swing, M30, now) for i in (A, B)})
    target = PortfolioVolTarget(reader, VolTargetParams(target_vol=0.10))
    alone = target.limit(state(), A, 20, 100.0, now)
    crowded = target.limit(state(position_of(B, 40)), A, 20, 100.0, now)
    assert crowded.before is not None and crowded.before > 0.10
    assert crowded.scale == 0.0 < alone.scale


@pytest.mark.parametrize(("step", "now"), FIRST_BARS)
def test_usual_spacing_is_the_bar_size_not_the_night(step: timedelta, now: datetime) -> None:
    bars = session_bars(A, UP, step, now)
    assert usual_spacing(bars) == step and usual_spacing(bars[-21:]) == step


def test_usual_spacing_of_daily_bars_and_of_too_few() -> None:
    daily = make_bars(A, UP)
    assert usual_spacing(daily) == timedelta(days=1)
    assert usual_spacing(daily[:1]) == usual_spacing([]) == timedelta(0)


def test_daily_history_covers_the_days_asked_for() -> None:
    now = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)
    reader = FakeReader({A: session_bars(A, UP, M30, now), B: make_bars(B, UP, now - timedelta(days=59))})
    for instrument in (A, B):
        closes = daily_closes(bars_covering(reader, instrument, now, 51))
        assert len(closes) >= 51 and list(closes) == sorted(closes)
        assert list(closes.values())[-51:] == UP[-51:]
    assert bars_covering(reader, C, now, 51) == [] and daily_closes([]) == {}
    only: list[Bar] = session_bars(A, UP[:2], M30, now)
    assert len(daily_closes(bars_covering(FakeReader({A: only}), A, now, 51))) == 2
