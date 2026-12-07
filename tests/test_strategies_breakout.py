"""Tests de ``breakout_v1`` (bloque C20) con velas sintéticas."""

from __future__ import annotations

from dataclasses import replace

import pytest

from core.contracts import AssetClass, Direction, Horizon, Instrument, LookAheadError
from strategies.breakout import BreakoutStrategy
from tests.helpers_strategies import linear, make_bars, stock

AAA = stock("AAA")


def _vote(closes: list[float], volumes: list[float] | None = None, instrument: Instrument = AAA, **params: float):  # type: ignore[no-untyped-def]
    bars = make_bars(instrument, closes)
    if volumes is not None:
        bars = [replace(b, volume=v) for b, v in zip(bars, volumes, strict=True)]
    strat = BreakoutStrategy(params or None)
    return strat.on_bars(instrument, bars, bars[-1].available_at)


def _range(n: int = 40) -> list[float]:
    return [100.0 if i % 2 == 0 else 100.3 for i in range(n)]


def _volumes(closes: list[float], last: float) -> list[float]:
    return [1000.0] * (len(closes) - 1) + [last]


def test_metadata() -> None:
    s = BreakoutStrategy()
    assert s.strategy_id == "breakout_v1"
    assert s.metadata.horizon is Horizon.SHORT
    assert s.metadata.min_history == 35


def test_breakout_up_with_volume_is_long() -> None:
    closes = [*_range(), 103.0]
    sig = _vote(closes, _volumes(closes, 3000.0))
    assert sig.direction is Direction.LONG
    assert sig.strength == pytest.approx(1.0)
    assert sig.confidence == 0.5


def test_breakout_down_is_short_and_strength_scales_with_volume() -> None:
    closes = [*_range(), 97.0]
    sig = _vote(closes, _volumes(closes, 2250.0))  # volumen relativo 2,25 → 0,5 + 0,5 x 0,5
    assert sig.direction is Direction.SHORT
    assert sig.strength == pytest.approx(0.75)


def test_low_volume_breakout_is_flat() -> None:
    closes = [*_range(), 103.0]
    assert _vote(closes, _volumes(closes, 1200.0)).direction is Direction.FLAT


def test_no_consolidation_is_flat() -> None:
    closes = [*linear(100, 1.0, 40), 141.0]  # tendencia: el rango es muy ancho frente al ATR
    assert _vote(closes, _volumes(closes, 3000.0)).direction is Direction.FLAT


def test_holds_then_expires_after_hold_bars() -> None:
    base = [*_range(), 103.0]
    closes = base + [104.0] * 3
    vols = [1000.0] * len(_range()) + [3000.0] + [1000.0] * 3
    assert _vote(closes, vols).direction is Direction.LONG
    closes = base + [104.0] * 11
    vols = [1000.0] * len(_range()) + [3000.0] + [1000.0] * 11
    assert _vote(closes, vols).direction is Direction.FLAT


def test_failed_breakout_votes_opposite_and_between_is_flat() -> None:
    vols = [1000.0] * len(_range()) + [3000.0, 1000.0]
    failed = _vote([*_range(), 103.0, 99.8], vols)  # bajo la mitad del rango
    assert failed.direction is Direction.SHORT
    assert failed.strength == 0.5
    between = _vote([*_range(), 103.0, 100.5], vols)  # bajo el nivel roto pero sobre la mitad
    assert between.direction is Direction.FLAT


def test_range_excludes_current_bar() -> None:
    # Si el rango incluyera la vela actual, su propio máximo impediría romperlo: aquí debe romperse.
    closes = [*_range(), 100.9]
    sig = _vote(closes, _volumes(closes, 3000.0))
    assert sig.direction is Direction.LONG


def test_forex_abstains() -> None:
    fx = Instrument("EURUSD", AssetClass.FOREX)
    closes = [*_range(), 103.0]
    sig = _vote(closes, _volumes(closes, 3000.0), instrument=fx)
    assert sig.direction is Direction.FLAT
    assert "forex" in sig.reason


def test_not_enough_history_is_flat() -> None:
    assert _vote(_range(20)).direction is Direction.FLAT


def test_squeeze_mode_is_optional_second_trigger() -> None:
    closes = [100 * (1.02 if i % 2 else 0.98) for i in range(270)]
    closes += [100.05 if i % 2 else 99.95 for i in range(25)] + [101.0]
    assert _vote(closes).direction is Direction.FLAT  # volumen normal: el modo base no dispara
    sig = _vote(closes, squeeze_mode=1)
    assert sig.direction is Direction.LONG
    assert "compresión" in sig.reason
    assert 0 < sig.strength <= 1


def test_future_bar_raises_lookahead() -> None:
    bars = make_bars(AAA, _range())
    with pytest.raises(LookAheadError):
        BreakoutStrategy().on_bars(AAA, bars, bars[0].available_at)


def test_params_validation() -> None:
    with pytest.raises(ValueError):
        BreakoutStrategy({"full_rel_volume": 1.0})
    with pytest.raises(ValueError):
        BreakoutStrategy({"squeeze_mode": 2})
    with pytest.raises(ValueError):
        BreakoutStrategy({"range_window": 0})
    with pytest.raises(ValueError):
        BreakoutStrategy({"typo": 1})
