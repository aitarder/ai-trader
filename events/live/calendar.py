"""Calendario de eventos programados (macro y resultados) y su regla de riesgo.

Regla (parámetros en ``live_v1.calendar``): NO abrir operaciones desde ``no_open_hours_before`` horas antes de un
evento aplicable hasta ``no_open_minutes_after`` minutos después, y el DÍA del evento (fecha de Nueva York) el riesgo
por operación se multiplica por ``risk_multiplier_event_day``. Cerrar posiciones nunca se bloquea.

API para quien ejecute (``engine/`` o ``risk/``; este bloque no toca esos módulos):

    cal = EventCalendar(macro_events, earnings=..., settings=...)
    cal.entry_check(instrument, at)      -> EntryCheck(blocked, reason, event)
    cal.risk_multiplier(instrument, at)  -> float en (0, 1]  (1.0 = sin cambio)
    cal.upcoming(as_of, horizon)         -> list[ScheduledEvent]
    CalendarEventSource(cal, instruments).events(as_of=...)  -> MarketEvent (cumple EventSource)

Fuentes: macro (IPC, empleo, Reserva Federal) viene de la lista ``macro_events`` de la config, porque el calendario
económico de Finnhub NO es gratis. Resultados de empresas: ``FinnhubEarningsCalendar`` reutiliza el cliente de
``events.earnings`` (nivel gratis) y, si falla, el calendario sigue con lo que tenga (nunca inventa fechas).
Point-in-time: ``upcoming`` y las reglas solo usan eventos cuya fecha se consulta con ``as_of``; los resultados se
piden como mucho ``earnings_lookahead`` por delante, nunca se reconstruyen fechas pasadas con datos posteriores.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from time import monotonic as _monotonic
from typing import Any
from zoneinfo import ZoneInfo

from core.contracts import AssetClass, Direction, Instrument, MarketEvent
from events.earnings import CalendarUnavailable, EarningsCalendarClient, _parse_release
from events.live.settings import CalendarSettings, MacroEventSpec

NY = ZoneInfo("America/New_York")
EARNINGS_IMPORTANCE = 0.6  # igual que impact en earnings_v1 (no se conoce la sorpresa antes de publicar)


@dataclass(frozen=True, slots=True)
class ScheduledEvent:
    event_id: str
    name: str
    kind: str  # "macro" | "earnings"
    at: datetime  # UTC
    importance: float
    symbol: str | None = None  # solo resultados; macro afecta a todo el mercado aplicable


@dataclass(frozen=True, slots=True)
class EntryCheck:
    blocked: bool
    reason: str
    event: ScheduledEvent | None = None


def macro_events(specs: Sequence[MacroEventSpec]) -> list[ScheduledEvent]:
    return [ScheduledEvent(f"macro:{s.at:%Y%m%dT%H%M}:{s.name}", s.name, "macro", s.at, s.importance) for s in specs]


def _release_moment(release: date, hour: object) -> datetime:
    """Hora de resultados: bmo = antes de abrir (09:00 NY), amc = tras el cierre (16:05 NY), resto = mediodía NY."""
    when = {"bmo": time(9, 0), "amc": time(16, 5)}.get(str(hour).lower(), time(12, 0))
    return datetime.combine(release, when, tzinfo=NY).astimezone(UTC)


class FinnhubEarningsCalendar:
    """Resultados de empresas desde el calendario de Finnhub (cliente de ``events.earnings``)."""

    def __init__(
        self,
        client: EarningsCalendarClient,
        symbols: Sequence[str],
        *,
        ttl: timedelta = timedelta(hours=6),
        fetch_days: int = 14,
        monotonic: Callable[[], float] = _monotonic,
    ) -> None:
        """Guarda la respuesta de cada símbolo ``ttl`` (6 h) para una ventana de ``fetch_days`` días.

        Sin caché, el motor preguntaba a Finnhub por TODOS los símbolos (uno a uno, 60 llamadas/min en el plan gratis)
        en cada posible entrada: un paso con candidatas llegó a pasar de 20 min (22-12) y el vigilante lo cortó. Un
        fallo también se guarda (``ttl`` / 6) para no reintentar en cada candidata.
        """
        self._client = client
        self._symbols = tuple(symbols)
        self._ttl = ttl.total_seconds()
        self._fetch_days = max(1, fetch_days)
        self._monotonic = monotonic
        # símbolo → (momento de la descarga, desde, hasta, filas o None si falló)
        self._cache: dict[str, tuple[float, date, date, Sequence[Mapping[str, Any]] | None]] = {}
        self.errors: list[str] = []

    def _rows(self, symbol: str, start: date, end: date) -> Sequence[Mapping[str, Any]] | None:
        clock = self._monotonic()
        cached = self._cache.get(symbol)
        if cached is not None:
            fetched, low, high, rows = cached
            ttl = self._ttl if rows is not None else self._ttl / 6
            if clock - fetched < ttl and low <= start and end <= high:
                return rows
        high = max(end, start + timedelta(days=self._fetch_days))
        try:
            rows = list(self._client.earnings_calendar(symbol, start, high))
        except CalendarUnavailable as exc:
            self.errors.append(f"{symbol}: {exc}")
            self._cache[symbol] = (clock, start, high, None)
            return None
        self._cache[symbol] = (clock, start, high, rows)
        return rows

    def __call__(self, start: date, end: date) -> list[ScheduledEvent]:
        out: list[ScheduledEvent] = []
        for symbol in self._symbols:
            rows = self._rows(symbol, start, end)
            if rows is None:
                continue
            for row in rows:
                release = _parse_release(row, symbol)
                if release is None or not start <= release <= end:
                    continue
                at = _release_moment(release, row.get("hour", ""))
                out.append(
                    ScheduledEvent(
                        f"earnings:{symbol}:{release.isoformat()}",
                        f"Resultados de {symbol}",
                        "earnings",
                        at,
                        EARNINGS_IMPORTANCE,
                        symbol,
                    )
                )
        return sorted({e.event_id: e for e in out}.values(), key=lambda e: (e.at, e.event_id))


EarningsProvider = Callable[[date, date], Sequence[ScheduledEvent]]


class EventCalendar:
    def __init__(
        self,
        macro: Sequence[ScheduledEvent],
        settings: CalendarSettings,
        *,
        earnings: EarningsProvider | None = None,
    ) -> None:
        self._macro = tuple(macro)
        self._settings = settings
        self._earnings = earnings

    def upcoming(self, as_of: datetime, horizon: timedelta) -> list[ScheduledEvent]:
        """Eventos con ``as_of - no_open_after <= at <= as_of + horizon`` y suficiente importancia."""
        s = self._settings
        low, high = as_of - s.no_open_after, as_of + horizon
        found = [e for e in self._macro if low <= e.at <= high]
        if self._earnings is not None:
            ahead = min(horizon, s.earnings_lookahead)
            found += [e for e in self._earnings(low.date(), (as_of + ahead).date()) if low <= e.at <= as_of + ahead]
        return sorted((e for e in found if e.importance >= s.min_importance), key=lambda e: (e.at, e.event_id))

    def applies(self, event: ScheduledEvent, instrument: Instrument) -> bool:
        if event.kind == "earnings":
            return event.symbol == instrument.symbol
        return instrument.asset_class is not AssetClass.CRYPTO or self._settings.macro_applies_to_crypto

    def _relevant(self, instrument: Instrument, at: datetime) -> list[ScheduledEvent]:
        horizon = max(self._settings.no_open_before, timedelta(days=1))
        return [e for e in self.upcoming(at, horizon) if self.applies(e, instrument)]

    def entry_check(self, instrument: Instrument, at: datetime) -> EntryCheck:
        """¿Se puede ABRIR en ``at``? Bloqueado si cae en [evento - before, evento + after)."""
        s = self._settings
        for event in self._relevant(instrument, at):
            if event.at - s.no_open_before <= at < event.at + s.no_open_after:
                return EntryCheck(True, f"no abrir: {event.name} a las {event.at:%Y-%m-%d %H:%M} UTC", event)
        return EntryCheck(False, "sin evento cercano")

    def risk_multiplier(self, instrument: Instrument, at: datetime) -> float:
        """Multiplicador del riesgo por operación: el día (de Nueva York) de un evento aplicable, el de la config."""
        day = at.astimezone(NY).date()
        low = at - timedelta(days=1)
        for event in self.upcoming(low, timedelta(days=2)):
            if self.applies(event, instrument) and event.at.astimezone(NY).date() == day:
                return self._settings.risk_multiplier_event_day
        return 1.0


class CalendarEventSource:
    """``EventSource``: eventos programados ya cercanos (dentro de la ventana de no abrir o el mismo día).

    ``impact`` = importancia; ``urgency`` sube de 0,3 (mismo día) a 1 (dentro de la ventana de bloqueo).
    ``detected_at = as_of`` (el calendario es público de antemano; solo se emite lo cercano).
    """

    def __init__(
        self, calendar: EventCalendar, instruments: Mapping[str, Instrument], *, settings: CalendarSettings
    ) -> None:
        self._calendar = calendar
        self._instruments = dict(instruments)
        self._settings = settings

    def events(self, *, as_of: datetime) -> list[MarketEvent]:
        s = self._settings
        out: list[MarketEvent] = []
        for event in self._calendar.upcoming(as_of, timedelta(days=1)):
            targets = tuple(i for i in self._instruments.values() if self._calendar.applies(event, i))
            if not targets:
                continue
            in_window = event.at - s.no_open_before <= as_of < event.at + s.no_open_after
            out.append(
                MarketEvent(
                    event_id=f"calendario:{event.event_id}",
                    detected_at=as_of,
                    category="calendario",
                    instruments=() if event.kind == "macro" else targets,
                    impact=event.importance,
                    expected_direction=Direction.FLAT,
                    urgency=1.0 if in_window else 0.3,
                    confidence=0.5,
                    summary=f"{event.name} ({event.at:%Y-%m-%d %H:%M} UTC)",
                )
            )
        return out
