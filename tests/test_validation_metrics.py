"""Tests de ``validation/metrics.py`` con series de resultado conocido (calculado a mano o con ``statistics``)."""

from __future__ import annotations

import math
import statistics
from datetime import UTC, datetime, timedelta

import pytest

from core.contracts import Direction
from tests.helpers_validation import (
    AAPL,
    BTC,
    DAY,
    SPY,
    T0,
    curve,
    curve_from_returns,
    fill,
    gauss_returns,
    round_trip,
)
from validation.metrics import (
    PerformanceMetrics,
    annualized_volatility,
    build_trade_book,
    cagr,
    compute_metrics,
    expectancy,
    exposure,
    max_drawdown,
    observed_periods_per_year,
    profit_factor,
    sharpe_ratio,
    simple_returns,
    sortino_ratio,
    trades_from_fills,
    win_rate,
)

# ---------------------------------------------------------------------------------------------- retornos


def test_simple_returns_known_values() -> None:
    assert simple_returns(curve([100, 110, 99, 99])) == pytest.approx([0.10, -0.10, 0.0])


def test_simple_returns_reproduce_returns() -> None:
    rets = gauss_returns(50, 0.001, 0.01)
    assert simple_returns(curve_from_returns(rets)) == pytest.approx(rets, rel=1e-9, abs=1e-12)


def test_simple_returns_stop_at_ruin() -> None:
    assert simple_returns(curve([100, 50, 0, 10, 20])) == pytest.approx([-0.5, -1.0])
    assert simple_returns(curve([100, -5, 10])) == pytest.approx([-1.0])  # nunca peor que -100 %


def test_total_return_and_cagr_stay_at_ruin_even_if_equity_comes_back() -> None:
    m = compute_metrics(curve([100, 50, -10, 5]), [], 252)
    assert m.total_return == -1.0
    assert m.cagr == -1.0


@pytest.mark.parametrize("points", [[(T0, 1.0), (T0, 2.0)], [(T0 + DAY, 1.0), (T0, 2.0)]])
def test_curve_must_be_strictly_increasing(points: list[tuple[datetime, float]]) -> None:
    with pytest.raises(ValueError, match="creciente"):
        simple_returns(points)


def test_curve_needs_timezone_and_finite_values() -> None:
    with pytest.raises(ValueError, match="zona horaria"):
        simple_returns([(datetime(2024, 1, 1), 1.0), (datetime(2024, 1, 2), 1.0)])
    with pytest.raises(ValueError, match="finito"):
        simple_returns(curve([1.0, math.nan]))


# ---------------------------------------------------------------------------------------------- Sharpe / Sortino


def test_sharpe_matches_reference_formula() -> None:
    rets = [0.01, -0.005, 0.02, 0.0]
    expected = statistics.mean(rets) / statistics.stdev(rets)  # stdev = muestral (ddof=1)
    assert sharpe_ratio(rets) == pytest.approx(expected)
    assert sharpe_ratio(rets) == pytest.approx(0.563735, abs=1e-6)  # a mano: 0.00625 / 0.01108678


def test_sharpe_annualization_stocks_vs_crypto() -> None:
    rets = gauss_returns(500, 0.0005, 0.01)
    per_period = sharpe_ratio(rets)
    assert sharpe_ratio(rets, 252) == pytest.approx(per_period * math.sqrt(252))
    assert sharpe_ratio(rets, 365) == pytest.approx(per_period * math.sqrt(365))
    assert sharpe_ratio(rets, 365) / sharpe_ratio(rets, 252) == pytest.approx(math.sqrt(365 / 252))


def test_sharpe_is_scale_invariant_and_sign_aware() -> None:
    rets = gauss_returns(100, 0.001, 0.02)
    assert sharpe_ratio([3 * r for r in rets]) == pytest.approx(sharpe_ratio(rets))
    assert sharpe_ratio([-r for r in rets]) == pytest.approx(-sharpe_ratio(rets))


@pytest.mark.parametrize("rets", [[], [0.01], [0.01] * 30, [0.0] * 30, [0.001 / 3] * 1000])
def test_sharpe_undefined_is_nan(rets: list[float]) -> None:
    assert math.isnan(sharpe_ratio(rets, 252))


def test_sharpe_rejects_bad_periods_per_year() -> None:
    with pytest.raises(ValueError):
        sharpe_ratio([0.01, 0.02], 0)
    with pytest.raises(ValueError):
        sharpe_ratio([0.01, 0.02], math.nan)


def test_sortino_known_value() -> None:
    rets = [0.02, -0.01, 0.03, -0.02]
    downside = math.sqrt((0.01**2 + 0.02**2) / 4)  # divide entre TODAS las observaciones
    assert sortino_ratio(rets) == pytest.approx(0.005 / downside)
    assert sortino_ratio(rets, 252) == pytest.approx(0.005 / downside * math.sqrt(252))


def test_sortino_edge_cases() -> None:
    assert sortino_ratio([0.01, 0.02]) == math.inf  # sin pérdidas y media positiva
    assert math.isnan(sortino_ratio([0.0, 0.0, 0.0]))
    assert math.isnan(sortino_ratio([0.01]))
    assert sortino_ratio([-0.01, -0.02]) < 0


