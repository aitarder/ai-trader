"""Tests de ``earnings_v1`` (bloque C21) con fuentes falsas de eventos y precios."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from core.contracts import AssetClass, Bar, Direction, Horizon, Instrument, LookAheadError, MarketEvent, Signal
from core.interfaces import EventSource
from strategies.earnings import EarningsStrategy
from tests.helpers_strategies import FakeReader, make_bars, stock

AAA = stock("AAA")
SPY = Instrument("SPY", AssetClass.ETF, exchange="ARCA")
N = 80
R = 40  # índice de la vela de la publicación; la reacción termina en la vela 41


def prices(*, own: tuple[float, float], market: tuple[float, float] = (100.0, 100.0)) -> tuple[list[Bar], list[Bar]]:
    """Activo y SPY planos en 100; en las velas R y R+1 cierran en ``own`` / ``market``."""
    a, m = [100.0] * N, [100.0] * N
    for i in range(R, N):
        a[i], m[i] = (own[0], market[0]) if i == R else (own[1], market[1])
    return make_bars(AAA, a), make_bars(SPY, m)


def with_volume(bars: list[Bar], volumes: dict[int, float]) -> list[Bar]:
    return [replace(b, volume=volumes.get(i, b.volume)) for i, b in enumerate(bars)]


class FakeEvents:
    """``EventSource`` falso: el evento de la publicación está activo desde ``known`` hasta 2 días después."""

    def __init__(self, bars: Sequence[Bar], instrument: Instrument = AAA, *, leak: bool = False) -> None:
        release = bars[R].timestamp.astimezone(UTC).date()
        self.event = MarketEvent(
            event_id=f"resultados:{instrument.symbol}:{release.isoformat()}",
            detected_at=bars[R - 10].timestamp if not leak else bars[-1].timestamp,
            category="resultados",
            instruments=(instrument,),
            impact=0.6,
            expected_direction=Direction.FLAT,
            urgency=1.0,
            confidence=0.5,
            summary="resultados",
        )
        self.end = datetime.combine(release + timedelta(days=2), datetime.min.time(), tzinfo=UTC)
        self.leak = leak

    def events(self, *, as_of: datetime) -> Sequence[MarketEvent]:
        if self.leak or self.event.detected_at <= as_of < self.end:
            return [self.event]
        return []


def run(
    own: tuple[float, float],
    market: tuple[float, float] = (100.0, 100.0),
    *,
    volume: float = 3000.0,
    last: int = N - 1,
    instrument: Instrument = AAA,
    events: EventSource | None = None,
    params: dict[str, float] | None = None,
) -> Signal:
    abars, sbars = prices(own=own, market=market)
    abars = with_volume(abars, {R: volume})
    strat = EarningsStrategy(events or FakeEvents(abars), FakeReader({SPY: sbars}), SPY, params)
    used = abars[: last + 1]
    return strat.on_bars(AAA if instrument == AAA else instrument, used, used[-1].available_at)


def test_id_horizon_and_params() -> None:
    strat = EarningsStrategy(FakeEvents(make_bars(AAA, [1.0] * N)), FakeReader({}), SPY)
    assert (strat.strategy_id, strat.metadata.horizon) == ("earnings_v1", Horizon.SHORT)
    with pytest.raises(ValueError, match="desconocidos"):
        EarningsStrategy(FakeEvents(make_bars(AAA, [1.0] * N)), FakeReader({}), SPY, {"hold": 5})


def test_positive_reaction_with_volume_is_long() -> None:
    sig = run(own=(103.0, 104.0), last=R + 1)
    assert sig.direction is Direction.LONG
    assert sig.confidence == 0.5
    assert sig.strength == pytest.approx(0.5 + 0.5 * (0.04 - 0.02) / 0.06)
    assert "reacción +4.0%" in sig.reason


def test_negative_reaction_is_short() -> None:
    assert run(own=(97.0, 95.0), last=R + 5).direction is Direction.SHORT


def test_reaction_is_measured_against_benchmark() -> None:
    assert (
        run(own=(103.0, 104.0), market=(103.0, 104.0), last=R + 3).direction is Direction.FLAT
    )  # todo el mercado subió
    assert run(own=(103.0, 104.0), market=(98.0, 98.0), last=R + 3).direction is Direction.LONG  # y SPY cayó: aún más


def test_small_reaction_or_low_volume_is_flat() -> None:
    assert run(own=(100.5, 101.0), last=R + 3).direction is Direction.FLAT
    low = run(own=(103.0, 104.0), volume=1500.0, last=R + 3)
    assert low.direction is Direction.FLAT and "volumen" in low.reason


def test_not_voting_before_reaction_is_complete() -> None:
    sig = run(own=(103.0, 104.0), last=R)  # solo la vela de la publicación: aún falta la siguiente
    assert sig.direction is Direction.FLAT


def test_holds_hold_bars_then_exits_by_time() -> None:
    hold = 20
    end = R + 1
    assert run(own=(103.0, 104.0), last=end + hold - 1).direction is Direction.LONG
    assert run(own=(103.0, 104.0), last=end + hold).direction is Direction.FLAT


def test_custom_hold_bars() -> None:
    assert run(own=(103.0, 104.0), last=R + 1 + 6, params={"hold_bars": 5}).direction is Direction.FLAT
    assert run(own=(103.0, 104.0), last=R + 1 + 4, params={"hold_bars": 5}).direction is Direction.LONG


def test_no_event_or_other_stock_is_flat() -> None:
    abars, _ = prices(own=(103.0, 104.0))
    other = FakeEvents(abars, stock("BBB"))
    assert run(own=(103.0, 104.0), events=other).direction is Direction.FLAT


def test_non_stock_abstains() -> None:
    etf = Instrument("QQQ", AssetClass.ETF, exchange="NASDAQ")
    bars = make_bars(etf, [100.0] * N)
    strat = EarningsStrategy(FakeEvents(bars, etf), FakeReader({SPY: bars}), SPY)
    sig = strat.on_bars(etf, bars, bars[-1].available_at)
    assert sig.direction is Direction.FLAT and "no es una acción" in sig.reason


def test_missing_benchmark_bars_abstains() -> None:
    abars, _ = prices(own=(103.0, 104.0))
    abars = with_volume(abars, {R: 3000.0})
    strat = EarningsStrategy(FakeEvents(abars), FakeReader({}), SPY)
    sig = strat.on_bars(AAA, abars[: R + 3], abars[R + 2].available_at)
    assert sig.direction is Direction.FLAT and "SPY" in sig.reason


def test_event_from_the_future_raises_lookahead() -> None:
    abars, _ = prices(own=(103.0, 104.0))
    with pytest.raises(LookAheadError):
        run(own=(103.0, 104.0), events=FakeEvents(abars, leak=True), last=R + 3)


def test_leaky_benchmark_reader_raises_lookahead() -> None:
    abars, sbars = prices(own=(103.0, 104.0))
    abars = with_volume(abars, {R: 3000.0})
    strat = EarningsStrategy(FakeEvents(abars), FakeReader({SPY: sbars}, leak_future=True), SPY)
    with pytest.raises(LookAheadError):
        strat.on_bars(AAA, abars[: R + 3], abars[R + 2].available_at)
