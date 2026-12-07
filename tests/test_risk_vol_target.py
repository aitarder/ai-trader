"""Tests de la volatilidad objetivo de la cartera (bloque S10)."""

from __future__ import annotations

import math
from datetime import timedelta

import pytest

from core.contracts import Direction, Instrument, LookAheadError, Position, RiskDecision
from risk.quantity import QuantityRules
from risk.risk_engine import RiskEngine
from risk.vol_target import PortfolioVolTarget, VolTargetParams, load_vol_target_params
from tests.helpers_risk import AAPL, NOW, SPY, ZeroCosts, limits, proposal, state
from tests.helpers_strategies import FakeReader, make_bars

QQQ = Instrument("QQQ", SPY.asset_class)
PARAMS = VolTargetParams(enabled=True, target_vol=0.10, window=20, min_returns=10)


def swing(amplitude: float, n: int = 40, phase: int = 0) -> list[float]:
    """Sube y baja ``amplitude`` alternando: vol diaria ≈ amplitude, sin tendencia."""
    out = [100.0]
    for i in range(1, n):
        out.append(out[-1] * ((1 + amplitude) if (i + phase) % 2 else 1 / (1 + amplitude)))
    return out


def reader(**series: list[float]) -> FakeReader:
    inst = {"SPY": SPY, "AAPL": AAPL, "QQQ": QQQ}
    out = {}
    for name, closes in series.items():
        start = NOW - timedelta(days=len(closes) - 1, hours=1)
        out[inst[name]] = make_bars(inst[name], closes, start)
    return FakeReader(out)


def test_example_config_loads() -> None:
    p = load_vol_target_params()
    assert p.enabled and p.target_vol == 0.10 and p.window == 20


def test_missing_section_means_disabled_and_bad_values_fail() -> None:
    assert VolTargetParams.from_dict(None).enabled is False
    with pytest.raises(ValueError):
        VolTargetParams.from_dict({"target_vol": 0})
    with pytest.raises(ValueError):
        VolTargetParams.from_dict({"window": 5, "min_returns": 10})


def test_calm_asset_is_not_limited() -> None:
    vt = PortfolioVolTarget(reader(SPY=swing(0.002)), PARAMS)
    assert vt.limit(state(), SPY, 20.0, 100.0, NOW).scale == 1.0  # 20 % del capital, vol ~0,6 %


def test_volatile_entry_is_scaled_to_the_target() -> None:
    vt = PortfolioVolTarget(reader(SPY=swing(0.05)), PARAMS)
    out = vt.limit(state(), SPY, 20.0, 100.0, NOW)  # 20 % × ~79 % anual ≈ 16 % > 10 %
    assert 0 < out.scale < 1
    assert out.after == pytest.approx(0.10, rel=1e-6)
    assert out.before == 0.0


def test_full_portfolio_blocks_correlated_entry_but_allows_hedge() -> None:
    vt = PortfolioVolTarget(reader(AAPL=swing(0.05), SPY=swing(0.05)), PARAMS)
    held = state(Position(AAPL, 20.0, 100.0, 100.0))  # ya ~16 % de volatilidad
    assert vt.limit(held, SPY, 10.0, 100.0, NOW).scale == 0.0
    hedge = vt.limit(held, SPY, -10.0, 100.0, NOW)  # en sentido contrario baja la volatilidad
    assert hedge.scale == 1.0 and hedge.after is not None and hedge.after < (hedge.before or 0)


def test_short_history_or_disabled_is_not_limited() -> None:
    vt = PortfolioVolTarget(reader(SPY=swing(0.05, n=5)), PARAMS)
    assert vt.limit(state(), SPY, 20.0, 100.0, NOW).scale == 1.0
    off = PortfolioVolTarget(reader(SPY=swing(0.05)), VolTargetParams(enabled=False))
    assert off.limit(state(), SPY, 20.0, 100.0, NOW).scale == 1.0


def test_reader_leaking_future_raises() -> None:
    bars = make_bars(SPY, swing(0.05), NOW - timedelta(days=30))  # 10 velas posteriores a NOW
    vt = PortfolioVolTarget(FakeReader({SPY: bars}, leak_future=True), PARAMS)
    with pytest.raises(LookAheadError):
        vt.limit(state(), SPY, 20.0, 100.0, NOW)


def test_deterministic() -> None:
    vt = PortfolioVolTarget(reader(SPY=swing(0.05)), PARAMS)
    assert vt.limit(state(), SPY, 20.0, 100.0, NOW) == vt.limit(state(), SPY, 20.0, 100.0, NOW)


def test_risk_engine_reduces_with_reason() -> None:
    rules = QuantityRules.from_config()
    vt = PortfolioVolTarget(reader(SPY=swing(0.05)), PARAMS)
    plain = RiskEngine(limits(), ZeroCosts(), quantity_rules=rules)
    target = RiskEngine(limits(), ZeroCosts(), quantity_rules=rules, vol_target=vt)
    prop = proposal(SPY, Direction.LONG, fraction=0.005, stop=0.01)  # pide 50 → recorta a 20 (exposición 20 %)
    before = plain.evaluate(prop, state(), 100.0, NOW)
    after = target.evaluate(prop, state(), 100.0, NOW)
    assert after.decision is RiskDecision.REDUCE
    assert after.approved_quantity < before.approved_quantity
    assert any("volatilidad de la cartera" in r for r in after.reasons)
    assert math.isclose(after.approved_quantity, math.floor(after.approved_quantity))


def test_risk_engine_close_is_never_limited() -> None:
    vt = PortfolioVolTarget(reader(SPY=swing(0.05)), PARAMS)
    engine = RiskEngine(limits(), ZeroCosts(), vol_target=vt)
    held = state(Position(SPY, 20.0, 100.0, 100.0))
    out = engine.evaluate(proposal(SPY, Direction.FLAT, 0.0, 0.0), held, 100.0, NOW)
    assert out.decision is RiskDecision.APPROVE and out.approved_quantity == 20