def test_sortino_ge_sharpe_for_symmetric_returns() -> None:
    rets = gauss_returns(2000, 0.0005, 0.01)
    assert sortino_ratio(rets) > sharpe_ratio(rets)


# ---------------------------------------------------------------------------------------------- drawdown, CAGR


def test_max_drawdown_known_values() -> None:
    assert max_drawdown(curve([100, 120, 90, 130, 65, 140])) == pytest.approx(0.5)
    assert max_drawdown(curve([100, 101, 102])) == 0.0
    assert max_drawdown(curve([100, 80])) == pytest.approx(0.2)
    assert max_drawdown([]) == 0.0


def test_max_drawdown_ruin_is_total() -> None:
    assert max_drawdown(curve([100, 50, 0])) == 1.0
    assert max_drawdown(curve([100, -10])) == 1.0
    assert max_drawdown(curve([0, 10])) == 1.0


def test_cagr_known_value() -> None:
    start = datetime(2020, 1, 1, tzinfo=UTC)
    two_years = [(start, 100.0), (start + timedelta(days=2 * 365.25), 121.0)]
    assert cagr(two_years) == pytest.approx(0.10)
    assert math.isnan(cagr(two_years[:1]))
    assert cagr([(start, 100.0), (start + DAY, 0.0)]) == -1.0


def test_volatility_and_observed_frequency() -> None:
    rets = gauss_returns(400, 0.0, 0.01)
    assert annualized_volatility(rets, 252) == pytest.approx(statistics.stdev(rets) * math.sqrt(252))
    assert observed_periods_per_year(curve([1.0] * 366)) == pytest.approx(365.25)


# ---------------------------------------------------------------------------------------------- operaciones


def test_long_round_trip_net_of_costs() -> None:
    (trade,) = trades_from_fills([fill(10, 100.0, 0, 1.0), fill(-10, 110.0, 5, 1.5)])
    assert trade.direction is Direction.LONG
    assert trade.gross_pnl == pytest.approx(100.0)
    assert trade.costs == pytest.approx(2.5)
    assert trade.net_pnl == pytest.approx(97.5)
    assert trade.entry_notional == pytest.approx(1000.0)
    assert trade.return_on_notional == pytest.approx(0.0975)
    assert (trade.opened_at, trade.closed_at) == (T0, T0 + 5 * DAY)


def test_short_round_trip() -> None:
    (trade,) = trades_from_fills([fill(-4, 50.0, 0, 0.5), fill(4, 45.0, 2, 0.5)])
    assert trade.direction is Direction.SHORT
    assert trade.gross_pnl == pytest.approx(20.0)
    assert trade.net_pnl == pytest.approx(19.0)


def test_scaling_in_and_partial_exits_are_one_trade() -> None:
    fills = [fill(10, 100.0, 0), fill(10, 110.0, 1), fill(-5, 120.0, 2), fill(-15, 90.0, 3)]
    (trade,) = trades_from_fills(fills)
    # coste medio 105 × 20; ventas 5×120 + 15×90 = 1950; compras 2100 → -150
    assert trade.gross_pnl == pytest.approx(-150.0)
    assert trade.entry_notional == pytest.approx(2100.0)
    assert trade.n_fills == 4


def test_flip_splits_trade_and_costs_proportionally() -> None:
    fills = [fill(10, 100.0, 0, 1.0), fill(-15, 110.0, 1, 3.0), fill(5, 100.0, 2, 1.0)]
    first, second = trades_from_fills(fills)
    assert first.direction is Direction.LONG and second.direction is Direction.SHORT
    assert first.gross_pnl == pytest.approx(100.0)
    assert first.costs == pytest.approx(1.0 + 2.0)  # 10/15 de los 3 de la ejecución que da la vuelta
    assert second.gross_pnl == pytest.approx(50.0)  # corto 5 a 110, cubre a 100
    assert second.costs == pytest.approx(1.0 + 1.0)
    assert second.opened_at == T0 + DAY
    assert first.net_pnl + second.net_pnl == pytest.approx(150.0 - 5.0)  # nada se pierde al partir


def test_open_position_is_not_a_closed_trade() -> None:
    book = build_trade_book([*round_trip(0, 1, 10.0), fill(3, 100.0, 2, instrument=AAPL)])
    assert len(book.closed) == 1
    assert book.open_instruments == (AAPL,)


def test_instruments_are_tracked_separately_and_fills_sorted() -> None:
    fills = [
        fill(-1, 110.0, 4, instrument=BTC),
        fill(10, 100.0, 0),
        fill(1, 100.0, 1, instrument=BTC),
        fill(-10, 90.0, 3),
    ]
    trades = trades_from_fills(fills)
    assert [(t.instrument, round(t.gross_pnl, 9)) for t in trades] == [(SPY, -100.0), (BTC, 10.0)]


