"""Tests de la configuración y de la tubería de ingesta completa (fuente → limpieza → almacén → lector)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from core.contracts import AssetClass, Bar, Instrument, LookAheadError
from data.config import EXAMPLE_CONFIG, load_data_config, parse_data_config
from data.ingest import build_source, ingest
from data.models import RawBar
from data.sources import CcxtSource, CsvSource, YahooSource
from data.store import BarStore, MemoryBackend, PointInTimeReader
from strategies.base_strategy import BaseStrategy

SPY = Instrument("SPY", AssetClass.ETF, exchange="ARCA")
T0 = datetime(2024, 1, 2, 21, 0, tzinfo=UTC)


class FakeSource:
    """Fuente falsa: 5 velas cerradas + 1 aún abierta + 1 defectuosa."""

    name = "fake"

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
        bars = [RawBar(T0 + timedelta(days=i), 100 + i, 101 + i, 99 + i, 100 + i, 10) for i in range(6)]
        bars.append(RawBar(T0 + timedelta(days=2, hours=1), -1, 1, 1, 1, 1))
        return bars


def test_example_config_loads() -> None:
    config = load_data_config(EXAMPLE_CONFIG)
    assert config.delay_for(AssetClass.ETF) == timedelta(minutes=60)
    assert config.sessions.close_for(Instrument("SAN", AssetClass.STOCK, "EUR", "BME")).timezone == "Europe/Madrid"
    assert config.split.train_start.tzinfo is not None


def test_config_rejects_missing_asset_delay() -> None:
    import yaml

    raw: dict[str, Any] = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    del raw["availability_delay_minutes"]["crypto"]
    with pytest.raises(ValueError, match="crypto"):
        parse_data_config(raw)


def test_ingest_end_to_end_is_point_in_time() -> None:
    config = load_data_config(EXAMPLE_CONFIG)
    store = BarStore(MemoryBackend())
    retrieved_at = T0 + timedelta(days=4, hours=12)  # la vela del día 5 aún no ha cerrado
    report = ingest(FakeSource(), SPY, T0, T0 + timedelta(days=10), store, config, retrieved_at=retrieved_at)

    assert report.cleaning.kept == 5
    assert report.cleaning.dropped_unclosed == 1
    assert report.cleaning.dropped_invalid == 1
    assert report.write.added == 5
    assert "SPY" in report.summary()

    reader = PointInTimeReader(store)
    now = T0 + timedelta(days=2, minutes=30)  # vela del día 2 cerrada hace 30 min, pero el retraso es 60
    known = reader.latest(SPY, as_of=now, count=100)
    assert [b.close for b in known] == [100, 101]
    with pytest.raises(LookAheadError):
        reader.bars(SPY, T0, T0 + timedelta(days=3), as_of=now)

    # Repetir la ingesta no duplica nada
    again = ingest(FakeSource(), SPY, T0, T0 + timedelta(days=10), store, config, retrieved_at=retrieved_at)
    assert (again.write.added, again.write.unchanged) == (0, 5)


def test_reader_output_feeds_strategies_without_lookahead() -> None:
    """Lo que devuelve el lector se puede pasar tal cual a ``BaseStrategy.on_bars`` sin error de look-ahead."""
    from core.contracts import Direction, Horizon, Signal
    from strategies.base_strategy import StrategyMetadata

    class Echo(BaseStrategy):
        def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
            return Signal(self.strategy_id, instrument, now, Direction.FLAT, 0, 0, Horizon.SHORT, "eco")

    config = load_data_config(EXAMPLE_CONFIG)
    store = BarStore(MemoryBackend())
    ingest(FakeSource(), SPY, T0, T0 + timedelta(days=10), store, config, retrieved_at=T0 + timedelta(days=30))
    now = T0 + timedelta(days=3)
    bars = PointInTimeReader(store).latest(SPY, as_of=now, count=50)
    signal = Echo(StrategyMetadata("echo", "test", Horizon.SHORT, "eco")).on_bars(SPY, bars, now)
    assert signal.reason == "eco"


def test_build_source_parses_specs() -> None:
    config = load_data_config(EXAMPLE_CONFIG)
    assert isinstance(build_source("yahoo", config), YahooSource)
    assert isinstance(build_source("ccxt:kraken:1h", config), CcxtSource)
    assert isinstance(build_source("csv:x.csv", config), CsvSource)
    with pytest.raises(ValueError):
        build_source("bloomberg", config)


def test_ingest_does_not_store_a_provisional_close() -> None:
    """VIX: se fecha a las 16:00 NY pero el cierre oficial es a las 16:15. Una descarga a las 16:05 trae un valor
    provisional; si se guardara, el almacén (solo añadir) nunca lo corregiría. Se espera al available_at."""
    vix = Instrument("^VIX", AssetClass.INDEX)
    close_ts = datetime(2026, 1, 15, 21, 0, tzinfo=UTC)  # 16:00 EST
    provisional = 30.0
    final = 32.5

    class VixSource:
        name = "fake"

        def __init__(self, last_close: float) -> None:
            self.last_close = last_close

        def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
            prev = RawBar(close_ts - timedelta(days=1), 20, 20, 20, 20, 0)
            c = self.last_close
            return [prev, RawBar(close_ts, c, c, c, c, 0)]

    config = load_data_config(EXAMPLE_CONFIG)
    store = BarStore(MemoryBackend())
    early = ingest(
        VixSource(provisional),
        vix,
        close_ts - timedelta(days=2),
        close_ts,
        store,
        config,
        retrieved_at=close_ts + timedelta(minutes=5),
    )
    assert early.cleaning.dropped_unclosed == 1 and early.write.added == 1
    later = ingest(
        VixSource(final),
        vix,
        close_ts - timedelta(days=2),
        close_ts,
        store,
        config,
        retrieved_at=close_ts + config.delay_for(AssetClass.INDEX),
    )
    assert later.write.added == 1 and later.write.conflicts == 0
    bars = PointInTimeReader(store).latest(vix, as_of=close_ts + timedelta(days=1), count=5)
    assert [b.close for b in bars] == [20, final]
