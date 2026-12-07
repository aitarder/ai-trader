"""Horas de cierre de cada mercado, para fechar bien las velas diarias.

Un proveedor como Yahoo da la vela diaria con solo la FECHA. Si la tratáramos como medianoche, el backtest
"conocería" el cierre del día horas antes de que ocurriera. Por eso la convertimos a la hora real de cierre
del mercado en UTC (teniendo en cuenta el horario de verano con ``zoneinfo``).

Los días de cierre anticipado (p. ej. 13:00 en EE. UU. antes de festivos) usamos igualmente la hora normal:
el dato queda disponible más tarde de lo real, que es el lado seguro (nunca antes).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

from core.contracts import Instrument
from data.exchanges import canonical_exchange


@dataclass(frozen=True, slots=True)
class SessionClose:
    """Hora de cierre de la sesión diaria de un mercado."""

    timezone: str  # nombre IANA, p. ej. "America/New_York"
    close_time: time

    def __post_init__(self) -> None:
        ZoneInfo(self.timezone)  # falla pronto si la zona no existe

    def close_utc(self, day: date) -> datetime:
        """Momento exacto del cierre de ``day`` en UTC."""
        return datetime.combine(day, self.close_time, tzinfo=ZoneInfo(self.timezone)).astimezone(UTC)


@dataclass(frozen=True, slots=True)
class SessionCalendar:
    """Cierre por mercado (clave = ``Instrument.exchange``) con un valor por defecto."""

    default: SessionClose
    by_exchange: Mapping[str, SessionClose] = field(default_factory=dict)

    def close_for(self, instrument: Instrument) -> SessionClose:
        """Cierre de la bolsa del instrumento; acepta también el código de IBKR (``IBIS`` = ``XETRA``)."""
        for code in (instrument.exchange, canonical_exchange(instrument.exchange)):
            if code is not None and code in self.by_exchange:
                return self.by_exchange[code]
        return self.default