def test_float_residual_closes_trade() -> None:
    fills = [fill(0.1, 100.0, 0, instrument=BTC), fill(0.2, 100.0, 1, instrument=BTC)]
    fills.append(fill(-0.3, 101.0, 2, instrument=BTC))  # 0.1 + 0.2 - 0.3 = 5.5e-17, no 0, en coma flotante
    assert 0.1 + 0.2 - 0.3 != 0
    book = build_trade_book(fills)
    assert len(book.closed) == 1 and not book.open_instruments


def test_zero_quantity_fill_is_rejected() -> None:
    with pytest.raises(ValueError, match="cantidad"):
        trades_from_fills([fill(0, 100.0)])


def test_trade_statistics_known_values() -> None:
    fills = [*round_trip(0, 1, 30.0), *round_trip(2, 3, -10.0), *round_trip(4, 5, 20.0), *round_trip(6, 7, -20.0)]
    trades = trades_from_fills(fills)
    assert profit_factor(trades) == pytest.approx(50 / 30)
    assert expectancy(trades) == pytest.approx(5.0)
    assert win_rate(trades) == pytest.approx(0.5)


def test_costs_turn_a_gross_winner_into_a_net_loser() -> None:
    trades = trades_from_fills(round_trip(0, 1, 5.0, costs=8.0))
    assert trades[0].net_pnl == pytest.approx(-3.0)
    assert win_rate(trades) == 0.0
    assert math.isnan(profit_factor(trades)) is False and profit_factor(trades) == 0.0


def test_trade_statistics_edge_cases() -> None:
    assert math.isnan(profit_factor([])) and math.isnan(expectancy([])) and math.isnan(win_rate([]))
    assert profit_factor(trades_from_fills(round_trip(0, 1, 10.0))) == math.inf


def test_exposure_time_weighted() -> None:
    fills = [*round_trip(1, 3, 10.0), fill(1, 100.0, 6, instrument=BTC)]  # 2 días + 4 abiertos al final (6→10)
    assert exposure(fills, T0, T0 + 10 * DAY) == pytest.approx(0.6)
    assert exposure([], T0, T0 + DAY) == 0.0
    assert math.isnan(exposure([], T0, T0))


def test_exposure_overlapping_positions_count_once() -> None:
    fills = [*round_trip(0, 4, 1.0), *round_trip(2, 6, 1.0, instrument=AAPL)]
    assert exposure(fills, T0, T0 + 10 * DAY) == pytest.approx(0.6)


# ---------------------------------------------------------------------------------------------- resumen


def test_compute_metrics_end_to_end() -> None:
    equity = curve([10_000, 10_100, 10_050, 10_200, 10_150, 10_300])
    fills = [*round_trip(0, 2, 60.0, costs=10.0), *round_trip(3, 5, 160.0, costs=10.0)]
    m = compute_metrics(equity, fills, 252)
    rets = simple_returns(equity)
    assert isinstance(m, PerformanceMetrics)
    assert m.n_periods == 5
    assert m.total_return == pytest.approx(0.03)
    assert m.sharpe == pytest.approx(statistics.mean(rets) / statistics.stdev(rets) * math.sqrt(252))
    assert m.max_drawdown == pytest.approx(50 / 10_100)
    assert m.n_trades == 2 and m.open_trades == 0
    assert m.total_costs == pytest.approx(20.0)
    assert m.expectancy == pytest.approx(100.0)
    assert m.profit_factor == math.inf
    assert m.exposure == pytest.approx(0.8)
    assert set(m.as_dict()) >= {"sharpe", "sortino", "max_drawdown", "profit_factor", "expectancy", "n_trades"}
    assert "start" not in m.as_dict()


def test_compute_metrics_needs_two_points() -> None:
    with pytest.raises(ValueError, match="2 puntos"):
        compute_metrics(curve([100.0]), [], 252)


def test_compute_metrics_flat_curve_without_trades_is_undefined() -> None:
    m = compute_metrics(curve([100.0] * 10), [], 365)
    assert math.isnan(m.sharpe) and math.isnan(m.sortino) and math.isnan(m.profit_factor)
    assert m.n_trades == 0 and m.max_drawdown == 0.0 and m.total_return == 0.0


def test_cagr_of_short_curve_does_not_overflow() -> None:
    hourly = curve([100, 110], step=timedelta(hours=1))  # +10 % en 1 hora → (1,1)^8766 no cabe en un float
    assert cagr(hourly) == math.inf
    assert compute_metrics(hourly, [], 252 * 7).cagr == math.inf
    assert cagr(curve([100, 99], step=timedelta(hours=1))) == pytest.approx(0.99 ** (365.25 * 24) - 1)


@pytest.mark.parametrize(("price", "costs"), [(math.nan, 0.0), (100.0, math.nan), (math.inf, 0.0)])
def test_fill_with_non_finite_price_or_costs_is_rejected(price: float, costs: float) -> None:
    """Revisión: ``Fill`` acepta NaN (``nan <= 0`` es falso); sin esta defensa la operación salía con P&L NaN."""
    fills = [fill(10, 100.0), fill(-10, price, day=1, costs=costs)]
    with pytest.raises(ValueError, match="no finitos"):
        compute_metrics(curve([100, 101]), fills, 252)
