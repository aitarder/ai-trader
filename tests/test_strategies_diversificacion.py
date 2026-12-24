"""Estrategias del 21-12 que votan distinto a las de tendencia: retroceso en tendencia, apertura y saltos."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from core.contracts import AssetClass, Bar, Direction, Instrument
from engine.strategy_roster import BUILDERS
from strategies.gap_drift import GapDriftStrategy
from strategies.opening_range import OpeningRangeStrategy
from strategies.pullback_trend import PullbackTrendStrategy
from strategies.us_sessions import sessions
from tests.helpers_strategies import geometric, make_bars, stock

AAPL = stock("AAPL")


def _vote(strategy: object, inst: Instrument, bars: list[Bar]):  # type: ignore[no-untyped-def]
    return strategy.on_bars(inst, bars, bars[-1].available_at)  # type: ignore[attr-defined]


# --- retroceso en tendencia -------------------------------------------------------------------------------------


def test_pullback_compra_la_caida_en_tendencia_alcista() -> None:
    closes = geometric(100, 0.004, 220) + [0.0, 0.0]
    closes[-2] = closes[-3] * 0.97
    closes[-1] = closes[-2] * 0.98
    sig = _vote(PullbackTrendStrategy(), AAPL, make_bars(AAPL, closes))
    assert sig.direction is Direction.LONG
    assert sig.suggested_stop is not None and sig.suggested_stop < closes[-1]
    assert "retroceso" in sig.reason


def test_pullback_sin_caida_o_ya_recuperado_es_flat() -> None:
    closes = geometric(100, 0.004, 222)
    assert _vote(PullbackTrendStrategy(), AAPL, make_bars(AAPL, closes)).direction is Direction.FLAT
    closes[-3] = closes[-4] * 0.95  # caída y rebote fuerte por encima de la media corta
    closes[-2] = closes[-4] * 1.02
    closes[-1] = closes[-4] * 1.04
    assert _vote(PullbackTrendStrategy(), AAPL, make_bars(AAPL, closes)).direction is Direction.FLAT


def test_pullback_vende_rebote_en_tendencia_bajista_solo_con_cortos() -> None:
    closes = geometric(300, -0.004, 220) + [0.0, 0.0]
    closes[-2] = closes[-3] * 1.03
    closes[-1] = closes[-2] * 1.02
    bars = make_bars(AAPL, closes)
    assert _vote(PullbackTrendStrategy(), AAPL, bars).direction is Direction.SHORT
    assert _vote(PullbackTrendStrategy({"allow_short": 0}), AAPL, bars).direction is Direction.FLAT


def test_pullback_parametros_invalidos() -> None:
    with pytest.raises(ValueError):
        PullbackTrendStrategy({"entry_rsi": 60})
    with pytest.raises(ValueError):
        PullbackTrendStrategy({"nada": 1})


# --- velas intradía de EE. UU. ----------------------------------------------------------------------------------


def _session(day: date, opens_closes: list[tuple[float, float]], volumes: list[float], minutes: int = 15) -> list[Bar]:
    """Velas de ``minutes`` desde las 9:30 de Nueva York (14:30 UTC en invierno); timestamp = cierre."""
    start = datetime(day.year, day.month, day.day, 14, 30, tzinfo=UTC)
    out = []
    for i, ((o, c), v) in enumerate(zip(opens_closes, volumes, strict=True)):
        ts = start + timedelta(minutes=minutes * (i + 1))
        out.append(Bar(AAPL, ts, ts, o, max(o, c) * 1.001, min(o, c) * 0.999, c, v))
    return out


def _flat_days(n: int, price: float = 100.0, first: date = date(2025, 1, 6)) -> list[Bar]:
    bars: list[Bar] = []
    day = first
    while len({b.timestamp.date() for b in bars}) < n:
        if day.weekday() < 5:
            bars += _session(day, [(price, price * 1.001), (price * 1.001, price)] * 13, [1_000.0] * 26)
        day += timedelta(days=1)
    return bars


def test_sesiones_de_nueva_york() -> None:
    bars = _flat_days(3)
    days = sessions(bars)
    assert len(days) == 3 and all(len(d) == 26 for _, d in days)


def test_opening_range_ruptura_al_alza_con_volumen() -> None:
    history = _flat_days(10)
    today = _session(
        date(2025, 1, 20),
        [(100, 100.4), (100.4, 100.2), (100.3, 101.2), (101.2, 101.5)],
        [3_000, 3_000, 2_000, 2_000],
    )
    sig = _vote(OpeningRangeStrategy(), AAPL, history + today)
    assert sig.direction is Direction.LONG
    assert sig.suggested_stop is not None and 100 < sig.suggested_stop < 100.5


def test_opening_range_ruptura_fallida_poco_volumen_y_velas_diarias() -> None:
    history = _flat_days(10)
    failed = _session(
        date(2025, 1, 20),
        [(100, 100.4), (100.4, 100.2), (100.3, 101.0), (101.0, 99.95)],
        [3_000, 3_000, 2_000, 2_000],
    )
    assert _vote(OpeningRangeStrategy(), AAPL, history + failed).direction is Direction.FLAT
    quiet = _session(date(2025, 1, 20), [(100, 100.4), (100.4, 100.2), (100.3, 101.2)], [500, 500, 500])
    assert "poco volumen" in _vote(OpeningRangeStrategy(), AAPL, history + quiet).reason
    daily = make_bars(AAPL, geometric(100, 0.01, 30))
    assert "intradía" in _vote(OpeningRangeStrategy(), AAPL, daily).reason


def test_opening_range_se_cierra_antes_los_dias_que_la_bolsa_cierra_a_las_13() -> None:
    """Es una operación del día: en Nochebuena no llegaba la hora de votar FLAT y se quedaba abierta hasta el 28."""
    history = _flat_days(10, first=date(2026, 12, 10))
    assert history[-1].timestamp.date() == date(2026, 12, 23)
    climb = [(100, 100.4), (100.4, 100.2)] + [(101 + 0.1 * i, 101.1 + 0.1 * i) for i in range(12)]
    volumes = [3_000.0] * 2 + [2_000.0] * 12
    for day, at_noon in ((date(2026, 12, 24), Direction.FLAT), (date(2026, 12, 28), Direction.LONG)):
        bars = history + _session(day, climb, volumes)
        by_time = {b.timestamp.strftime("%H:%M"): i for i, b in enumerate(bars) if b.timestamp.date() == day}
        assert _vote(OpeningRangeStrategy(), AAPL, bars[: by_time["17:00"] + 1]).direction is Direction.LONG  # 12:00
        assert _vote(OpeningRangeStrategy(), AAPL, bars[: by_time["17:15"] + 1]).direction is at_noon  # 12:15


def test_opening_range_solo_eeuu() -> None:
    sap = Instrument("SAP", AssetClass.STOCK, currency="EUR", exchange="XETRA")
    bars = make_bars(sap, geometric(100, 0.01, 30))
    assert _vote(OpeningRangeStrategy(), sap, bars).direction is Direction.FLAT


# --- salto de apertura con volumen -------------------------------------------------------------------------------


def _daily_with_gap(gap: float, after: list[float], volume: float = 5_000.0) -> list[Bar]:
    bars = make_bars(AAPL, [100.0] * 10)
    last = bars[-1]
    out = list(bars)
    prev = last.close
    for i, close in enumerate(after):
        ts = last.timestamp + timedelta(days=i + 1)
        o = prev * (1 + gap) if i == 0 else prev
        out.append(
            Bar(AAPL, ts, ts, o, max(o, close) * 1.005, min(o, close) * 0.995, close, volume if i == 0 else 1_000)
        )
        prev = close
    return out


def test_gap_drift_sigue_el_salto_mientras_el_hueco_siga_abierto() -> None:
    sig = _vote(GapDriftStrategy(), AAPL, _daily_with_gap(0.06, [106.5, 107.0]))
    assert sig.direction is Direction.LONG and sig.suggested_stop == pytest.approx(100.0)
    closed = _vote(GapDriftStrategy(), AAPL, _daily_with_gap(0.06, [106.5, 99.5]))
    assert closed.direction is Direction.FLAT and "se cerró" in closed.reason


def test_gap_drift_salto_bajista_sin_volumen_y_caducado() -> None:
    assert _vote(GapDriftStrategy(), AAPL, _daily_with_gap(-0.05, [94.0])).direction is Direction.SHORT
    assert _vote(GapDriftStrategy({"allow_short": 0}), AAPL, _daily_with_gap(-0.05, [94.0])).direction is (
        Direction.FLAT
    )
    assert _vote(GapDriftStrategy(), AAPL, _daily_with_gap(0.06, [106.0], volume=1_000)).direction is Direction.FLAT
    old = _daily_with_gap(0.06, [106.5, 107, 108, 109, 110])
    assert _vote(GapDriftStrategy(), AAPL, old).direction is Direction.FLAT


def test_gap_drift_con_velas_intradia() -> None:
    history = _flat_days(6)
    today = _session(date(2025, 1, 20), [(105, 105.5), (105.5, 106)], [5_000, 1_000])
    assert _vote(GapDriftStrategy(), AAPL, history + today).direction is Direction.LONG


def test_las_nuevas_se_pueden_aprobar_y_montar() -> None:
    for sid in ("pullback_trend_v1", "opening_range_v1", "gap_drift_v1"):
        assert BUILDERS[sid](None, [], None).strategy_id == sid  # type: ignore[arg-type]
