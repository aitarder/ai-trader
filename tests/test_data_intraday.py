"""C23: velas de 1 h de bolsa: rejilla, point-in-time, fuentes (Yahoo e IBKR falsos) y ingesta."""

from __future__ import annotations

import sys
import types
from collections.abc import Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

import pytest

from core.contracts import AssetClass, Instrument, LookAheadError
from data.config import EXAMPLE_CONFIG, load_data_config, parse_data_config
from data.ingest import build_source, ingest
from data.intraday import BarRow, check_timeframe, rows_to_raw, to_intraday_bars
from data.models import DataSourceUnavailableError, RawBar
from data.sessions import SessionClose
from data.sources import IbkrHistorySource, YahooSource
from data.store import BarStore, MemoryBackend, PointInTimeReader

SPY = Instrument("SPY", AssetClass.ETF, exchange="ARCA")
NY = SessionClose("America/New_York", time(16, 0), time(9, 30))
MADRID = SessionClose("Europe/Madrid", time(17, 30), time(9, 0))
MON = date(2024, 1, 8)  # lunes de invierno: Nueva York = UTC-5
CONFIG = load_data_config(EXAMPLE_CONFIG)


def ny(day: date, hour: int, minute: int) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=UTC) + timedelta(hours=5)


def day_rows(day: date, price: float = 100.0) -> list[BarRow]:
    """Una sesión completa de NY fechada por inicio (como Yahoo/IBKR): 09:30, 10:30... 15:30 = 7 velas."""
    return [
        (start, price + i, price + i + 1, price + i - 1, price + i, 1000.0)
        for i, (start, _) in enumerate(NY.hour_bars(day))
    ]


# --- rejilla de sesión -----------------------------------------------------------------------------------------


def test_us_session_has_seven_bars_last_one_is_half_hour() -> None:
    bars = NY.hour_bars(MON)
    assert len(bars) == 7
    assert bars[0] == (ny(MON, 9, 30), ny(MON, 10, 30))
    assert bars[-1] == (ny(MON, 15, 30), ny(MON, 16, 0))  # cierra con la sesión, no una hora entera


def test_madrid_session_grid() -> None:
    bars = MADRID.hour_bars(MON)
    assert len(bars) == 9  # 09:00 ... 17:00; la última (17:00-17:30) es media hora
    assert bars[0][0] == datetime(2024, 1, 8, 8, 0, tzinfo=UTC)
    assert bars[-1][1] == datetime(2024, 1, 8, 16, 30, tzinfo=UTC)


def test_weekend_has_no_bars_and_summer_time_shifts_utc() -> None:
    assert NY.hour_bars(date(2024, 1, 6)) == []
    summer = NY.hour_bars(date(2024, 7, 8))
    assert summer[0][0] == datetime(2024, 7, 8, 13, 30, tzinfo=UTC)  # UTC-4 en verano


def test_hour_bar_close_only_for_session_grid() -> None:
    assert NY.hour_bar_close(ny(MON, 9, 30)) == ny(MON, 10, 30)
    assert NY.hour_bar_close(ny(MON, 15, 30)) == ny(MON, 16, 0)
    assert NY.hour_bar_close(ny(MON, 8, 30)) is None  # pre-apertura
    assert NY.hour_bar_close(ny(MON, 16, 0)) is None  # after-hours
    assert NY.hour_bar_close(ny(MON, 10, 0)) is None  # desalineada


def test_hour_bars_need_open_time() -> None:
    with pytest.raises(ValueError, match="apertura"):
        SessionClose("America/New_York", time(16, 0)).hour_bars(MON)


# --- conversión ------------------------------------------------------------------------------------------------


def test_rows_to_raw_dates_by_close_and_drops_out_of_session() -> None:
    rows = [*day_rows(MON), (ny(MON, 8, 30), 1.0, 2.0, 1.0, 1.5, 5.0), (ny(MON, 16, 0), 1.0, 2.0, 1.0, 1.5, 5.0)]
    raw, dropped = rows_to_raw(rows, NY)
    assert len(raw) == 7 and dropped == 2
    assert raw[0].timestamp == ny(MON, 10, 30)  # fechada por su CIERRE, no por su apertura


def test_rows_without_timezone_are_rejected() -> None:
    with pytest.raises(ValueError, match="zona horaria"):
        rows_to_raw([(datetime(2024, 1, 8, 9, 30), 1, 2, 1, 1.5, 5)], NY)


