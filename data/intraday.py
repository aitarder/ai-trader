"""Velas intradía de acciones y ETF (1 h, 30 min y 15 min), point-in-time (bloque C23; 15/30 min: decisión #47).

Reglas (y su porqué):
- Una vela intradía solo existe DENTRO de la sesión del mercado (``SessionClose.hour_bars``): la pre-apertura y el
  after-hours que traen algunos proveedores se descartan, porque no se pueden operar igual ni tienen el mismo
  volumen y el backtest los trataría como velas normales.
- ``timestamp`` = cierre de la vela (los proveedores fechan por APERTURA: se convierte aquí, nunca después).
- ``available_at`` = cierre + margen (``intraday.availability_margin_minutes``). La última vela del día cierra con la
  subasta de cierre: su valor puede ser provisional unos minutos, así que usa el retraso diario del activo.
- Una vela cuyo inicio no coincide con la rejilla de la sesión (p. ej. un proveedor con otra alineación) se
  descarta y se cuenta: mejor perder velas que fecharlas mal.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta

from core.contracts import Bar, Instrument
from data.models import RawBar
from data.sessions import SessionClose

BarRow = tuple[datetime, float, float, float, float, float]  # inicio (con zona), open, high, low, close, volume

SESSION_TIMEFRAMES: dict[str, timedelta] = {
    "15m": timedelta(minutes=15),
    "30m": timedelta(minutes=30),
    "1h": timedelta(hours=1),
}


def check_timeframe(timeframe: str) -> None:
    """Falla pronto si el marco temporal no es uno de los de bolsa soportados (``15m``, ``30m`` o ``1h``)."""
    if timeframe not in SESSION_TIMEFRAMES:
        raise ValueError(
            f"marco temporal de bolsa no soportado: {timeframe!r} (usa uno de {sorted(SESSION_TIMEFRAMES)})"
        )


def rows_to_raw(rows: Iterable[BarRow], session: SessionClose, timeframe: str = "1h") -> tuple[list[RawBar], int]:
    """Convierte filas fechadas por su INICIO en velas fechadas por su cierre, solo las de la sesión.

    Devuelve ``(velas, descartadas)``; ``descartadas`` cuenta las que caen fuera de la sesión o de la rejilla del marco.
    """
    check_timeframe(timeframe)
    step = SESSION_TIMEFRAMES[timeframe]
    out: list[RawBar] = []
    dropped = 0
    for start, o, h, low, c, v in rows:
        if start.tzinfo is None:
            raise ValueError("las velas intradía deben traer zona horaria")
        close = session.hour_bar_close(start, step)
        if close is None:
            dropped += 1
            continue
        out.append(RawBar(close, o, h, low, c, v))
    return out, dropped


def to_intraday_bars(
    raw: Sequence[RawBar], instrument: Instrument, session: SessionClose, margin: timedelta, closing_delay: timedelta
) -> list[Bar]:
    """``Bar`` con ``available_at = cierre + margen`` (cierre + retraso diario si la vela cierra con la sesión)."""
    if margin < timedelta(0) or closing_delay < timedelta(0):
        raise ValueError("los retrasos no pueden ser negativos")
    bars: list[Bar] = []
    for b in raw:
        delay = max(margin, closing_delay) if session.is_session_close(b.timestamp) else margin
        bars.append(
            Bar(instrument, b.timestamp, b.timestamp + delay, b.open, b.high, b.low, b.close, b.volume),
        )
    return bars


def settled(
    raw: Iterable[RawBar], session: SessionClose, retrieved_at: datetime, closing_delay: timedelta
) -> list[RawBar]:
    """Quita la última vela del día si se descargó antes de su cierre definitivo (cierre + retraso diario)."""
    return [b for b in raw if not session.is_session_close(b.timestamp) or b.timestamp + closing_delay <= retrieved_at]
