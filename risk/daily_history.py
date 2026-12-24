"""Historia diaria de un activo para los controles de ``risk/`` (tendencia y volatilidad), sea cual sea su marco.

Con velas intradía (1 h, 30 o 15 min) el cierre de un día es su última vela y se leen las velas que hagan falta para
cubrir los días pedidos. El marco se mide con :func:`core.bars.usual_spacing`: hasta el 24-12 se miraban solo las dos
últimas velas y, con la primera del día (la anterior es de la víspera), el activo parecía tener velas diarias: se leían
tres o cuatro días, faltaba historia y el control NO se aplicaba. Era justo a las 10:05 de Nueva York, cuando entraban
casi todas las operaciones.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date, datetime, timedelta

from core.bars import usual_spacing
from core.contracts import Bar, Instrument, LookAheadError
from core.interfaces import BarReader

_DAY = timedelta(days=1)
_INTRADAY = timedelta(hours=20)


def bars_covering(reader: BarReader, instrument: Instrument, now: datetime, days: int) -> list[Bar]:
    """Velas conocidas en ``now`` que cubren los últimos ``days`` días con datos (puede haber alguna más antigua)."""
    bars = reader.latest(instrument, as_of=now, count=days)
    spacing = usual_spacing(bars)
    if timedelta(0) < spacing < _INTRADAY:  # velas intradía: 24 h por día, de sobra para una sesión
        bars = reader.latest(instrument, as_of=now, count=days * math.ceil(_DAY / spacing) + 1)
    if any(b.available_at > now for b in bars):
        raise LookAheadError(f"el lector devolvió velas de {instrument.symbol} posteriores a {now.isoformat()}")
    return bars


def daily_closes(bars: Sequence[Bar]) -> dict[date, float]:
    """Cierre de cada día, por orden (``bars`` va ordenada: la última vela del día se queda)."""
    closes: dict[date, float] = {}
    for bar in bars:
        closes[bar.timestamp.date()] = bar.close
    return {day: closes[day] for day in sorted(closes)}
