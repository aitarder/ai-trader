"""Tests de ``tsmom_v1`` (bloque C9) con velas sintéticas."""

from __future__ import annotations

from datetime import timedelta

import pytest

from core.contracts import Direction, Horizon, LookAheadError
from strategies.params import resolve_params
from strategies.tsmom import TimeSeriesMomentumStrategy
from tests.helpers_strategies import geometric, make_bars, stock

AAA = stock("AAA")


def _run(closes: list[float], **params: float):  # type: ignore[no-untyped-def]
    strat = TimeSeriesMomentumStrategy(params or None)
    bars = make_bars(AAA, closes)
    return strat.on_bars(AAA, bars, bars[-1].available_at)


def test_metadata() -> None:
    s = TimeSeriesMomentumStrategy()
    assert s.strategy_id == "tsmom_v1"
    assert s.metadata.horizon is Horizon.LONG
    assert s.metadata.min_history == 253


def test_uptrend_is_long_full_strength() -> None:
    sig = _run(geometric(100, 0.002, 400))
    assert sig.direction is Direction.LONG
    assert sig.strength == 1.0
    assert sig.confidence == 0.5
    assert sig.horizon is Horizon.LONG


def test_downtrend_is_short() -> None:
    sig = _run(geometric(100, -0.002, 400))
    assert sig.direction is Direction.SHORT
    assert sig.strength == 1.0


def test_mixed_signs_give_partial_strength() -> None:
    closes = geometric(100, 0.002, 330)
    closes += [closes[-1] * (1 - 0.003) ** (i + 1) for i in range(70)]
    sig = _run(closes)
    assert sig.direction is Direction.SHORT  # 1 y 3 meses caen, 12 meses suben: puntuación -1/3
    assert sig.strength == pytest.approx(1 / 3)


def test_not_enough_history_is_flat() -> None:
    sig = _run(geometric(100, 0.002, 200))
    assert sig.direction is Direction.FLAT
    assert sig.strength == 0.0


def test_no_month_end_with_enough_depth_is_flat() -> None:
    # 253 velas justas: el último cierre de mes cae antes de la vela 252, así que aún no hay 12 meses detrás.
    sig = _run(geometric(100, 0.002, 253))
    assert sig.direction is Direction.FLAT
    assert "cierre de mes" in sig.reason


def test_signal_ignores_current_month_moves() -> None:
    """Lo que pasa dentro del mes en curso no cambia dirección ni fuerza (solo cuenta el último cierre de mes)."""
    closes = geometric(100, 0.002, 400)
    bars = make_bars(AAA, closes)
    strat = TimeSeriesMomentumStrategy()
    last_month = (bars[-1].timestamp.year, bars[-1].timestamp.month)
    # primera vela del último mes
    first = next(i for i, b in enumerate(bars) if (b.timestamp.year, b.timestamp.month) == last_month)
    a = strat.on_bars(AAA, bars[: first + 1], bars[first].available_at)
    crashed = list(closes)
    for i in range(first + 1, len(crashed)):
        crashed[i] = closes[first] * 0.9  # caída del 10 % dentro del mes, sin llegar a otro cierre de mes
    bars2 = make_bars(AAA, crashed)
    b = strat.on_bars(AAA, bars2, bars2[-1].available_at)
    assert (a.direction, a.strength) == (b.direction, b.strength) == (Direction.LONG, 1.0)


def test_high_recent_volatility_lowers_confidence() -> None:
    closes = geometric(100, 0.002, 380)
    for i in range(20):
        closes.append(closes[-1] * (1.08 if i % 2 else 1 / 1.08))
    sig = _run(closes)
    assert sig.direction is Direction.LONG
    assert sig.confidence == 0.25


def test_future_bar_raises_lookahead() -> None:
    bars = make_bars(AAA, geometric(100, 0.002, 400))
    with pytest.raises(LookAheadError):
        TimeSeriesMomentumStrategy().on_bars(AAA, bars, bars[-1].available_at - timedelta(days=1))


def test_params_validation() -> None:
    assert resolve_params("tsmom_v1", None)["lookback_long"] == 252
    with pytest.raises(ValueError):
        TimeSeriesMomentumStrategy({"lookback_short": 100})
    with pytest.raises(ValueError):
        TimeSeriesMomentumStrategy({"vol_short": 300})
    with pytest.raises(ValueError):
        TimeSeriesMomentumStrategy({"vol_ratio": 0})
    with pytest.raises(ValueError):
        TimeSeriesMomentumStrategy({"typo": 1})
