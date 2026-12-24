"""Sesiones de la bolsa de EE. UU. a partir de las velas (para las estrategias intradía y de saltos de apertura).

Solo con las velas recibidas (point-in-time): agrupa por día de Nueva York y se queda con las velas de la sesión
regular (cierre de la vela entre las 9:30 y las 16:00, hora de Nueva York, con su horario de verano). ``timestamp``
es el CIERRE de la vela (``core.contracts.Bar``). Con velas diarias, cada sesión tiene una sola vela.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from core.contracts import AssetClass, Bar, Instrument
from core.market_calendar import EARLY_CLOSE, UsMarketCalendar

NEW_YORK = ZoneInfo("America/New_York")
OPEN_TIME = time(9, 30)
CLOSE_TIME = time(16, 0)


def is_us_equity(instrument: Instrument) -> bool:
    """Acción o ETF que cotiza en dólares (las sesiones de aquí son las de Nueva York)."""
    return instrument.asset_class in (AssetClass.STOCK, AssetClass.ETF) and instrument.currency == "USD"


def local(moment: datetime) -> datetime:
    """``moment`` (UTC) en hora de Nueva York."""
    return moment.astimezone(NEW_YORK)


def minutes_since_open(moment: datetime) -> float:
    """Minutos desde la apertura de las 9:30 (hora de Nueva York) del mismo día; negativo antes de abrir."""
    t = local(moment)
    return (t.hour * 60 + t.minute + t.second / 60) - (OPEN_TIME.hour * 60 + OPEN_TIME.minute)


def minutes_cut(day: date) -> float:
    """Minutos que la sesión de ``day`` acaba antes de lo normal: 180 si cierra a las 13:00; si no, 0."""
    if not UsMarketCalendar().is_early_close(day):
        return 0.0
    return (CLOSE_TIME.hour - EARLY_CLOSE.hour) * 60.0 + CLOSE_TIME.minute - EARLY_CLOSE.minute


def is_intraday(bars: Sequence[Bar]) -> bool:
    """True si hay al menos dos velas del mismo día de Nueva York (velas de menos de un día)."""
    days = [local(b.timestamp).date() for b in bars[-50:]]
    return len(days) != len(set(days))


def sessions(bars: Sequence[Bar]) -> list[tuple[date, list[Bar]]]:
    """Velas agrupadas por sesión, en orden. Con velas intradía solo se quedan las de la sesión regular."""
    intraday = is_intraday(bars)
    out: list[tuple[date, list[Bar]]] = []
    for bar in bars:
        t = local(bar.timestamp)
        if intraday and not (OPEN_TIME < t.time() <= CLOSE_TIME):
            continue  # pre-apertura o después del cierre
        day = t.date()
        if out and out[-1][0] == day:
            out[-1][1].append(bar)
        else:
            out.append((day, [bar]))
    return out
