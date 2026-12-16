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

    def hour_bars(self, day: date, step: timedelta = timedelta(hours=1)) -> list[tuple[datetime, datetime]]:
        """Velas intradía de la sesión de ``day`` como ``(inicio, cierre)`` en UTC (bloque C23; 15 y 30 min, #47).

        Empiezan en la apertura y van de ``step`` en ``step`` (por defecto 1 h); la última se corta en el cierre
        (EE. UU. con 1 h: 09:30, 10:30... 15:30-16:00; Europa: 09:00... 17:00-17:30; con 15 o 30 min la rejilla
        encaja justa). Fuera de la sesión no hay velas. Fin de semana: ninguna. Festivos: no se conocen aquí (la fuente
        no trae velas). Necesita ``open_time``.
        """
        if self.open_time is None:
            raise ValueError("las velas intradía necesitan la hora de apertura (open) en session_close")
        if step <= timedelta(0):
            raise ValueError("el paso de las velas debe ser positivo")
        if day.weekday() >= 5:
            return []
        zone = ZoneInfo(self.timezone)
        cursor = datetime.combine(day, self.open_time)  # hora local "de pared", sin zona, para sumar horas
        end = datetime.combine(day, self.close_time)
        out: list[tuple[datetime, datetime]] = []
        while cursor < end:
            stop = min(cursor + step, end)
            out.append((cursor.replace(tzinfo=zone).astimezone(UTC), stop.replace(tzinfo=zone).astimezone(UTC)))
            cursor += step
        return out

    def hour_bar_close(self, start: datetime, step: timedelta = timedelta(hours=1)) -> datetime | None:
        """Cierre (UTC) de la vela de ``step`` que EMPIEZA en ``start``; ``None`` si no es una vela de la sesión."""
        day = start.astimezone(ZoneInfo(self.timezone)).date()
        for bar_start, bar_close in self.hour_bars(day, step):
            if bar_start == start:
                return bar_close
        return None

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
