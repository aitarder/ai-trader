"""Tests de ``events.regime`` (bloque C13): régimen risk-on / risk-off a partir de SPY y el VIX."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import pytest

from core.config import load_config
from core.contracts import Bar, Direction, LookAheadError
from events.regime import CATEGORY, NEUTRAL, RISK_OFF, RISK_ON, SPY, RegimeEventSource, RegimeParams, load_regime_params
from tests.helpers_events import ListReader, reader_with, us_business_days, vix_bars
from tests.helpers_strategies import FakeReader

N = 800
DAYS = us_business_days(date(2023, 1, 2), N)
CALM_TAIL = 20


def spy_path(drift: float, noise: float, tail_noise: float | None = None) -> list[float]:
    """Cierres de SPY: deriva diaria fija y ruido alternante; las últimas 20 velas con ``tail_noise``."""
    out, price = [], 100.0
    for i in range(N):
        amp = tail_noise if tail_noise is not None and i >= N - CALM_TAIL else noise
        price *= 1 + drift + (amp if i % 2 else -amp)
        out.append(price)
    return out


def vix_path(kind: str) -> list[float]:
    if kind == "low":  # baja de 30 a 12: el último cierre es de los más bajos
        return [30.0 - 18.0 * i / (N - 1) for i in range(N)]
    return [12.0 + 28.0 * i / (N - 1) for i in range(N)]  # "high": sube hasta el máximo


def source(spy: list[float], vix: list[float]) -> tuple[RegimeEventSource, datetime, list[Bar], list[Bar]]:
    sbars = vix_bars(DAYS, spy, instrument=SPY)
    vbars = vix_bars(DAYS, vix)
    reader = reader_with([*sbars, *vbars])
    as_of = vbars[-1].available_at + timedelta(hours=2)
    return RegimeEventSource(reader), as_of, sbars, vbars


def test_risk_on_is_long() -> None:
    src, as_of, *_ = source(spy_path(0.001, 0.01, 0.001), vix_path("low"))
    (event,) = src.events(as_of=as_of)
    assert event.category == CATEGORY == "regimen"
    assert event.expected_direction is Direction.LONG
    assert event.impact > 0.9 and event.instruments == () and event.confidence == 0.5
    assert RISK_ON in event.summary


def test_risk_off_is_short() -> None:
    src, as_of, *_ = source(spy_path(-0.001, 0.001, 0.02), vix_path("high"))
    (event,) = src.events(as_of=as_of)
    assert event.expected_direction is Direction.SHORT
    assert event.impact > 0.9
    assert RISK_OFF in event.summary


def test_mixed_signals_are_neutral() -> None:
    # tendencia alcista (+1), VIX en máximos (−1), volatilidad estable (~+0,4): puntuación ~0,14
    src, as_of, *_ = source(spy_path(0.001, 0.01), vix_path("high"))
    (event,) = src.events(as_of=as_of)
    assert event.expected_direction is Direction.FLAT
    assert NEUTRAL in event.summary
    assert event.impact < 0.33


def test_event_is_deterministic_and_point_in_time() -> None:
    src, as_of, sbars, _ = source(spy_path(0.001, 0.01, 0.001), vix_path("low"))
    assert src.events(as_of=as_of) == src.events(as_of=as_of)
    earlier = sbars[-6].available_at + timedelta(hours=2)
    (old,) = src.events(as_of=earlier)
    (new,) = src.events(as_of=as_of)
    assert old.event_id != new.event_id
    assert old.detected_at <= earlier


def test_future_bars_from_reader_raise_lookahead() -> None:
    sbars = vix_bars(DAYS, spy_path(0.001, 0.01), instrument=SPY)
    vbars = vix_bars(DAYS, vix_path("low"))
    src = RegimeEventSource(ListReader([*sbars, *vbars]))  # lector defectuoso: no filtra por as_of
    with pytest.raises(LookAheadError):
        src.events(as_of=sbars[-5].available_at)


def test_missing_or_stale_data_gives_no_event() -> None:
    sbars = vix_bars(DAYS, spy_path(0.001, 0.01), instrument=SPY)
    vbars = vix_bars(DAYS, vix_path("low"))
    as_of = vbars[-1].available_at + timedelta(hours=2)
    assert RegimeEventSource(reader_with(sbars)).events(as_of=as_of) == []  # sin VIX
    assert RegimeEventSource(reader_with(vbars)).events(as_of=as_of) == []  # sin SPY
    assert RegimeEventSource(reader_with([*sbars[:100], *vbars[:100]])).events(as_of=as_of) == []  # poca historia
    both = reader_with([*sbars, *vbars])
    assert RegimeEventSource(both).events(as_of=as_of + timedelta(days=30)) == []  # datos viejos


def test_naive_as_of_is_rejected() -> None:
    src, *_ = source(spy_path(0.001, 0.01), vix_path("low"))
    with pytest.raises(ValueError, match="zona horaria"):
        src.events(as_of=datetime(2026, 1, 1))


def test_hysteresis_keeps_regime_until_pulled_back() -> None:
    src = RegimeEventSource(FakeReader({}))
    assert src._next_state(RISK_ON, 0.25) == RISK_ON  # entre 0,23 y 0,33: se mantiene
    assert src._next_state(RISK_ON, 0.20) == NEUTRAL
    assert src._next_state(NEUTRAL, 0.25) == NEUTRAL  # no entra hasta cruzar 0,33
    assert src._next_state(NEUTRAL, 0.40) == RISK_ON
    assert src._next_state(RISK_OFF, -0.25) == RISK_OFF
    assert src._next_state(RISK_OFF, -0.20) == NEUTRAL
    assert src._next_state(RISK_ON, -0.9) == RISK_OFF  # salto brusco: pasa por neutral y entra en risk-off


def test_params_from_config_and_validation() -> None:
    p = load_regime_params()
    assert (p.trend_ma, p.rank_window, p.on_level) == (200, 500, 0.33)
    raw: dict[str, Any] = dict(load_config("events")["regime_v1"])
    assert RegimeParams.from_mapping(raw) == p
    with pytest.raises(ValueError, match="faltan"):
        RegimeParams.from_mapping({k: v for k, v in raw.items() if k != "on_level"})
    with pytest.raises(ValueError):
        RegimeParams.from_mapping({**raw, "off_level": 0.5})
    with pytest.raises(ValueError):
        RegimeParams.from_mapping({**raw, "hysteresis": 0.5})  # las zonas se solaparían
    with pytest.raises(ValueError):
        RegimeParams.from_mapping({**raw, "vol_short": 300})
