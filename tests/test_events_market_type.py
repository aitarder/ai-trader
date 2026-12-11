"""Tests de ``MarketTypeEventSource`` (C30): tendencia / lateral / pánico a partir de SPY y el VIX."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any

import pytest

from core.config import load_config
from core.contracts import Bar, Direction, LookAheadError
from events.regime import (
    PANIC,
    RANGE,
    SPY,
    STRATEGIES_BY_MARKET_TYPE,
    TREND,
    MarketTypeEventSource,
    MarketTypeParams,
    classify_market_type,
    load_market_type_params,
    market_type_of,
    strategies_for_market_type,
)
from tests.helpers_events import reader_with, us_business_days, vix_bars
from tests.helpers_strategies import FakeReader

N = 400
DAYS = us_business_days(date(2024, 1, 2), N)


def calm_vix() -> list[float]:
    return [14.0 + (i % 3) for i in range(N)]


def trending(drift: float = 0.004) -> list[float]:
    return [100.0 * (1 + drift) ** i for i in range(N)]


def choppy() -> list[float]:
    return [100.0 + (2.0 if i % 2 else 0.0) for i in range(N)]


def crash() -> list[float]:
    return [100.0] * (N - 10) + [100.0 - 2.0 * (i + 1) for i in range(10)]


def source(spy: list[float], vix: list[float]) -> tuple[MarketTypeEventSource, datetime, list[Bar]]:
    sbars = vix_bars(DAYS, spy, instrument=SPY)
    vbars = vix_bars(DAYS, vix)
    reader = reader_with([*sbars, *vbars])
    return MarketTypeEventSource(reader), vbars[-1].available_at + timedelta(hours=2), sbars


def test_trend_up_and_down() -> None:
    src, as_of, _ = source(trending(), calm_vix())
    (event,) = src.events(as_of=as_of)
    assert market_type_of(event) == TREND and event.expected_direction is Direction.LONG
    assert event.category == "tipo_mercado" and event.instruments == () and "trend_v1" in event.summary
    src, as_of, _ = source(trending(-0.004), calm_vix())
    (event,) = src.events(as_of=as_of)
    assert market_type_of(event) == TREND and event.expected_direction is Direction.SHORT


def test_sideways_is_range() -> None:
    src, as_of, _ = source(choppy(), calm_vix())
    (event,) = src.events(as_of=as_of)
    assert market_type_of(event) == RANGE and event.expected_direction is Direction.FLAT
    assert "mean_reversion_v1" in event.summary and "key_levels_v1" in event.summary


def test_panic_needs_high_vix_and_spike_or_drawdown() -> None:
    src, as_of, _ = source(crash(), calm_vix()[:-1] + [45.0])
    (event,) = src.events(as_of=as_of)
    assert market_type_of(event) == PANIC and event.urgency > 0 and "panic_rebound_v1" in event.summary
    # VIX alto pero SPY quieto y sin subida rápida de hoy: no es pánico
    slow_vix = calm_vix()[:-40] + [30.0 + 0.1 * i for i in range(40)]
    src, as_of, _ = source(choppy(), slow_vix)
    (event,) = src.events(as_of=as_of)
    assert market_type_of(event) == RANGE


def test_deterministic_point_in_time_and_missing_data() -> None:
    src, as_of, sbars = source(trending(), calm_vix())
    assert src.events(as_of=as_of) == src.events(as_of=as_of)
    old = src.events(as_of=sbars[-6].available_at + timedelta(hours=2))
    assert old and old[0].event_id != src.events(as_of=as_of)[0].event_id
    assert src.events(as_of=as_of + timedelta(days=30)) == []  # datos viejos
    assert MarketTypeEventSource(FakeReader({})).events(as_of=as_of) == []
    with pytest.raises(ValueError, match="zona horaria"):
        src.events(as_of=datetime(2026, 1, 1))
    sbars_all = vix_bars(DAYS, trending(), instrument=SPY)
    leaky = MarketTypeEventSource(FakeReader({SPY: sbars_all}, leak_future=True))
    with pytest.raises(LookAheadError):
        leaky.events(as_of=sbars_all[-5].available_at)


def test_classify_returns_none_without_history() -> None:
    p = load_market_type_params()
    assert classify_market_type([100.0] * 10, [15.0] * 300, p) is None
    assert classify_market_type(trending(), [15.0] * 10, p) is None


def test_mapping_and_label_helpers() -> None:
    assert set(STRATEGIES_BY_MARKET_TYPE) == {TREND, RANGE, PANIC}
    assert strategies_for_market_type(PANIC) == ("panic_rebound_v1",)
    with pytest.raises(ValueError):
        strategies_for_market_type("otro")
    src, as_of, _ = source(trending(), calm_vix())
    (event,) = src.events(as_of=as_of)
    assert market_type_of(event) == TREND
    assert market_type_of(replace(event, category="miedo")) is None


def test_every_mapped_strategy_is_in_the_validation_catalog() -> None:
    from tools.validar_todo import catalog

    ids = {s.strategy_id for s in catalog()}
    assert {sid for fits in STRATEGIES_BY_MARKET_TYPE.values() for sid in fits} <= ids


def test_params_from_config_and_validation() -> None:
    p = load_market_type_params()
    assert (p.er_window, p.trend_er, p.panic_pct) == (40, 0.25, 0.90)
    raw: dict[str, Any] = dict(load_config("events")["market_type_v1"])
    assert MarketTypeParams.from_mapping(raw) == p
    with pytest.raises(ValueError, match="faltan"):
        MarketTypeParams.from_mapping({k: v for k, v in raw.items() if k != "trend_er"})
    with pytest.raises(ValueError):
        MarketTypeParams.from_mapping({**raw, "spike_ratio": 0.9})
    with pytest.raises(ValueError):
        MarketTypeParams.from_mapping({**raw, "spike_window": 400})
