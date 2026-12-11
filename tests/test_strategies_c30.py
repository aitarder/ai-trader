"""Tests de C30 (análisis profesional): ``multi_timeframe_v1``, ``key_levels_v1`` y ``sector_strength_v1``."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import pytest

from core.contracts import AssetClass, Bar, Direction, Horizon, Instrument, LookAheadError
from events.fear import VIX
from strategies.context import SectorStrengthStrategy, read_macro_context, relative_strength
from strategies.key_levels import KeyLevelsStrategy, find_levels, swing_pivots, volume_zones
from strategies.timeframes import (
    DAY,
    HOUR,
    WEEK,
    MultiTimeframeStrategy,
    build_frames,
    resample,
    timeframe_view,
    week_key,
)
from tests.helpers_strategies import T0, FakeReader, geometric, make_bars, stock

AAA = stock("AAA")


def etf(symbol: str) -> Instrument:
    return Instrument(symbol, AssetClass.ETF, exchange="ARCA")


def hourly(instrument: Instrument, closes: list[float]) -> list[Bar]:
    start = datetime(2025, 1, 6, 0, 0, tzinfo=UTC)
    bars, prev = [], closes[0]
    for i, c in enumerate(closes):
        ts = start + timedelta(hours=i)
        bars.append(Bar(instrument, ts, ts, prev, max(prev, c) * 1.001, min(prev, c) * 0.999, c, 100.0))
        prev = c
    return bars


# ----------------------------------------------------------------------------------------- multi_timeframe_v1


def test_mtf_id_horizon_and_validation() -> None:
    s = MultiTimeframeStrategy()
    assert (s.strategy_id, s.metadata.horizon) == ("multi_timeframe_v1", Horizon.MEDIUM)
    with pytest.raises(ValueError, match="desconocidos"):
        MultiTimeframeStrategy({"fast": 3})
    with pytest.raises(ValueError):
        MultiTimeframeStrategy({"fast_ma": 30})
    with pytest.raises(ValueError):
        MultiTimeframeStrategy({"min_frames": 1})


def test_frames_depend_on_the_base_step() -> None:
    daily = make_bars(AAA, geometric(100, 0.001, 60))
    assert set(build_frames(daily)) == {DAY, WEEK}
    assert set(build_frames(hourly(AAA, geometric(100, 0.0001, 100)))) == {HOUR, DAY, WEEK}
    assert build_frames(daily[:1]) == {}


def test_resample_keeps_ohlcv_and_never_earlier_availability() -> None:
    bars = make_bars(AAA, geometric(100, 0.01, 14))
    weeks = resample(bars, week_key)
    first_week = [b for b in bars if week_key(b) == week_key(bars[0])]
    assert weeks[0].open == first_week[0].open and weeks[0].close == first_week[-1].close
    assert weeks[0].high == max(b.high for b in first_week) and weeks[0].volume == 1_000.0 * len(first_week)
    assert weeks[0].available_at == first_week[-1].available_at


def test_all_timeframes_up_votes_long() -> None:
    bars = make_bars(AAA, geometric(100, 0.003, 200))
    sig = MultiTimeframeStrategy().on_bars(AAA, bars, bars[-1].available_at)
    assert sig.direction is Direction.LONG and sig.confidence == 0.5 and 0 < sig.strength <= 1
    assert "semana alcista" in sig.reason and "día alcista" in sig.reason


def test_all_timeframes_down_votes_short() -> None:
    bars = make_bars(AAA, geometric(100, -0.003, 200))
    assert MultiTimeframeStrategy().on_bars(AAA, bars, bars[-1].available_at).direction is Direction.SHORT


def test_three_timeframes_raise_confidence() -> None:
    bars = hourly(AAA, geometric(100, 0.0004, 24 * 7 * 25))  # 25 semanas de velas horarias
    view = timeframe_view(bars)
    assert [f.name for f in view.frames] == [WEEK, DAY, HOUR] and view.consensus is Direction.LONG
    sig = MultiTimeframeStrategy().on_bars(AAA, bars, bars[-1].available_at)
    assert (sig.direction, sig.confidence) == (Direction.LONG, 0.75)


def test_disagreement_is_flat() -> None:
    closes = geometric(100, 0.004, 150) + geometric(100 * 1.004**149, -0.012, 12)  # sube mucho y cae las últimas 12
    bars = make_bars(AAA, closes)
    sig = MultiTimeframeStrategy().on_bars(AAA, bars, bars[-1].available_at)
    assert sig.direction is Direction.FLAT and "no coinciden" in sig.reason


def test_lateral_frame_blocks_the_vote() -> None:
    bars = make_bars(AAA, [100.0] * 100)
    assert "lateral" in MultiTimeframeStrategy().on_bars(AAA, bars, bars[-1].available_at).reason


def test_missing_week_history_is_flat_with_two_frames_required() -> None:
    bars = make_bars(AAA, geometric(100, 0.003, 30))  # 30 días = ~5 semanas < 20
    sig = MultiTimeframeStrategy().on_bars(AAA, bars, bars[-1].available_at)
    assert sig.direction is Direction.FLAT and "pocos plazos" in sig.reason and "sin historia: semana" in sig.reason


def test_mtf_is_point_in_time() -> None:
    bars = make_bars(AAA, geometric(100, 0.003, 200))
    s = MultiTimeframeStrategy()
    with pytest.raises(LookAheadError):
        s.on_bars(AAA, bars, bars[-2].available_at)
    now = bars[149].available_at  # el mismo voto con o sin las velas futuras en la lista que se pasa
    assert s.on_bars(AAA, bars[:150], now) == s.on_bars(AAA, [b for b in bars if b.available_at <= now], now)


# ---------------------------------------------------------------------------------------------- key_levels_v1


def wave(n: int) -> list[float]:
    """Oscila entre ~100 y ~110 con periodo 20 (mínimos en i = 15 mod 20, máximos en i = 5 mod 20)."""
    return [105 + 5 * math.sin(2 * math.pi * i / 20) for i in range(n)]


def test_levels_find_support_and_resistance() -> None:
    bars = make_bars(AAA, wave(157))
    s = KeyLevelsStrategy()
    levels = s.levels(bars)
    assert any(lv.kind == "pivot" and 99 < lv.price < 101 and lv.touches >= 2 for lv in levels)
    assert any(lv.kind == "pivot" and 109 < lv.price < 111 and lv.touches >= 2 for lv in levels)


def test_pivots_are_confirmed_only_after_width_bars() -> None:
    bars = make_bars(AAA, [100, 101, 102, 103, 104, 103, 102, 101, 100])
    idx = [i for i, kind, _ in swing_pivots(bars, 3) if kind == "high"]
    assert idx == [4]
    assert (
        swing_pivots(bars[:-3], 3) == []
    )  # y la última vela nunca es pivote  # sin las 3 velas posteriores todavía no hay pivote


def test_long_near_support_with_stop_below() -> None:
    bars = make_bars(AAA, wave(157))  # último cierre ~100,2 y subiendo, justo sobre el soporte
    s = KeyLevelsStrategy()
    sig = s.on_bars(AAA, bars, bars[-1].available_at)
    assert sig.direction is Direction.LONG and sig.horizon is Horizon.SHORT
    level = min(s.levels(bars), key=lambda lv: abs(lv.price - 100))
    stop = s.stop_price(level, Direction.LONG, bars)
    assert stop < level.zone_low < bars[-1].close and f"stop sugerido {stop:.2f}" in sig.reason


def test_short_near_resistance_with_stop_above() -> None:
    bars = make_bars(AAA, wave(147))  # último cierre ~109,8 y bajando
    s = KeyLevelsStrategy()
    sig = s.on_bars(AAA, bars, bars[-1].available_at)
    assert sig.direction is Direction.SHORT
    level = max(s.levels(bars), key=lambda lv: lv.price)
    assert s.stop_price(level, Direction.SHORT, bars) > level.zone_high


def test_middle_of_the_range_or_no_bounce_is_flat() -> None:
    mid = make_bars(AAA, wave(152))  # ~105
    assert KeyLevelsStrategy().on_bars(AAA, mid, mid[-1].available_at).direction is Direction.FLAT
    falling = make_bars(AAA, wave(156))  # cerca del soporte pero todavía bajando
    assert KeyLevelsStrategy().on_bars(AAA, falling, falling[-1].available_at).direction is Direction.FLAT
    assert (
        KeyLevelsStrategy({"confirm_bounce": 0}).on_bars(AAA, falling, falling[-1].available_at).direction
        is Direction.LONG
    )


def test_flat_series_has_no_levels() -> None:
    bars = make_bars(AAA, [100.0] * 150)
    sig = KeyLevelsStrategy().on_bars(AAA, bars, bars[-1].available_at)
    assert sig.direction is Direction.FLAT


def test_volume_zone_detected_and_zero_volume_ignored() -> None:
    bars = make_bars(AAA, wave(120))
    heavy = [
        Bar(
            b.instrument,
            b.timestamp,
            b.available_at,
            b.open,
            b.high,
            b.low,
            b.close,
            50_000.0 if b.close < 101.5 else 100.0,
        )
        for b in bars
    ]
    zones = volume_zones(heavy, 24, 1.5)
    assert zones and all(z.kind == "volume" and z.price < 103 for z in zones[:1])
    flat_vol = [Bar(b.instrument, b.timestamp, b.available_at, b.open, b.high, b.low, b.close, 0.0) for b in bars]
    assert volume_zones(flat_vol, 24, 1.5) == []
    confirmed = find_levels(heavy, pivot_width=3, cluster_tol=1.0, min_touches=2, volume_bins=24, hvn_mult=1.5)
    assert any(lv.kind == "pivot" and lv.volume_confirmed for lv in confirmed)


def test_key_levels_validation_and_point_in_time() -> None:
    with pytest.raises(ValueError):
        KeyLevelsStrategy({"full_touches": 1})
    with pytest.raises(ValueError):
        KeyLevelsStrategy({"confirm_bounce": 2})
    bars = make_bars(AAA, wave(157))
    with pytest.raises(LookAheadError):
        KeyLevelsStrategy().on_bars(AAA, bars, bars[-2].available_at)


# ------------------------------------------------------------------------------------------ sector_strength_v1

XLE, XLF, XLK, SPY = etf("XLE"), etf("XLF"), etf("XLK"), etf("SPY")
N = 120


def sector_world(vix: list[float] | None = None, tlt: list[float] | None = None) -> tuple[FakeReader, list[Instrument]]:
    paths = {
        SPY: geometric(100, 0.001, N),
        XLE: geometric(100, 0.005, N),  # mucho más fuerte que SPY
        XLF: geometric(100, 0.001, N),  # igual que SPY
        XLK: geometric(100, -0.003, N),  # más débil
    }
    data = {i: make_bars(i, c) for i, c in paths.items()}
    end = T0 + timedelta(days=N - 1)  # el contexto termina el mismo día que los sectores
    vix_closes = vix or [17.0 - (i % 3) for i in range(300)]
    tlt_closes = tlt or [100.0] * 100
    data[VIX] = make_bars(VIX, vix_closes, end - timedelta(days=len(vix_closes) - 1))
    data[etf("TLT")] = make_bars(etf("TLT"), tlt_closes, end - timedelta(days=len(tlt_closes) - 1))
    return FakeReader(data), [XLE, XLF, XLK]


def vote(reader: FakeReader, universe: list[Instrument], inst: Instrument):  # type: ignore[no-untyped-def]
    s = SectorStrengthStrategy(reader, universe, {"full_sectors": 3})
    bars = reader.latest(inst, as_of=T0 + timedelta(days=N), count=N)
    return s.on_bars(inst, bars, bars[-1].available_at)


def test_sector_ranking_votes() -> None:
    reader, uni = sector_world()
    strong, mid, weak = (vote(reader, uni, i) for i in (XLE, XLF, XLK))
    assert strong.direction is Direction.LONG and strong.horizon is Horizon.MEDIUM and strong.strength > 0.5
    assert mid.direction is Direction.FLAT
    assert weak.direction is Direction.SHORT
    assert "puesto 1/3" in strong.reason and "VIX" in strong.reason


def test_non_sector_and_few_sectors_are_flat() -> None:
    reader, uni = sector_world()
    assert vote(reader, uni, SPY).direction is Direction.FLAT
    assert vote(reader, [XLE, XLF], XLE).direction is Direction.FLAT


def test_context_headwinds_lower_confidence() -> None:
    calm = vote(*sector_world(), XLE)
    hot_vix = [15.0] * 299 + [45.0]
    falling_tlt = geometric(100, -0.002, 100)  # -18 %: suben los tipos
    reader, uni = sector_world(vix=hot_vix, tlt=falling_tlt)
    hot = vote(reader, uni, XLE)
    assert hot.direction is Direction.LONG and hot.confidence < calm.confidence
    assert hot.confidence == pytest.approx(calm.confidence - 2 * 0.2)


def test_macro_context_missing_data_does_not_count() -> None:
    reader = FakeReader({})
    now = T0 + timedelta(days=400)
    ctx = read_macro_context(reader, now)
    assert ctx.headwinds == 0 and ctx.vix_percentile is None and "dólar sin datos" in ctx.describe()


def test_macro_dollar_rising_is_a_headwind() -> None:
    dxy = Instrument("DX-Y.NYB", AssetClass.INDEX)
    bars = make_bars(dxy, [100.0] * 49 + [104.0])
    ctx = read_macro_context(FakeReader({dxy: bars}), bars[-1].available_at, dollar=dxy)
    assert ctx.dollar_rising is True and ctx.headwinds == 1


def test_macro_and_sector_are_point_in_time() -> None:
    reader, uni = sector_world()
    leaky = FakeReader(reader._bars, leak_future=True)
    s = SectorStrengthStrategy(leaky, uni)
    bars = reader.latest(XLE, as_of=T0 + timedelta(days=80), count=80)
    with pytest.raises(LookAheadError):
        s.on_bars(XLE, bars, bars[-1].available_at)


def test_relative_strength_aligns_by_date() -> None:
    sector = make_bars(XLE, geometric(100, 0.01, 30))
    bench = make_bars(SPY, [100.0] * 30)
    rs = relative_strength(sector, bench, 10)
    assert rs == pytest.approx(sector[-1].close / sector[-11].close - 1)
    assert relative_strength(sector[:5], bench, 10) is None
