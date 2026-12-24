"""Vela "tardía" con calendario de sesiones (decisión #32, S18)."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from core.contracts import AssetClass, Bar, Direction, Instrument
from data.config import parse_data_config
from data.sessions import SessionCalendar, SessionClose
from engine.clock import GuardedReader
from engine.journal import MemoryJournal
from engine.runner import Engine, EngineConfig
from tests.helpers_engine import (
    FakeCosts,
    FakeDirector,
    FakeKillSwitch,
    FakeRisk,
    FakeSimBroker,
    ScriptedStrategy,
    memory_reader,
    stock,
)
from tests.helpers_risk import session_bars as intraday_bars

AAA = stock("AAA")
NY = SessionClose("America/New_York", time(16, 0), time(9, 30))
CALENDAR = SessionCalendar(default=NY)
MADRID = SessionClose("Europe/Madrid", time(17, 30), time(9, 0))


def utc(y: int, m: int, d: int, hh: int = 0, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=UTC)


def weekdays(first: date, n: int) -> list[date]:
    days: list[date] = []
    day = first
    while len(days) < n:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def session_bars(instrument: Instrument, first: date, n: int, session: SessionClose = NY) -> list[Bar]:
    """Velas diarias fechadas a la hora real de cierre de la sesión (como las deja ``data/``), una por día laborable."""
    bars = []
    for day in weekdays(first, n):
        ts = session.close_utc(day)
        bars.append(Bar(instrument, ts, ts + timedelta(hours=1), 100.0, 101.0, 99.0, 100.0, 1_000.0))
    return bars


def decide(
    bars: list[Bar],
    now: datetime,
    *,
    sessions: SessionCalendar | None,
    instrument: Instrument = AAA,
) -> MemoryJournal:
    """Un paso del motor en ``now``; la estrategia vota LONG sobre la última vela conocida en ``now``."""
    known = [b for b in bars if b.available_at <= now]
    reader = GuardedReader(memory_reader(bars))
    kill = FakeKillSwitch()
    journal = MemoryJournal()
    strategy = ScriptedStrategy("s1", {known[-1].timestamp: Direction.LONG})
    engine = Engine(
        reader=reader,
        universe=[instrument],
        strategies=[strategy],
        director=FakeDirector(reader),
        risk=FakeRisk(kill),
        broker=FakeSimBroker(reader, FakeCosts(), 10_000.0),
        journal=journal,
        kill_switch=kill,
        allocated_capital=10_000.0,
        mode="backtest",
        config=EngineConfig(lookback_bars=20),
        sessions=sessions,
    )
    engine.step(now)
    return journal


def late_notes(journal: MemoryJournal) -> list[str]:
    return [n.message for n in journal.notes if "demasiado tarde" in n.message]


WINTER = session_bars(AAA, date(2024, 1, 2), 30)  # martes 2 de enero en adelante; cierre 21:00 UTC
FRIDAY = utc(2024, 1, 5, 21)  # cierre del viernes 5 (EST)
MONDAY_OPEN = utc(2024, 1, 8, 14, 30)  # 09:30 en Nueva York


def test_friday_candle_is_valid_over_the_weekend_with_the_calendar() -> None:
    sunday = utc(2024, 1, 7, 21)
    assert decide(WINTER, sunday, sessions=CALENDAR).decisions
    # sin calendario, la regla por periodos la perdía (han pasado más de 24 h desde el cierre de la vela anterior)
    old = decide(WINTER, sunday, sessions=None)
    assert not old.decisions and late_notes(old)


def test_friday_candle_is_valid_until_the_monday_open_and_late_from_then() -> None:
    assert decide(WINTER, MONDAY_OPEN - timedelta(minutes=1), sessions=CALENDAR).decisions
    journal = decide(WINTER, MONDAY_OPEN, sessions=CALENDAR)
    assert not journal.decisions
    (note,) = late_notes(journal)
    assert "la siguiente sesión abrió el 2024-01-08T14:30:00+00:00" in note


def test_midweek_candle_is_late_when_the_next_day_opens() -> None:
    tuesday_close = utc(2024, 1, 2, 21)
    assert tuesday_close in {b.timestamp for b in WINTER}
    wednesday_open = utc(2024, 1, 3, 14, 30)
    assert decide(WINTER, wednesday_open - timedelta(minutes=1), sessions=CALENDAR).decisions
    assert not decide(WINTER, wednesday_open, sessions=CALENDAR).decisions


def test_monday_candle_is_late_on_tuesday_even_though_the_previous_candle_was_three_days_away() -> None:
    """La regla por periodos usaba el hueco con la vela anterior (viernes → lunes = 3 días) y dejaba pasar una vela
    del lunes publicada el martes tras la apertura."""
    tuesday_after_open = utc(2024, 1, 9, 15, 0)  # la vela del lunes cerró el 8 a las 21:00
    assert not decide(WINTER, tuesday_after_open, sessions=CALENDAR).decisions
    assert decide(WINTER, tuesday_after_open, sessions=None).decisions  # el defecto que se corrige


def test_daylight_saving_time_moves_the_open() -> None:
    summer = session_bars(AAA, date(2024, 7, 1), 20)  # EDT: cierre 20:00 UTC, apertura 13:30 UTC
    open_monday = utc(2024, 7, 8, 13, 30)
    assert decide(summer, open_monday - timedelta(minutes=1), sessions=CALENDAR).decisions
    assert not decide(summer, open_monday, sessions=CALENDAR).decisions


def test_each_market_uses_its_own_open() -> None:
    madrid = Instrument("SAN", AssetClass.STOCK, exchange="BME")
    calendar = SessionCalendar(default=NY, by_exchange={"BME": MADRID})
    bars = session_bars(madrid, date(2024, 1, 2), 20, MADRID)  # cierre 16:30 UTC; el lunes abre 08:00 UTC
    open_monday = utc(2024, 1, 8, 8, 0)
    assert decide(bars, open_monday - timedelta(minutes=1), sessions=calendar, instrument=madrid).decisions
    assert not decide(bars, open_monday, sessions=calendar, instrument=madrid).decisions


def test_candle_not_dated_at_the_session_close_keeps_the_period_rule() -> None:
    odd = [
        Bar(AAA, b.timestamp + timedelta(hours=1), b.available_at + timedelta(hours=1), 100, 101, 99, 100, 1_000.0)
        for b in session_bars(AAA, date(2024, 1, 2), 30)
    ]  # 22:00 UTC: no es el cierre de la sesión
    sunday = utc(2024, 1, 7, 22)
    journal = decide(odd, sunday, sessions=CALENDAR)
    assert not journal.decisions and "otro periodo entero" in late_notes(journal)[0]


def test_market_without_open_time_keeps_the_period_rule() -> None:
    no_open = SessionCalendar(default=SessionClose("America/New_York", time(16, 0)))
    assert not decide(WINTER, utc(2024, 1, 7, 21), sessions=no_open).decisions


def test_crypto_keeps_the_period_rule_even_with_a_calendar() -> None:
    btc = Instrument("BTC/USD", AssetClass.CRYPTO, "USD")
    start = utc(2024, 1, 1)
    bars = [Bar(btc, start + timedelta(days=i), start + timedelta(days=i, hours=1), 1, 2, 1, 1, 1.0) for i in range(30)]
    bars = bars[:11]  # la última vela conocida es la 10
    ts = bars[10].timestamp
    assert decide(bars, ts + timedelta(hours=2), sessions=CALENDAR, instrument=btc).decisions
    late = decide(bars, ts + timedelta(days=1, hours=2), sessions=CALENDAR, instrument=btc)
    assert not late.decisions and late_notes(late)


def test_the_first_intraday_candle_of_the_day_also_gets_old() -> None:
    """La vela anterior es de la víspera (18 h): con ese hueco, la primera vela servía para decidir horas después."""
    half_hour = timedelta(minutes=30)
    first = utc(2024, 1, 9, 15, 0)  # martes: cierra la primera vela de 30 min (10:00 en Nueva York)
    bars = intraday_bars(AAA, [100.0] * 5, half_hour, first)
    assert decide(bars, first + timedelta(minutes=29), sessions=CALENDAR).decisions
    stale = decide(bars, first + timedelta(hours=3), sessions=CALENDAR)  # sin velas nuevas: el proveedor, atascado
    assert not stale.decisions and "otro periodo entero" in late_notes(stale)[0]


# --------------------------------------------------------------------------------------- data/sessions.py


def test_open_utc_and_next_open_skip_the_weekend() -> None:
    assert NY.open_utc(date(2024, 1, 8)) == MONDAY_OPEN
    assert NY.next_open_after(FRIDAY) == MONDAY_OPEN
    assert NY.next_open_after(utc(2024, 1, 2, 21)) == utc(2024, 1, 3, 14, 30)


def test_is_session_close() -> None:
    assert NY.is_session_close(FRIDAY) and not NY.is_session_close(FRIDAY + timedelta(minutes=1))
    assert NY.is_session_close(utc(2024, 7, 5, 20)) and not NY.is_session_close(utc(2024, 7, 5, 21))


def test_open_time_is_optional_and_validated() -> None:
    assert SessionClose("America/New_York", time(16, 0)).open_time is None
    with pytest.raises(ValueError, match="no tiene hora de apertura"):
        SessionClose("America/New_York", time(16, 0)).open_utc(date(2024, 1, 8))
    with pytest.raises(ValueError, match="anterior al cierre"):
        SessionClose("America/New_York", time(9, 30), time(16, 0))


def test_config_reads_the_optional_open() -> None:
    from core.config import load_config

    config = parse_data_config(load_config("data"))
    nyse = config.sessions.by_exchange["NYSE"]
    assert (nyse.close_time, nyse.open_time) == (time(16, 0), time(9, 30))
    raw = dict(load_config("data"))
    raw["session_close"] = {"default": {"timezone": "America/New_York", "time": "16:00"}}
    assert parse_data_config(raw).sessions.default.open_time is None
