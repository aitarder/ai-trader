"""Tests de limpieza, fechado point-in-time y conversión de formatos de las fuentes."""

from __future__ import annotations

import sys
import types
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Instrument
from data.cleaning import clean, to_bars
from data.config import EXAMPLE_CONFIG, load_data_config
from data.ingest import ingest
from data.models import RawBar
from data.sessions import SessionCalendar, SessionClose
from data.sources import CsvSource, YahooSource, ccxt_rows_to_raw, daily_rows_to_raw
from data.store import BarStore, MemoryBackend, PointInTimeReader
from tests.helpers_yahoo import Table

SPY = Instrument("SPY", AssetClass.ETF, exchange="ARCA")
T0 = datetime(2024, 1, 2, 21, 0, tzinfo=UTC)
NY_CLOSE = SessionClose("America/New_York", time(16, 0))


def raw(i: int, close: float = 100.0) -> RawBar:
    return RawBar(T0 + timedelta(days=i), close, close + 1, close - 1, close, 1_000)


# --- limpieza ---------------------------------------------------------------------------------------------------


def test_clean_drops_invalid_without_repairing() -> None:
    bad_ohlc = RawBar(T0, 100, 99, 98, 100, 10)  # high < close
    nan = RawBar(T0 + timedelta(days=1), float("nan"), 1, 1, 1, 1)
    kept, report = clean([bad_ohlc, nan, raw(2)], retrieved_at=T0 + timedelta(days=10), max_abs_return=0.4)
    assert kept == [raw(2)]
    assert report.dropped_invalid == 2
    assert len(report.invalid_examples) == 2


def test_clean_drops_unclosed_bar() -> None:
    """La vela cuyo cierre es posterior a la descarga aún se estaba formando: fuera."""
    kept, report = clean([raw(0), raw(1)], retrieved_at=T0 + timedelta(hours=1), max_abs_return=0.4)
    assert kept == [raw(0)]
    assert report.dropped_unclosed == 1


def test_clean_sorts_and_keeps_first_duplicate() -> None:
    revised = raw(1, close=101.0)
    kept, report = clean([raw(2), raw(1), revised], retrieved_at=T0 + timedelta(days=10), max_abs_return=0.4)
    assert [b.timestamp for b in kept] == [raw(1).timestamp, raw(2).timestamp]
    assert kept[0] == raw(1)  # se conserva la primera versión, no la revisada
    assert report.dropped_duplicates == 1
    assert report.conflicting_duplicates == 1


def test_clean_flags_suspicious_jump_but_keeps_it() -> None:
    kept, report = clean([raw(0, 100), raw(1, 50)], retrieved_at=T0 + timedelta(days=10), max_abs_return=0.4)
    assert len(kept) == 2
    assert report.suspicious_jumps == (raw(1).timestamp,)


def test_to_bars_sets_available_at_after_close() -> None:
    bars = to_bars([raw(0)], SPY, timedelta(minutes=60))
    assert bars[0].available_at == bars[0].timestamp + timedelta(minutes=60)
    with pytest.raises(ValueError):
        to_bars([raw(0)], SPY, timedelta(minutes=-1))


# --- sesiones y fuentes -----------------------------------------------------------------------------------------


