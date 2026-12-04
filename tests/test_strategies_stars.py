"""Tests de las 3 estrategias ★ (bloque C2) con velas sintéticas."""

from __future__ import annotations

from datetime import timedelta

import pytest

from core.contracts import Direction, Horizon, LookAheadError
from strategies.indicators import bollinger_z, efficiency_ratio, rsi, sma
from strategies.mean_reversion import MeanReversionStrategy
from strategies.momentum import MomentumStrategy
from strategies.params import resolve_params
from strategies.trend import TrendStrategy
from tests.helpers_strategies import FakeReader, geometric, linear, make_bars, sideways, stock

AAA = stock("AAA")


# --- indicadores ---------------------------------------------------------------------------------------------


def test_indicators_on_known_series() -> None:
    assert sma([1, 2, 3, 4], 2) == 3.5
    assert rsi(linear(1, 1, 20), 14) == 100.0
    assert rsi(linear(50, -1, 20), 14) == 0.0
    assert rsi([5.0] * 20, 14) == 50.0
    assert efficiency_ratio(linear(1, 1, 11), 10) == pytest.approx(1.0)
    assert efficiency_ratio(sideways(11), 10) == 0.0
    assert efficiency_ratio([1, 2, 1, 2, 3], 4) == pytest.approx(0.5)
    assert bollinger_z([5.0] * 20, 20) == 0.0
    with pytest.raises(ValueError):
        sma([1.0], 2)


# --- parámetros ----------------------------------------------------------------------------------------------


def test_params_come_from_config_and_can_be_overridden() -> None:
    assert TrendStrategy().metadata.params["slow_ma"] == 50
    assert resolve_params("trend_v1", {"fast_ma": 10})["fast_ma"] == 10
    with pytest.raises(ValueError, match="desconocidos"):
        TrendStrategy({"fats_ma": 10})
    with pytest.raises(ValueError):
        TrendStrategy({"fast_ma": 60})  # rápida >= lenta


def test_ids_and_horizons() -> None:
    reader = FakeReader({})
    assert (TrendStrategy().strategy_id, TrendStrategy().metadata.horizon) == ("trend_v1", Horizon.MEDIUM)
    mr = MeanReversionStrategy()
    assert (mr.strategy_id, mr.metadata.horizon) == ("mean_reversion_v1", Horizon.SHORT)
    mo = MomentumStrategy(reader, [AAA])
    assert (mo.strategy_id, mo.metadata.horizon) == ("momentum_v1", Horizon.MEDIUM)


# --- tendencia -----------------------------------------------------------------------------------------------


def test_trend_uptrend_breakout_is_long_with_high_confidence() -> None:
    bars = make_bars(AAA, linear(100, 1, 80))
    signal = TrendStrategy().on_bars(AAA, bars, bars[-1].available_at)
    assert signal.direction is Direction.LONG
    assert signal.confidence == 0.75
    assert 0 < signal.strength <= 1
    assert "alcista" in signal.reason


def test_trend_downtrend_is_short() -> None:
    bars = make_bars(AAA, linear(200, -1, 80))
    signal = TrendStrategy().on_bars(AAA, bars, bars[-1].available_at)
    assert signal.direction is Direction.SHORT
    assert signal.confidence == 0.75


def test_trend_flat_market_votes_flat() -> None:
    bars = make_bars(AAA, sideways(80))
    signal = TrendStrategy().on_bars(AAA, bars, bars[-1].available_at)
    assert signal.direction is Direction.FLAT
    assert signal.strength == 0


def test_trend_pullback_lowers_confidence() -> None:
    closes = linear(100, 1, 70) + linear(168, -3, 8)  # subida larga y retroceso fuerte
    bars = make_bars(AAA, closes)
    signal = TrendStrategy().on_bars(AAA, bars, bars[-1].available_at)
    assert signal.direction is Direction.LONG
    assert signal.confidence == 0.25


def test_trend_needs_history() -> None:
    bars = make_bars(AAA, linear(100, 1, 30))
    assert TrendStrategy().on_bars(AAA, bars, bars[-1].available_at).direction is Direction.FLAT


# --- reversión a la media ------------------------------------------------------------------------------------


def test_mean_reversion_extreme_drop_is_long() -> None:
    bars = make_bars(AAA, sideways(60) + [95, 90, 85])
    signal = MeanReversionStrategy().on_bars(AAA, bars, bars[-1].available_at)
    assert signal.direction is Direction.LONG
    assert signal.strength > 0
    assert "caída extrema" in signal.reason