def test_available_at_is_close_plus_margin_and_last_bar_uses_daily_delay() -> None:
    raw, _ = rows_to_raw(day_rows(MON), NY)
    bars = to_intraday_bars(raw, SPY, NY, timedelta(minutes=5), timedelta(minutes=60))
    assert bars[0].available_at == ny(MON, 10, 35)
    assert bars[-1].timestamp == ny(MON, 16, 0)
    assert bars[-1].available_at == ny(MON, 17, 0)  # la subasta de cierre tarda: retraso diario
    assert all(b.available_at > b.timestamp for b in bars)


def test_check_timeframe() -> None:
    check_timeframe("1h")
    with pytest.raises(ValueError, match="15m"):
        check_timeframe("15m")


def test_config_margin_default_and_validation() -> None:
    assert CONFIG.intraday_margin == timedelta(minutes=5)
    import yaml

    raw: dict[str, Any] = yaml.safe_load(EXAMPLE_CONFIG.read_text(encoding="utf-8"))
    raw["intraday"] = {"availability_margin_minutes": 10}
    assert parse_data_config(raw).intraday_margin == timedelta(minutes=10)
    raw["intraday"] = {"availability_margin_minutes": -1}
    with pytest.raises(ValueError, match="negativo"):
        parse_data_config(raw)
    del raw["intraday"]  # la sección es opcional (configs antiguas)
    assert parse_data_config(raw).intraday_margin == timedelta(minutes=5)


# --- fuentes ---------------------------------------------------------------------------------------------------


def test_build_source_specs() -> None:
    assert isinstance(build_source("yahoo", CONFIG), YahooSource)
    assert build_source("yahoo", CONFIG).session_timeframe is None  # type: ignore[attr-defined]
    assert build_source("yahoo:1h", CONFIG).session_timeframe == "1h"  # type: ignore[attr-defined]
    assert isinstance(build_source("ibkr:1h", CONFIG), IbkrHistorySource)
    assert isinstance(build_source("ibkr", CONFIG), IbkrHistorySource)
    with pytest.raises(ValueError, match="15m"):
        build_source("yahoo:15m", CONFIG)
    with pytest.raises(ValueError, match="no reconocida"):
        build_source("bloomberg", CONFIG)


class _FakeFrame:
    def __init__(self, rows: Sequence[BarRow]) -> None:
        self._rows = rows

    def iterrows(self) -> Any:
        for start, o, h, low, c, v in self._rows:
            yield start.astimezone(UTC), {"Open": o, "High": h, "Low": low, "Close": c, "Volume": v}


def _fake_yfinance(rows: Sequence[BarRow], calls: list[dict[str, Any]]) -> types.ModuleType:
    mod = types.ModuleType("yfinance")

    class Ticker:
        def __init__(self, symbol: str) -> None:
            self.symbol = symbol

        def history(self, **kw: Any) -> _FakeFrame:
            calls.append(kw)
            return _FakeFrame(rows)

    mod.Ticker = Ticker  # type: ignore[attr-defined]
    return mod


