"""Techo fijo de entradas por día en ``risk/`` (bloque S35, decisión #34)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from core.config import load_config
from core.contracts import Direction, RiskDecision
from risk.limits import RiskLimits, load_risk_limits
from risk.risk_engine import RiskEngine
from risk.trade_limit import DailyEntryLimit
from tests.helpers_risk import AAPL, NOW, SPY, ZeroCosts, limits, position_of, proposal, state


def engine(max_trades: int | None = 2) -> RiskEngine:
    return RiskEngine(limits(max_trades_per_day=max_trades), ZeroCosts())


def test_third_entry_of_the_day_is_blocked_with_reason() -> None:
    risk = engine(2)
    assert risk.evaluate(proposal(SPY), state(), 100.0, NOW).decision is RiskDecision.APPROVE
    assert risk.evaluate(proposal(AAPL), state(), 100.0, NOW + timedelta(hours=1)).decision is RiskDecision.APPROVE
    third = risk.evaluate(proposal(SPY), state(), 100.0, NOW + timedelta(hours=2))
    assert third.decision is RiskDecision.BLOCK and third.approved_quantity == 0
    assert "tope diario de operaciones" in third.reasons[0] and "2 de 2" in third.reasons[0]


def test_counter_resets_the_next_utc_day() -> None:
    risk = engine(1)
    assert risk.evaluate(proposal(), state(), 100.0, NOW).decision is RiskDecision.APPROVE
    assert risk.evaluate(proposal(), state(), 100.0, NOW).decision is RiskDecision.BLOCK
    assert risk.evaluate(proposal(), state(), 100.0, NOW + timedelta(days=1)).decision is RiskDecision.APPROVE


def test_closes_never_count_and_are_never_blocked() -> None:
    risk = engine(1)
    held = state(position_of(SPY, 10))
    for _ in range(3):  # cierres repetidos: ni cuentan ni se bloquean
        assert risk.evaluate(proposal(SPY, Direction.FLAT), held, 100.0, NOW).decision is RiskDecision.APPROVE
    assert risk.evaluate(proposal(AAPL), state(), 100.0, NOW).decision is RiskDecision.APPROVE  # la 1.ª entrada cabe


def test_blocked_entries_do_not_consume_the_budget() -> None:
    risk = engine(1)
    broke = state(kill=True)  # kill-switch: bloquea la entrada por otro motivo
    assert risk.evaluate(proposal(), broke, 100.0, NOW).decision is RiskDecision.BLOCK
    assert risk.evaluate(proposal(), state(), 100.0, NOW).decision is RiskDecision.APPROVE


def test_without_the_limit_nothing_changes() -> None:
    risk = engine(None)
    assert risk.entry_limit is None
    for _ in range(20):
        assert risk.evaluate(proposal(), state(), 100.0, NOW).decision is RiskDecision.APPROVE


def test_explicit_limit_object_and_persistence() -> None:
    shared = DailyEntryLimit(3)
    risk = RiskEngine(limits(), ZeroCosts(), entry_limit=shared)
    risk.evaluate(proposal(), state(), 100.0, NOW)
    saved = shared.to_dict()
    restored = DailyEntryLimit.from_dict(saved)
    assert restored.count(NOW) == 1 and restored.max_entries == 3
    assert DailyEntryLimit.from_dict(saved, max_entries=5).max_entries == 5  # manda la config actual


def test_limit_validation() -> None:
    with pytest.raises(ValueError, match="max_entries"):
        DailyEntryLimit(0)
    with pytest.raises(ValueError, match="zona horaria"):
        DailyEntryLimit(1).register(datetime(2026, 3, 2, 15, 0))
    with pytest.raises(ValueError, match="max_trades_per_day"):
        limits(max_trades_per_day=0)
    with pytest.raises(ValueError, match="max_trades_per_day"):
        limits(max_trades_per_day=2.5)


def test_day_is_utc() -> None:
    lim = DailyEntryLimit(1)
    lim.register(datetime(2026, 3, 2, 23, 30, tzinfo=UTC))
    assert lim.reached(datetime(2026, 3, 2, 23, 59, tzinfo=UTC)) is not None
    assert lim.reached(datetime(2026, 3, 3, 0, 1, tzinfo=UTC)) is None


def test_example_config_has_the_ceiling_and_two_percent_risk() -> None:
    cfg = load_config("risk_limits")
    assert cfg["risk_per_trade"] == 0.02  # decisión #35
    assert cfg["max_trades_per_day"] == 20  # decisión #34, 20 desde #49
    loaded = load_risk_limits()
    assert loaded.max_trades_per_day == 20 and loaded.risk_per_trade == 0.02


def test_config_without_the_key_has_no_ceiling() -> None:
    data = {k: v for k, v in load_config("risk_limits").items() if k != "max_trades_per_day"}
    assert RiskLimits.from_dict(data).max_trades_per_day is None