def test_mean_reversion_extreme_rise_is_short() -> None:
    bars = make_bars(AAA, sideways(60) + [106, 111, 116])
    signal = MeanReversionStrategy().on_bars(AAA, bars, bars[-1].available_at)
    assert signal.direction is Direction.SHORT
    assert "subida extrema" in signal.reason


def test_mean_reversion_strong_trend_is_flat() -> None:
    bars = make_bars(AAA, linear(200, -2, 63))  # caída continua: RSI bajo, pero es tendencia
    signal = MeanReversionStrategy().on_bars(AAA, bars, bars[-1].available_at)
    assert signal.direction is Direction.FLAT
    assert "tendencia fuerte" in signal.reason


def test_mean_reversion_normal_market_is_flat() -> None:
    bars = make_bars(AAA, sideways(63))
    signal = MeanReversionStrategy().on_bars(AAA, bars, bars[-1].available_at)
    assert signal.direction is Direction.FLAT
    assert "sin extremo" in signal.reason


# --- momentum relativo ---------------------------------------------------------------------------------------

SMALL = {"lookback": 10, "skip": 2}
RATES = {"AAA": 0.02, "BBB": 0.01, "CCC": 0.0, "DDD": -0.01, "EEE": -0.02}
UNIVERSE = {sym: stock(sym) for sym in RATES}
ALL_BARS = {UNIVERSE[s]: make_bars(UNIVERSE[s], geometric(100, r, 30)) for s, r in RATES.items()}


def _vote(symbol: str, reader: FakeReader | None = None) -> tuple[Direction, float, str]:
    strat = MomentumStrategy(reader or FakeReader(ALL_BARS), list(UNIVERSE.values()), SMALL)
    inst = UNIVERSE[symbol]
    bars = ALL_BARS[inst]
    s = strat.on_bars(inst, bars, bars[-1].available_at)
    return s.direction, s.strength, s.reason


def test_momentum_best_is_long_worst_is_short_middle_is_flat() -> None:
    assert _vote("AAA")[:2] == (Direction.LONG, 1.0)
    assert _vote("EEE")[:2] == (Direction.SHORT, 1.0)
    assert _vote("CCC")[0] is Direction.FLAT


def test_momentum_outside_universe_is_flat() -> None:
    outsider = stock("ZZZ")
    bars = make_bars(outsider, geometric(100, 0.05, 30))
    strat = MomentumStrategy(FakeReader(ALL_BARS), list(UNIVERSE.values()), SMALL)
    signal = strat.on_bars(outsider, bars, bars[-1].available_at)
    assert signal.direction is Direction.FLAT
    assert "no está en el universo" in signal.reason


def test_momentum_needs_enough_peers_with_data() -> None:
    aaa = UNIVERSE["AAA"]
    reader = FakeReader({aaa: ALL_BARS[aaa]})  # los demás sin datos
    direction, _, reason = _vote("AAA", reader)
    assert direction is Direction.FLAT
    assert "activos con datos" in reason


def test_momentum_ignores_most_recent_skip_bars() -> None:
    # CCC es plano pero se dispara en las 2 últimas velas: con skip=2 no debe contar como el mejor.
    ccc = UNIVERSE["CCC"]
    bars = make_bars(ccc, [100.0] * 28 + [150.0, 200.0])
    data = dict(ALL_BARS) | {ccc: bars}
    strat = MomentumStrategy(FakeReader(data), list(UNIVERSE.values()), SMALL)
    assert strat.on_bars(ccc, bars, bars[-1].available_at).direction is Direction.FLAT


def test_momentum_peers_are_read_point_in_time() -> None:
    # Las velas de los demás posteriores a ``now`` no deben influir: el lector filtra por as_of.
    aaa = UNIVERSE["AAA"]
    now = ALL_BARS[aaa][19].available_at
    strat = MomentumStrategy(FakeReader(ALL_BARS), list(UNIVERSE.values()), SMALL)
    signal = strat.on_bars(aaa, ALL_BARS[aaa][:20], now)
    assert signal.direction is Direction.LONG


def test_momentum_detects_reader_leaking_future() -> None:
    aaa = UNIVERSE["AAA"]
    now = ALL_BARS[aaa][19].available_at
    strat = MomentumStrategy(FakeReader(ALL_BARS, leak_future=True), list(UNIVERSE.values()), SMALL)
    with pytest.raises(LookAheadError):
        strat.on_bars(aaa, ALL_BARS[aaa][:20], now)


# --- comunes -------------------------------------------------------------------------------------------------


def test_strategies_reject_future_bars() -> None:
    bars = make_bars(AAA, linear(100, 1, 80))
    with pytest.raises(LookAheadError):
        TrendStrategy().on_bars(AAA, bars, bars[-1].available_at - timedelta(days=1))