def test_daily_bar_is_dated_at_real_market_close_with_dst() -> None:
    """Una vela diaria de Yahoo (solo fecha) se fecha al cierre real: 21:00 UTC en invierno, 20:00 en verano."""
    winter = daily_rows_to_raw([(date(2024, 1, 2), 1, 2, 1, 2, 5)], NY_CLOSE)[0]
    summer = daily_rows_to_raw([(date(2024, 7, 2), 1, 2, 1, 2, 5)], NY_CLOSE)[0]
    assert winter.timestamp == datetime(2024, 1, 2, 21, 0, tzinfo=UTC)
    assert summer.timestamp == datetime(2024, 7, 2, 20, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("prices", "stored"),  # apertura, máximo, mínimo y cierre
    [
        ((32.89, 33.84, 32.895, 33.69), (32.89, 33.84, 32.89, 33.69)),  # NKE: la apertura, por debajo del mínimo
        ((141.59, 140.79, 138.455, 138.5), (141.59, 141.59, 138.455, 138.5)),  # LDOS: por encima del máximo
        ((100.0, 101.0, 99.0, 98.9), (100.0, 101.0, 98.9, 98.9)),  # el cierre
        ((100.0, 101.0, 99.0, 100.5), (100.0, 101.0, 99.0, 100.5)),  # una normal no se toca
        ((103.0, 101.0, 99.0, 100.5), None),  # un 2 % fuera ya no es ese defecto
        ((0.0, 30.99, 30.94, 30.95), None),  # WBD, 5-10-2026: sin apertura
        ((float("nan"), 101.0, 99.0, 100.5), None),
    ],
)
def test_la_vela_de_hoy_de_yahoo_no_se_pierde_por_un_pelo(
    monkeypatch: pytest.MonkeyPatch,
    prices: tuple[float, float, float, float],
    stored: tuple[float, float, float, float] | None,
) -> None:
    """La misma tarde, Yahoo da alguna vela diaria con la apertura o el cierre algo fuera del rango. Se tiraba por
    incoherente, y ese valor se quedaba sin decidir ese día (NKE, 28-12-2026)."""
    at = datetime(2026, 12, 28, 5, 0, tzinfo=UTC)  # Yahoo fecha la vela a las 00:00 de Nueva York
    row = dict(zip(("Open", "High", "Low", "Close"), prices, strict=True)) | {"Volume": 1.9e7}

    class Ticker:
        def __init__(self, symbol: str) -> None:
            self.symbol = symbol

        def history(self, **_: object) -> Table:
            return Table([(at, row)])

    yahoo = types.ModuleType("yfinance")
    yahoo.__dict__["Ticker"] = Ticker
    monkeypatch.setitem(sys.modules, "yfinance", yahoo)
    config, store = load_data_config(EXAMPLE_CONFIG), BarStore(MemoryBackend())
    nke = Instrument("NKE", AssetClass.STOCK)
    now = datetime(2026, 12, 28, 22, 0, 20, tzinfo=UTC)
    report = ingest(YahooSource(config.sessions), nke, now - timedelta(days=5), now, store, config, retrieved_at=now)
    bars = [(b.open, b.high, b.low, b.close) for b in PointInTimeReader(store).latest(nke, as_of=now, count=5)]
    assert bars == ([] if stored is None else [stored])
    assert bool(report.cleaning.invalid_examples) is (stored is None), "lo que se tira queda contado con su motivo"


def test_calendar_uses_exchange_or_default() -> None:
    madrid = SessionClose("Europe/Madrid", time(17, 30))
    cal = SessionCalendar(default=NY_CLOSE, by_exchange={"BME": madrid})
    assert cal.close_for(Instrument("SAN", AssetClass.STOCK, "EUR", "BME")) is madrid
    assert cal.close_for(SPY) is NY_CLOSE


def test_ccxt_rows_are_dated_by_close_not_open() -> None:
    opened = datetime(2024, 1, 1, tzinfo=UTC)
    bar = ccxt_rows_to_raw([[opened.timestamp() * 1000, 1, 2, 0.5, 1.5, 10]], "1h")[0]
    assert bar.timestamp == opened + timedelta(hours=1)
    with pytest.raises(ValueError):
        ccxt_rows_to_raw([], "7m")


def test_csv_source_reads_range_and_rejects_naive_dates(tmp_path: Path) -> None:
    good = tmp_path / "spy.csv"
    good.write_text(
        "timestamp,open,high,low,close,volume\n"
        "2024-01-02T21:00:00+00:00,1,2,1,2,10\n"
        "2024-01-03T21:00:00+00:00,2,3,2,3,10\n",
        encoding="utf-8",
    )
    bars = CsvSource(good).fetch(SPY, T0, T0)
    assert [b.close for b in bars] == [2.0]

    naive = tmp_path / "naive.csv"
    naive.write_text("timestamp,open,high,low,close,volume\n2024-01-02T21:00:00,1,2,1,2,10\n", encoding="utf-8")
    with pytest.raises(ValueError, match="zona horaria"):
        CsvSource(naive).fetch(SPY, T0, T0)


def test_clean_settle_drops_bars_without_definitive_close() -> None:
    # Descarga 5 min después del cierre del día 1: con settle de 60 min esa vela aún es provisional.
    kept, report = clean(
        [raw(0), raw(1)], retrieved_at=T0 + timedelta(days=1, minutes=5), max_abs_return=0.4, settle=timedelta(hours=1)
    )
    assert [b.timestamp for b in kept] == [T0]
    assert report.dropped_unclosed == 1
    kept, _ = clean(
        [raw(0), raw(1)], retrieved_at=T0 + timedelta(days=1, hours=1), max_abs_return=0.4, settle=timedelta(hours=1)
    )
    assert len(kept) == 2  # justo en cierre + settle ya es definitiva
    with pytest.raises(ValueError, match="settle"):
        clean([raw(0)], retrieved_at=T0, max_abs_return=0.4, settle=timedelta(minutes=-1))
