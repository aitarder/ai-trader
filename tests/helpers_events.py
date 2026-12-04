"""Ayudas para los tests de ``events/``: velas sintéticas del VIX fechadas igual que lo hace ``data/``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

from core.contracts import Bar, Instrument
from data.cleaning import clean, to_bars
from data.config import EXAMPLE_CONFIG, load_data_config
from data.sources.yahoo import DailyRow, daily_rows_to_raw
from data.store import BarStore, MemoryBackend, PointInTimeReader
from events.fear import VIX


def us_business_days(start: date, count: int, holidays: Sequence[date] = ()) -> list[date]:
    """``count`` días laborables (lunes a viernes) desde ``start``, saltando ``holidays``."""
    out: list[date] = []
    day = start
    while len(out) < count:
        if day.weekday() < 5 and day not in holidays:
            out.append(day)
        day += timedelta(days=1)
    return out


def vix_rows(days: Sequence[date], closes: Sequence[float]) -> list[DailyRow]:
    """Filas diarias como las de Yahoo (solo fecha). Volumen 0, como el ^VIX real."""
    assert len(days) == len(closes)
    return [(d, c, c, c, c, 0.0) for d, c in zip(days, closes, strict=True)]


def vix_bars(days: Sequence[date], closes: Sequence[float], instrument: Instrument = VIX) -> list[Bar]:
    """Velas del VIX pasando por la misma tubería que ``data.ingest`` con la config real de ``data/``.

    timestamp = cierre del mercado (16:00 Nueva York, con horario de verano) y available_at = + 60 min (índices).
    """
    config = load_data_config(EXAMPLE_CONFIG)  # el ejemplo: un config/data.yaml local no cambia los tests
    raw = daily_rows_to_raw(vix_rows(days, closes), config.sessions.close_for(instrument))
    cleaned, _ = clean(raw, retrieved_at=datetime(2100, 1, 1, tzinfo=UTC), max_abs_return=10.0)
    return to_bars(cleaned, instrument, config.delay_for(instrument.asset_class))


def reader_with(bars: Sequence[Bar]) -> PointInTimeReader:
    """Lector point-in-time real de ``data/`` sobre un almacén en memoria."""
    store = BarStore(MemoryBackend())
    store.write(bars)
    return PointInTimeReader(store)


class ListReader:
    """``BarReader`` falso que devuelve SIEMPRE las velas dadas, sin filtrar (simula un lector defectuoso)."""

    def __init__(self, bars: Sequence[Bar]) -> None:
        self._bars = list(bars)

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
        return self._bars[-count:]
