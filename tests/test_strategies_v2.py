"""Tests de las estrategias v2 (bloque C8): parámetros por clase de activo, histéresis y tendencia normalizada."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest

from core.config import load_config
from core.contracts import AssetClass, Direction, Instrument, LookAheadError
from strategies.mean_reversion import MeanReversionStrategy
from strategies.mean_reversion_v2 import MeanReversionV2Strategy
from strategies.momentum import MomentumStrategy
from strategies.momentum_v2 import MomentumV2Strategy
from strategies.params import resolve_params, resolve_params_by_class
from strategies.trend import TrendStrategy
from strategies.trend_v2 import TrendV2Strategy
from tests.helpers_strategies import FakeReader, geometric, make_bars, sideways, stock

AAA = stock("AAA")
BTC = Instrument("BTC", AssetClass.CRYPTO, exchange="KRAKEN")


# --- parámetros por clase de activo ---------------------------------------------------------------------------


def test_v1_sections_are_untouched_and_v2_defaults_match_v1() -> None:
    cfg = load_config("strategies")
    assert "by_asset_class" not in cfg["momentum_v2"]  # activarlo es decisión posterior a validar
    for v1, v2 in (
        ("trend_v1", "trend_v2"),
        ("mean_reversion_v1", "mean_reversion_v2"),
        ("momentum_v1", "momentum_v2"),
    ):
        assert all(cfg[v2][k] == cfg[v1][k] for k in cfg[v1] if k in cfg[v2]), v2
    assert resolve_params("momentum_v1", None)["lookback"] == 126


def test_by_asset_class_replaces_only_named_keys() -> None:
    default, per_class = resolve_params_by_class("momentum_v2", None, {"crypto": {"lookback": 21, "skip": 0}})
    assert default["lookback"] == 126 and set(per_class) == {AssetClass.CRYPTO}
    crypto = per_class[AssetClass.CRYPTO]
    assert (crypto["lookback"], crypto["skip"], crypto["top_fraction"]) == (21, 0, default["top_fraction"])
    # los parámetros explícitos mandan sobre todo
    _, per_class = resolve_params_by_class("momentum_v2", {"lookback": 30}, {"crypto": {"lookback": 21}})
    assert per_class[AssetClass.CRYPTO]["lookback"] == 30
    assert resolve_params_by_class("momentum_v2")[1] == {}  # sin subsección: todo igual


def test_by_asset_class_can_come_from_config(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg: dict[str, Any] = {
        "momentum_v2": {**load_config("strategies")["momentum_v2"], "by_asset_class": {"etf": {"skip": 5}}}
    }
    monkeypatch.setattr("strategies.params.load_config", lambda name: cfg)
    assert resolve_params_by_class("momentum_v2")[1][AssetClass.ETF]["skip"] == 5


@pytest.mark.parametrize(
    "by_class",
    [{"marte": {"lookback": 5}}, {"crypto": {"nope": 5}}, {"crypto": {"lookback": float("nan")}}, {"crypto": [1]}],
)
def test_by_asset_class_rejects_bad_input(by_class: Any) -> None:
    with pytest.raises(ValueError):
        resolve_params_by_class("momentum_v2", None, by_class)


def test_v1_rejects_by_asset_class_in_its_section(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg: dict[str, Any] = {"trend_v1": {**load_config("strategies")["trend_v1"], "by_asset_class": {}}}
    monkeypatch.setattr("strategies.params.load_config", lambda name: cfg)
    with pytest.raises(ValueError):
        TrendStrategy()  # las v1 no cambian: no leen by_asset_class


def test_invalid_class_params_fail_at_construction() -> None:
    with pytest.raises(ValueError):
        TrendV2Strategy(by_asset_class={"crypto": {"fast_ma": 60}})  # fast >= slow en cripto


# --- trend_v2 -------------------------------------------------------------------------------------------------


def _noisy_uptrend(amplitude: float) -> list[float]:
    return [c * (1 + (amplitude if i % 2 else -amplitude)) for i, c in enumerate(geometric(100, 0.004, 90))]


def test_trend_v2_same_cross_weighs_less_in_a_volatile_asset() -> None:
    quiet = make_bars(AAA, _noisy_uptrend(0.001))
    wild = make_bars(AAA, _noisy_uptrend(0.02))
    strat = TrendV2Strategy({"min_z": 0.01})
    s_quiet = strat.on_bars(AAA, quiet, quiet[-1].available_at)
    s_wild = strat.on_bars(AAA, wild, wild[-1].available_at)
    assert s_quiet.direction is Direction.LONG and s_wild.direction is Direction.LONG
    assert s_quiet.strength > s_wild.strength
    assert "volatilidades" in s_quiet.reason and s_quiet.strategy_id == "trend_v2"


def test_trend_v2_flat_when_below_min_z_and_when_series_is_flat() -> None:
    wild = make_bars(AAA, _noisy_uptrend(0.02))
    assert TrendV2Strategy({"min_z": 2.9}).on_bars(AAA, wild, wild[-1].available_at).direction is Direction.FLAT
    flat = make_bars(AAA, [100.0] * 90)
    assert TrendV2Strategy().on_bars(AAA, flat, flat[-1].available_at).direction is Direction.FLAT


def test_trend_v2_zero_volatility_with_gap_is_full_strength() -> None:
    bars = make_bars(AAA, geometric(100, 0.01, 90))  # retornos constantes: σ = 0 pero hay tendencia
    signal = TrendV2Strategy().on_bars(AAA, bars, bars[-1].available_at)
    assert signal.direction is Direction.LONG and signal.strength == 1.0


def test_trend_v2_params_by_class() -> None:
    strat = TrendV2Strategy(by_asset_class={"crypto": {"min_z": 2.9}})
    values = _noisy_uptrend(0.02)
    stock_bars, crypto_bars = make_bars(AAA, values), make_bars(BTC, values)
    assert strat.on_bars(AAA, stock_bars, stock_bars[-1].available_at).direction is Direction.LONG
    assert strat.on_bars(BTC, crypto_bars, crypto_bars[-1].available_at).direction is Direction.FLAT


def test_trend_v2_per_class_history_requirement() -> None:
    strat = TrendV2Strategy(by_asset_class={"crypto": {"slow_ma": 70}})
    assert strat.metadata.min_history == 50  # la menor de las clases (la base protege a todas)
    short = make_bars(BTC, geometric(100, 0.01, 60))
    signal = strat.on_bars(BTC, short, short[-1].available_at)
    assert signal.direction is Direction.FLAT and "historia insuficiente" in signal.reason


# --- mean_reversion_v2 ----------------------------------------------------------------------------------------


def test_mean_reversion_v2_matches_v1_without_overrides() -> None:
    for tail in ([95, 90, 85], [106, 111, 116], [0.0, 0.0, 0.0]):
        bars = make_bars(AAA, sideways(60) + [100 + t if t else 100 for t in tail])
        v1 = MeanReversionStrategy().on_bars(AAA, bars, bars[-1].available_at)
        v2 = MeanReversionV2Strategy().on_bars(AAA, bars, bars[-1].available_at)
        assert v2.strategy_id == "mean_reversion_v2"
        assert (v2.direction, v2.strength, v2.confidence, v2.reason) == (
            v1.direction,
            v1.strength,
            v1.confidence,
            v1.reason,
        )


def test_mean_reversion_v2_params_by_class() -> None:
    strat = MeanReversionV2Strategy(by_asset_class={"crypto": {"bb_std": 20.0}})  # en cripto nunca hay extremo
    values = sideways(60) + [95, 90, 85]
    stock_bars, crypto_bars = make_bars(AAA, values), make_bars(BTC, values)
    assert strat.on_bars(AAA, stock_bars, stock_bars[-1].available_at).direction is Direction.LONG
    assert strat.on_bars(BTC, crypto_bars, crypto_bars[-1].available_at).direction is Direction.FLAT


# --- momentum_v2 ----------------------------------------------------------------------------------------------

UNIVERSE = {s: stock(s) for s in "PQRSXY"}
TINY = {"lookback": 1, "skip": 0, "min_universe": 3, "full_universe": 6}


def _bars_from_returns(inst: Instrument, returns: Sequence[float]) -> list[Any]:
    closes = [100.0]
    for r in returns:
        closes.append(closes[-1] * (1 + r))
    return make_bars(inst, closes)


def _world(prev: Mapping[str, float], last: Mapping[str, float]) -> dict[Instrument, list[Any]]:
    return {UNIVERSE[s]: _bars_from_returns(UNIVERSE[s], [0.0, 0.0, prev[s], last[s]]) for s in UNIVERSE}


# t-1: P1 Q2 Y3 R4 S5 X10 (X es el mejor);  t: P-2 Q0 R3 X4 S5 Y6 (X cae al 4.º de 6, percentil 0,6)
PREV = {"P": 0.01, "Q": 0.02, "Y": 0.03, "R": 0.04, "S": 0.05, "X": 0.10}
LAST = {"P": -0.02, "Q": 0.0, "R": 0.03, "X": 0.04, "S": 0.05, "Y": 0.06}


def _vote(strategy_cls: type, symbol: str, world: Mapping[Instrument, list[Any]], **params: float) -> Any:
    p = {**TINY, **params}
    strat = strategy_cls(FakeReader(world), list(UNIVERSE.values()), p)
    inst = UNIVERSE[symbol]
    return strat.on_bars(inst, world[inst], world[inst][-1].available_at)


def test_momentum_v2_keeps_long_after_dropping_into_hold_zone() -> None:
    world = _world(PREV, LAST)
    v1 = _vote(MomentumStrategy, "X", world)
    v2 = _vote(MomentumV2Strategy, "X", world, hold_fraction=0.5, hold_memory=1)
    assert v1.direction is Direction.FLAT  # v1 sale del grupo al instante
    assert v2.direction is Direction.LONG and "mantiene" in v2.reason
    assert 0 < v2.strength < 0.5  # en la zona de mantener, la fuerza baja del borde


def test_momentum_v2_does_not_enter_through_the_hold_zone() -> None:
    world = _world(PREV, LAST)
    prev = dict(PREV, X=0.03, Y=0.10)  # antes X era el 3.º (percentil 0,4): nunca entró en el grupo
    world = _world(prev, LAST)
    assert _vote(MomentumV2Strategy, "X", world, hold_fraction=0.5, hold_memory=1).direction is Direction.FLAT


def test_momentum_v2_exits_below_hold_fraction() -> None:
    last = dict(LAST, X=0.02)  # X baja al 3.º (percentil 0,4): ya no está ni en el grupo ni en la zona de mantener
    world = _world(PREV, last)
    assert _vote(MomentumV2Strategy, "X", world, hold_fraction=0.5, hold_memory=1).direction is Direction.FLAT


def test_momentum_v2_short_side_is_symmetric() -> None:
    prev = {"P": -0.10, "Q": 0.02, "Y": 0.03, "R": 0.04, "S": 0.05, "X": 0.01}  # P el peor
    last = {"Q": -0.02, "X": -0.01, "P": 0.01, "Y": 0.03, "R": 0.04, "S": 0.05}  # P sube al 3.º (percentil 0,4)
    world = _world(prev, last)
    assert _vote(MomentumStrategy, "P", world).direction is Direction.FLAT
    assert _vote(MomentumV2Strategy, "P", world, hold_fraction=0.5, hold_memory=1).direction is Direction.SHORT


def test_momentum_v2_equals_v1_without_hysteresis() -> None:
    world = _world(PREV, LAST)
    for symbol in UNIVERSE:
        v1 = _vote(MomentumStrategy, symbol, world)
        for extra in ({"hold_fraction": 0.3, "hold_memory": 3}, {"hold_fraction": 0.5, "hold_memory": 0}):
            v2 = _vote(MomentumV2Strategy, symbol, world, **extra)
            assert (v2.direction, v2.strength, v2.confidence) == (v1.direction, v1.strength, v1.confidence), symbol


def test_momentum_v2_is_stateless_and_reproducible() -> None:
    world = _world(PREV, LAST)
    first = _vote(MomentumV2Strategy, "X", world, hold_fraction=0.5, hold_memory=1)
    assert first == _vote(MomentumV2Strategy, "X", world, hold_fraction=0.5, hold_memory=1)


def test_momentum_v2_reads_peers_point_in_time() -> None:
    world = _world(PREV, LAST)
    inst = UNIVERSE["X"]
    strat = MomentumV2Strategy(FakeReader(world, leak_future=True), list(UNIVERSE.values()), {**TINY, "hold_memory": 1})
    with pytest.raises(LookAheadError):
        strat.on_bars(inst, world[inst][:-1], world[inst][-2].available_at)


def test_momentum_v2_only_compares_within_asset_class() -> None:
    coin = Instrument("ETH", AssetClass.CRYPTO, exchange="KRAKEN")
    world = _world(PREV, LAST)
    world[coin] = _bars_from_returns(coin, [0.0, 0.0, 0.5, 0.5])
    strat = MomentumV2Strategy(FakeReader(world), [*UNIVERSE.values(), coin], TINY)
    signal = strat.on_bars(coin, world[coin], world[coin][-1].available_at)
    assert signal.direction is Direction.FLAT and "menos de" in signal.reason  # solo, sin pares de su clase
    stock_x = UNIVERSE["X"]  # y la cripto no distorsiona el ranking de las acciones
    assert strat.on_bars(stock_x, world[stock_x], world[stock_x][-1].available_at).direction is Direction.LONG


def test_momentum_v2_params_by_class_and_validation() -> None:
    strat = MomentumV2Strategy(FakeReader({}), [], by_asset_class={"crypto": {"lookback": 21, "skip": 0}})
    assert strat.metadata.min_history == 22  # lookback + skip + 1 de la clase más corta
    for bad in ({"hold_fraction": 0.2}, {"hold_fraction": 0.6}, {"top_fraction": 0.6}, {"hold_memory": -1}):
        with pytest.raises(ValueError):
            MomentumV2Strategy(FakeReader({}), [], bad)
