"""Tests de ``seasonality_v1`` (bloque C11): efecto cambio de mes."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from core.contracts import AssetClass, Bar, Direction, Horizon, Instrument, LookAheadError
from strategies.seasonality import SeasonalityStrategy, business_day_position

ETF = Instrument("SPY", AssetClass.ETF, exchange="NYSE")


def _vote(d: date, instrument: Instrument = ETF):  # type: ignore[no-untyped-def]
    ts = datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
    bars = [Bar(instrument, ts, ts, 100.0, 101.0, 99.0, 100.5, 1_000.0)]
    return SeasonalityStrategy().on_bars(instrument, bars, ts), bars


def test_metadata() -> None:
    s = SeasonalityStrategy()
    assert s.strategy_id == "seasonality_v1"
    assert s.metadata.horizon is Horizon.SHORT


@pytest.mark.parametrize(
    ("day", "long"),
    [
        (date(2025, 1, 29), False),  # miércoles: 3.º desde el final
        (date(2025, 1, 30), True),  # penúltimo día hábil
        (date(2025, 1, 31), True),  # último
        (date(2025, 2, 3), True),  # 1.º del mes siguiente
        (date(2025, 2, 4), True),  # 2.º
        (date(2025, 2, 5), False),  # 3.º: ya sale (cierre del tercer día = abstención)
        (date(2025, 2, 14), False),  # mitad de mes
    ],
)
def test_window(day: date, long: bool) -> None:
    sig, _ = _vote(day)
    assert sig.direction is (Direction.LONG if long else Direction.FLAT)
    if long:
        assert (sig.strength, sig.confidence) == (1.0, 0.5)


def test_month_ending_on_weekend_uses_last_weekdays() -> None:
    # 30 de noviembre de 2024 es sábado: último hábil = viernes 29, penúltimo = jueves 28.
    assert _vote(date(2024, 11, 28))[0].direction is Direction.LONG
    assert _vote(date(2024, 11, 29))[0].direction is Direction.LONG
    assert _vote(date(2024, 11, 27))[0].direction is Direction.FLAT
    assert _vote(date(2024, 12, 3))[0].direction is Direction.LONG  # 2.º hábil
    assert _vote(date(2024, 12, 4))[0].direction is Direction.FLAT  # 3.º: sale
    assert _vote(date(2024, 12, 2))[0].direction is Direction.LONG


def test_weekend_bar_is_flat() -> None:
    assert _vote(date(2025, 2, 1))[0].direction is Direction.FLAT


@pytest.mark.parametrize("cls", [AssetClass.CRYPTO, AssetClass.FOREX, AssetClass.STOCK])
def test_other_asset_classes_abstain(cls: AssetClass) -> None:
    sig, _ = _vote(date(2025, 1, 31), Instrument("X", cls))
    assert sig.direction is Direction.FLAT
    assert "abstención" in sig.reason


def test_index_is_eligible() -> None:
    sig, _ = _vote(date(2025, 1, 31), Instrument("SPX", AssetClass.INDEX))
    assert sig.direction is Direction.LONG


def test_business_day_position() -> None:
    assert business_day_position(date(2025, 1, 31)) == (23, 0)
    assert business_day_position(date(2025, 2, 3)) == (1, 19)


def test_future_bar_raises_lookahead() -> None:
    _, bars = _vote(date(2025, 1, 31))
    with pytest.raises(LookAheadError):
        SeasonalityStrategy().on_bars(ETF, bars, datetime(2025, 1, 30, tzinfo=UTC))


def test_params_validation() -> None:
    with pytest.raises(ValueError):
        SeasonalityStrategy({"days_before": 0})
    with pytest.raises(ValueError):
        SeasonalityStrategy({"typo": 1})
    assert _vote(date(2025, 1, 29))[0].direction is Direction.FLAT
