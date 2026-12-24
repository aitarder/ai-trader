"""Velas diarias de SPY y del VIX para el tipo de mercado: qué pasa cuando la descarga falla."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import Bar, Instrument
from data.config import EXAMPLE_CONFIG, load_data_config
from data.models import RawBar
from engine.market_type_feed import DailyContextReader
from events.regime import SPY
from tests.helpers_events import us_business_days
from tests.test_tools_estudio_regimen import daily, wave


class FlakySource:
    """Fuente que falla mientras ``down`` y cuenta las descargas."""

    name = "falsa"

    def __init__(self, bars: list[Bar], *, silent: bool = False) -> None:
        self.bars, self.calls, self.down = bars, 0, True
        self.silent = silent  # True: como yfinance, que traga el error y devuelve una tabla vacía

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> list[RawBar]:
        self.calls += 1
        if self.down and self.silent:
            return []
        if self.down:
            raise ConnectionError("sin red")
        return [RawBar(b.timestamp, b.open, b.high, b.low, b.close, b.volume) for b in self.bars]


@pytest.mark.parametrize("silent", [False, True])
def test_a_failed_download_is_retried_soon_and_a_good_one_is_not_repeated(tmp_path: Path, silent: bool) -> None:
    """Un corte de red de un minuto dejaba el tipo de mercado sin velas las 6 horas siguientes."""
    days = us_business_days(datetime(2026, 1, 2).date(), 30)
    source = FlakySource(daily(SPY, days, wave(30, 600, 0.001, 0.01, 10)), silent=silent)
    now = [datetime(2026, 3, 1, tzinfo=UTC)]
    config = load_data_config(EXAMPLE_CONFIG)
    feed = DailyContextReader(tmp_path, (SPY,), config, lambda spec, cfg: source, clock=lambda: now[0])
    assert feed.latest(SPY, as_of=now[0], count=500) == [] and source.calls == 1
    source.down = False
    now[0] += timedelta(minutes=5)
    assert feed.latest(SPY, as_of=now[0], count=500) == [] and source.calls == 1, "no se insiste en cada paso"
    now[0] += timedelta(minutes=10)
    assert len(feed.latest(SPY, as_of=now[0], count=500)) == 30 and source.calls == 2
    now[0] += timedelta(hours=5)
    feed.latest(SPY, as_of=now[0], count=500)
    assert source.calls == 2, "ya está al día: hasta dentro de 6 h no se vuelve a bajar"
    now[0] += timedelta(hours=1)
    feed.latest(SPY, as_of=now[0], count=500)
    assert source.calls == 3


def test_without_a_source_it_is_retried_too(tmp_path: Path) -> None:
    now = [datetime(2026, 3, 1, tzinfo=UTC)]
    tries: list[datetime] = []

    def factory(spec: str, cfg: object) -> FlakySource:
        tries.append(now[0])
        raise RuntimeError("falta yfinance")

    feed = DailyContextReader(tmp_path, (SPY,), load_data_config(EXAMPLE_CONFIG), factory, clock=lambda: now[0])
    for minutes in (0, 5, 15):
        now[0] = datetime(2026, 3, 1, tzinfo=UTC) + timedelta(minutes=minutes)
        assert feed.latest(SPY, as_of=now[0], count=5) == []
    assert len(tries) == 2
