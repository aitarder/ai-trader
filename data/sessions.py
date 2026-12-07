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
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from core.contracts import Instrument
from data.exchanges import canonical_exchange


@dataclass(frozen=True, slots=True)
class SessionClose:
    """Hora de cierre de la sesión diaria de un mercado."""

    timezone: str  # nombre IANA, p. ej. "America/New_York"
    close_time: time
    # Apertura de la sesión (opcional): hace falta para saber cuándo "ya abrió" la siguiente sesión (S18).
    open_time: time | None = None

    def __post_init__(self) -> None:
        ZoneInfo(self.timezone)  # falla pronto si la zona no existe
        if self.open_time is not None and self.open_time >= self.close_time:
            raise ValueError("la apertura debe ser anterior al cierre de la sesión")

    def close_utc(self, day: date) -> datetime:
        """Momento exacto del cierre de ``day`` en UTC."""
        return datetime.combine(day, self.close_time, tzinfo=ZoneInfo(self.timezone)).astimezone(UTC)

    def open_utc(self, day: date) -> datetime:
        """Momento exacto de la apertura de ``day`` en UTC (necesita ``open_time``)."""
        if self.open_time is None:
            raise ValueError("este mercado no tiene hora de apertura configurada")
        return datetime.combine(day, self.open_time, tzinfo=ZoneInfo(self.timezone)).astimezone(UTC)

    def is_session_close(self, moment: datetime) -> bool:
        """True si ``moment`` es justo la hora de cierre de una sesión: así se fechan las velas diarias."""
        day = moment.astimezone(ZoneInfo(self.timezone)).date()
        return self.close_utc(day) == moment

    def next_open_after(self, moment: datetime) -> datetime:
        """Apertura de la siguiente sesión tras la que cierra en ``moment``: el día laborable siguiente (la vela del
        viernes tiene su siguiente apertura el lunes). Los festivos quedan fuera de alcance: se cuentan como
        sesión (la apertura "teórica" nunca es posterior a la real, así que solo se descarta de más, nunca de menos)."""
        day = moment.astimezone(ZoneInfo(self.timezone)).date() + timedelta(days=1)
        while day.weekday() >= 5:  # sábado y domingo
            day += timedelta(days=1)
        return self.open_utc(day)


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
