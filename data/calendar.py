"""Calendario de sesiones de mercado (festivos, cierres anticipados, zona horaria)."""
from __future__ import annotations

from functools import lru_cache

import exchange_calendars as xcals
import pandas as pd


@lru_cache(maxsize=8)
def get_calendar(exchange: str = "XNYS") -> xcals.ExchangeCalendar:
    # Por defecto exchange_calendars solo cubre ~20 años: ampliamos para historia larga.
    return xcals.get_calendar(exchange, start="1990-01-01")


def sessions(start: str | pd.Timestamp, end: str | pd.Timestamp,
             exchange: str = "XNYS") -> pd.DatetimeIndex:
    """Sesiones de negociación (fechas sin zona) entre start y end, ambos incluidos."""
    cal = get_calendar(exchange)
    s = max(pd.Timestamp(start), cal.first_session)
    e = min(pd.Timestamp(end), cal.last_session)
    if s > e:
        return pd.DatetimeIndex([])
    idx = cal.sessions_in_range(s, e)
    return pd.DatetimeIndex(idx.tz_localize(None) if idx.tz is not None else idx)


def session_closes_utc(session_dates: pd.Series, exchange: str = "XNYS") -> pd.Series:
    """Instante UTC de cierre de cada sesión (respeta cierres anticipados y DST).

    Se usa como ``available_at``: una barra diaria no existe antes de su cierre.
    Fechas fuera del calendario reciben NaT (las marcará el control de calidad).
    """
    cal = get_calendar(exchange)
    closes = cal.schedule["close"]
    closes.index = pd.DatetimeIndex(closes.index).tz_localize(None)
    out = pd.to_datetime(session_dates).map(closes)
    return pd.to_datetime(out, utc=True)