def test_yahoo_hourly_converts_filters_and_clamps_730_days(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    rows = [*day_rows(MON), (ny(MON, 8, 30), 1.0, 2.0, 1.0, 1.5, 5.0)]
    monkeypatch.setitem(sys.modules, "yfinance", _fake_yfinance(rows, calls))
    now = datetime(2024, 1, 10, 12, tzinfo=UTC)
    source = YahooSource(CONFIG.sessions, "1h", now=now)
    start = datetime(2015, 1, 1, tzinfo=UTC)
    bars = source.fetch(SPY, start, now)
    assert len(bars) == 7 and source.dropped_off_session == 1
    assert bars[0].timestamp == ny(MON, 10, 30)
    assert calls[0]["interval"] == "1h"
    assert calls[0]["start"] >= (now - timedelta(days=730)).date()  # recortado al límite de Yahoo


def test_yahoo_hourly_without_yfinance(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "yfinance", None)
    with pytest.raises(DataSourceUnavailableError, match="yfinance"):
        YahooSource(CONFIG.sessions, "1h").fetch(SPY, MON_START, MON_START + timedelta(days=1))


MON_START = datetime(2024, 1, 8, tzinfo=UTC)


class FakeHistory:
    """Cliente de IBKR falso: tiene sesiones de lunes a viernes; devuelve tramos hacia atrás desde ``end``."""

    def __init__(self, days: list[date]) -> None:
        self.rows = [r for d in days for r in day_rows(d)]
        self.calls: list[tuple[datetime, str, str]] = []

    def history(self, instrument: Instrument, end: datetime, duration: str, bar_size: str) -> Sequence[BarRow]:
        self.calls.append((end, duration, bar_size))
        window = [r for r in self.rows if end - timedelta(days=2) <= r[0] < end]  # "tramo" de 2 días para la prueba
        return window


def test_ibkr_history_pages_backwards_without_network() -> None:
    days = [date(2024, 1, 8), date(2024, 1, 9), date(2024, 1, 10), date(2024, 1, 11)]
    client = FakeHistory(days)
    pauses: list[float] = []
    source = IbkrHistorySource(CONFIG.sessions, client=client, pause_s=2.0, sleep=pauses.append)
    start = datetime(2024, 1, 8, tzinfo=UTC)
    end = datetime(2024, 1, 11, 23, tzinfo=UTC)
    bars = source.fetch(SPY, start, end)
    assert len(bars) == 28  # 4 sesiones x 7 velas, sin duplicados ni huecos
    assert len({b.timestamp for b in bars}) == 28
    assert len(client.calls) >= 2 and all(c[2] == "1 hour" for c in client.calls)
    assert pauses and all(p == 2.0 for p in pauses)  # pausa entre peticiones (pacing de IBKR)


def test_ibkr_rejects_naive_dates_and_stops_without_progress() -> None:
    naive: list[BarRow] = [(datetime(2024, 1, 8, 9, 30), 1, 2, 1, 1.5, 5)]

    class Naive:
        def history(self, instrument: Instrument, end: datetime, duration: str, bar_size: str) -> Sequence[BarRow]:
            return naive

    with pytest.raises(DataSourceUnavailableError, match="zona horaria"):
        IbkrHistorySource(CONFIG.sessions, client=Naive(), sleep=lambda s: None).fetch(SPY, MON_START, MON_START)

    rows = day_rows(MON)

    class Stuck:
        calls = 0

        def history(self, instrument: Instrument, end: datetime, duration: str, bar_size: str) -> Sequence[BarRow]:
            Stuck.calls += 1
            return rows  # siempre lo mismo: no hay que dar vueltas sin fin

    IbkrHistorySource(CONFIG.sessions, client=Stuck(), sleep=lambda s: None).fetch(
        SPY, datetime(2023, 1, 1, tzinfo=UTC), datetime(2024, 1, 9, tzinfo=UTC)
    )
    assert Stuck.calls <= 2


# --- ingesta de punta a punta ----------------------------------------------------------------------------------


class FakeSource:
    name = "fake-1h"
    session_timeframe = "1h"
    dropped_off_session = 3

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
        raw, _ = rows_to_raw(day_rows(MON), NY)
        return raw


def test_ingest_is_point_in_time_per_hour() -> None:
    store = BarStore(MemoryBackend())
    retrieved = ny(MON, 12, 0)
    report = ingest(FakeSource(), SPY, MON_START, MON_START + timedelta(days=1), store, CONFIG, retrieved_at=retrieved)
    # a las 12:00 NY han cerrado las velas de 10:30 y 11:30; la de 12:30 aún no
    assert report.write.added == 2
    assert report.cleaning.dropped_unclosed == 4  # 12:30, 13:30, 14:30, 15:30; la última del día la quita `settled`
    assert report.off_session_dropped == 3 and "fuera de la sesión" in report.summary()

    reader = PointInTimeReader(store)
    assert len(reader.latest(SPY, as_of=ny(MON, 11, 34), count=10)) == 1  # la de 11:30 aún no (cierra 11:30 + 5 min)
    assert len(reader.latest(SPY, as_of=ny(MON, 11, 36), count=10)) == 2
    with pytest.raises(LookAheadError):
        reader.bars(SPY, ny(MON, 9, 0), ny(MON, 12, 0), as_of=ny(MON, 10, 0))


def test_ingest_last_bar_of_day_waits_for_closing_auction() -> None:
    store = BarStore(MemoryBackend())
    # descargada 10 min después del cierre: la vela 15:30-16:00 aún no es definitiva (retraso diario de 60 min)
    ingest(FakeSource(), SPY, MON_START, MON_START + timedelta(days=1), store, CONFIG, retrieved_at=ny(MON, 16, 10))
    reader = PointInTimeReader(store)
    assert len(reader.latest(SPY, as_of=ny(MON, 23, 0), count=10)) == 6
    ingest(FakeSource(), SPY, MON_START, MON_START + timedelta(days=1), store, CONFIG, retrieved_at=ny(MON, 17, 5))
    last = reader.latest(SPY, as_of=ny(MON, 23, 0), count=10)[-1]
    assert last.timestamp == ny(MON, 16, 0) and last.available_at == ny(MON, 17, 0)
    assert len(reader.latest(SPY, as_of=ny(MON, 16, 30), count=10)) == 6  # a las 16:30 aún no se conoce
