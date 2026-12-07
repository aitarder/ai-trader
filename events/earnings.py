"""Resultados empresariales a partir del calendario de Finnhub (bloque C10).

``EarningsEventSource`` cumple ``core.interfaces.EventSource``: por cada publicación de resultados de una acción
devuelve un ``MarketEvent`` de categoría ``"resultados"`` mientras la fecha se conoce y hasta poco después de la
presentación. Sirve para AJUSTAR RIESGO (no entrar justo antes de un salto), no para apostar una dirección.

Reglas (parámetros en ``config/events.example.yaml``, sección ``earnings_v1``, PROVISIONALES):

- **Fecha conocida con antelación limitada (point-in-time).** Los históricos de Finnhub dan la fecha REAL de
  presentación, pero no cuándo se anunció esa fecha. Suponer que se sabía desde siempre haría el backtest
  demasiado optimista (ver ``docs/investigacion/I5_noticias_sentimiento.md``, sección 4). Por eso la fecha de
  cada publicación se da por conocida ``known_days_before`` sesiones antes (por defecto 5, PROVISIONAL) y
  ``detected_at`` es ese momento: un evento nunca se entrega con ``detected_at > as_of``. La misma regla vale en
  vivo (más prudente que fiarse de la fecha de descarga; guardar ``received_at`` es un bloque futuro).
- **Sesiones = días laborables (lunes a viernes).** No hay calendario de festivos: un festivo de por medio hace que
  la fecha se dé por conocida un poco más tarde, nunca antes (lado seguro). La fecha se considera conocida desde
  las 00:00 UTC del día SIGUIENTE a la sesión ``known_days_before`` antes de la presentación.
- **Ventana activa.** El evento existe desde que se conoce la fecha hasta ``window_sessions_after`` sesiones
  después de la presentación (la reacción del mercado). Antes y después → nada.
- **urgency** = 1 − (sesiones que faltan / ``known_days_before``), recortada a 0..1: 1 el día de la presentación
  y después; baja hacia 0 cuanto más lejos está.
- **impact** = valor fijo de la config. NO se usa el BPA real ni la sorpresa: antes de publicar no existen, y
  usarlos después sería mirar el futuro de la presentación. **confidence** también fija.
- **expected_direction** = ``FLAT``; **instruments** = la acción afectada. Solo ``AssetClass.STOCK``.
- ``event_id`` = ``"resultados:<símbolo>:<fecha de presentación>"``: uno por publicación, estable entre llamadas.
  Si la empresa cambia la fecha, es otra publicación (otro id).
- ``summary`` incluye el momento del día (antes de apertura, después de cierre) si el calendario lo da.

Datos que faltan (todo cae del lado neutral, sin evento): cliente sin conexión (``CalendarUnavailable``),
filas sin fecha o con fecha ilegible, símbolo distinto del pedido, fecha duplicada → se ignoran.

El cliente HTTP va detrás de ``EarningsCalendarClient`` para poder usar uno falso en los tests. ``FinnhubClient``
es el real: la clave se lee de la variable de entorno ``FINNHUB_API_KEY`` (nombre en la config), nunca del repo.
El plan gratis de Finnhub limita a 60 llamadas/min y un backtest llama a ``events()`` miles de veces: la fuente
guarda en memoria el calendario por símbolo en bloques de ``cache_chunk_days`` (90) días y lo reutiliza hasta
``cache_refresh_days`` (7) días de ``as_of`` después (en vivo así entran las fechas nuevas; en backtest es
determinista porque depende de ``as_of``, no del reloj). Un fallo del cliente no se guarda en la caché.
"""

from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Protocol

from core.config import load_config
from core.contracts import AssetClass, Direction, Instrument, MarketEvent

SOURCE_ID = "earnings_v1"
CATEGORY = "resultados"

_HOUR_LABELS = {
    "bmo": "antes de la apertura",
    "amc": "después del cierre",
    "dmh": "durante la sesión",
}


class CalendarUnavailable(Exception):  # noqa: N818 - nombre de la API pública del bloque
    """El calendario no se pudo leer (sin red, clave rechazada, límite de llamadas, respuesta ilegible)."""


class EarningsCalendarClient(Protocol):
    """Lo mínimo que se pide a un cliente de calendario de resultados.

    Devuelve filas con el formato de Finnhub (``/calendar/earnings``): ``symbol``, ``date`` (``YYYY-MM-DD``) y,
    opcional, ``hour`` (``bmo``/``amc``/``dmh``). Lanza ``CalendarUnavailable`` si no puede responder.
    """

    def earnings_calendar(self, symbol: str, start: date, end: date) -> Sequence[Mapping[str, Any]]: ...


class FinnhubClient:
    """Cliente real del calendario de resultados de Finnhub (``GET /calendar/earnings``)."""

    def __init__(self, api_key: str, *, base_url: str = "https://finnhub.io/api/v1", timeout_seconds: float = 10.0):
        if not api_key:
            raise ValueError("FinnhubClient necesita una clave de API")
        if not base_url.startswith("https://"):
            raise ValueError("base_url debe empezar por https://")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds

    @classmethod
    def from_env(cls, env_var: str = "FINNHUB_API_KEY", **kwargs: Any) -> FinnhubClient:
        """Lee la clave de la variable de entorno ``env_var`` (nunca va en el repo)."""
        key = os.environ.get(env_var, "").strip()
        if not key:
            raise ValueError(f"falta la variable de entorno {env_var} con la clave de Finnhub")
        return cls(key, **kwargs)

    def earnings_calendar(self, symbol: str, start: date, end: date) -> Sequence[Mapping[str, Any]]:
        query = urllib.parse.urlencode({"symbol": symbol, "from": start.isoformat(), "to": end.isoformat()})
        # La clave va en la cabecera, no en la URL, para que no aparezca en registros ni en mensajes de error.
        request = urllib.request.Request(  # noqa: S310 - base_url validada como https
            f"{self._base_url}/calendar/earnings?{query}", headers={"X-Finnhub-Token": self._api_key}
        )
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            raise CalendarUnavailable(f"Finnhub respondió HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise CalendarUnavailable(f"Finnhub no disponible ({type(exc).__name__})") from None
        rows = payload.get("earningsCalendar") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise CalendarUnavailable("respuesta de Finnhub sin 'earningsCalendar'")
        return [row for row in rows if isinstance(row, dict)]


@dataclass(frozen=True, slots=True)
class EarningsParams:
    """Parámetros validados de ``earnings_v1`` (ver ``config/events.example.yaml``)."""

    known_days_before: int
    window_sessions_after: int
    impact: float
    confidence: float
    api_key_env: str
    cache_chunk_days: int = 90
    cache_refresh_days: int = 7

    def __post_init__(self) -> None:
        if self.known_days_before < 1:
            raise ValueError("known_days_before debe ser al menos 1")
        if self.window_sessions_after < 0:
            raise ValueError("window_sessions_after no puede ser negativo")
        for name in ("impact", "confidence"):
            value = getattr(self, name)
            if not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError(f"{name} debe estar entre 0 y 1, recibido {value}")
        if self.cache_chunk_days < 1:
            raise ValueError("cache_chunk_days debe ser al menos 1")
        if self.cache_refresh_days < 1:
            raise ValueError("cache_refresh_days debe ser al menos 1")
        if not self.api_key_env:
            raise ValueError("api_key_env no puede estar vacío")

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> EarningsParams:
        """Crea los parámetros desde el diccionario de la config; falla con un mensaje claro si falta algo."""
        required = ("known_days_before", "window_sessions_after", "impact", "confidence", "api_key_env")
        missing = [k for k in required if k not in raw]
        if missing:
            raise ValueError(f"{SOURCE_ID}: faltan parámetros {', '.join(missing)}")
        return cls(
            known_days_before=_integer(raw, "known_days_before"),
            window_sessions_after=_integer(raw, "window_sessions_after"),
            impact=_number(raw, "impact"),
            confidence=_number(raw, "confidence"),
            api_key_env=str(raw["api_key_env"]),
            cache_chunk_days=_integer(raw, "cache_chunk_days") if "cache_chunk_days" in raw else 90,
            cache_refresh_days=_integer(raw, "cache_refresh_days") if "cache_refresh_days" in raw else 7,
        )


def _number(raw: Mapping[str, Any], key: str) -> float:
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{SOURCE_ID}.{key} debe ser un número finito, recibido {value!r}")
    return float(value)


def _integer(raw: Mapping[str, Any], key: str) -> int:
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{SOURCE_ID}.{key} debe ser un entero, recibido {value!r}")
    return value


def load_earnings_params() -> EarningsParams:
    """Lee la sección ``earnings_v1`` de ``config/events.yaml`` (o del ejemplo)."""
    section = load_config("events").get(SOURCE_ID)
    if not isinstance(section, Mapping):
        raise ValueError(f"config/events: falta la sección {SOURCE_ID}")
    return EarningsParams.from_mapping(section)


def _shift_sessions(day: date, sessions: int) -> date:
    """Mueve ``day`` ``sessions`` días laborables (negativo = hacia atrás). Sin festivos."""
    step = 1 if sessions >= 0 else -1
    remaining = abs(sessions)
    while remaining:
        day += timedelta(days=step)
        if day.weekday() < 5:
            remaining -= 1
    return day


def _sessions_between(start: date, end: date) -> int:
    """Días laborables que hay que avanzar desde ``start`` hasta ``end``; 0 si ``end`` no es posterior."""
    count = 0
    day = start
    while day < end:
        day += timedelta(days=1)
        if day.weekday() < 5:
            count += 1
    return count


def _midnight_after(day: date) -> datetime:
    return datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=UTC)


class EarningsEventSource:
    """Evento de resultados por acción a partir de un calendario. Cumple ``EventSource``.

    ``client`` es un ``EarningsCalendarClient`` (``FinnhubClient`` en real, uno falso en tests); ``instruments`` son
    las acciones a vigilar (otras clases de activo se ignoran). ``params=None`` = leer ``config/events.example.yaml``.
    """

    def __init__(
        self,
        client: EarningsCalendarClient,
        instruments: Sequence[Instrument],
        params: EarningsParams | Mapping[str, Any] | None = None,
    ) -> None:
        if params is None:
            params = load_earnings_params()
        elif not isinstance(params, EarningsParams):
            params = EarningsParams.from_mapping(params)
        self._client = client
        self._instruments = tuple(i for i in instruments if i.asset_class is AssetClass.STOCK)
        self.params = params
        # Caché en memoria: (símbolo, nº de bloque) → (as_of en que se pidió, filas). Cada bloque cubre
        # ``cache_chunk_days`` días naturales; se reutiliza hasta ``cache_refresh_days`` días de as_of después.
        self._cache: dict[tuple[str, int], tuple[datetime, list[Mapping[str, Any]]]] = {}

    def _calendar(self, symbol: str, start: date, end: date, as_of: datetime) -> list[Mapping[str, Any]]:
        """Filas del calendario para [start, end] pidiendo al cliente solo los bloques que faltan o caducaron.

        Lanza ``CalendarUnavailable`` si algún bloque no se puede leer (y no guarda nada de ese bloque).
        """
        size = self.params.cache_chunk_days
        refresh = timedelta(days=self.params.cache_refresh_days)
        rows: list[Mapping[str, Any]] = []
        for chunk in range(start.toordinal() // size, end.toordinal() // size + 1):
            hit = self._cache.get((symbol, chunk))
            if hit is None or not timedelta(0) <= as_of - hit[0] <= refresh:
                first = date.fromordinal(max(1, chunk * size))
                last = date.fromordinal(min(date.max.toordinal(), (chunk + 1) * size - 1))
                hit = (as_of, list(self._client.earnings_calendar(symbol, first, last)))
                self._cache[(symbol, chunk)] = hit
            rows.extend(hit[1])
        return rows

    def known_at(self, release: date) -> datetime:
        """Momento desde el que la fecha de presentación ``release`` se da por conocida (UTC)."""
        return _midnight_after(_shift_sessions(release, -self.params.known_days_before))

    def _window_end(self, release: date) -> datetime:
        """Primer instante en que el evento ya no está activo."""
        return _midnight_after(_shift_sessions(release, self.params.window_sessions_after))

    def events(self, *, as_of: datetime) -> Sequence[MarketEvent]:
        """Eventos de resultados activos en ``as_of`` (uno por publicación conocida y vigente)."""
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of debe llevar zona horaria (UTC)")
        p = self.params
        today = as_of.astimezone(UTC).date()
        start = today - timedelta(days=2 * p.window_sessions_after + 4)
        end = today + timedelta(days=2 * p.known_days_before + 4)
        out: list[MarketEvent] = []
        for instrument in self._instruments:
            try:
                rows = self._calendar(instrument.symbol, start, end, as_of)
            except CalendarUnavailable:
                continue  # sin calendario → neutral, sin evento
            seen: set[date] = set()
            for row in rows:
                release = _parse_release(row, instrument.symbol)
                if release is None or release in seen:
                    continue
                seen.add(release)
                event = self._event(instrument, release, row, today, as_of)
                if event is not None:
                    out.append(event)
        out.sort(key=lambda e: e.event_id)
        return out

    def _event(
        self, instrument: Instrument, release: date, row: Mapping[str, Any], today: date, as_of: datetime
    ) -> MarketEvent | None:
        p = self.params
        detected_at = self.known_at(release)
        if detected_at > as_of or as_of >= self._window_end(release):
            return None
        left = _sessions_between(today, release)
        urgency = min(1.0, max(0.0, 1.0 - left / p.known_days_before))
        when = _HOUR_LABELS.get(str(row.get("hour", "")).lower())
        when_note = f" ({when})" if when else ""
        if today <= release:
            timing = "hoy" if left == 0 and today == release else f"en {left} sesiones"
        else:
            timing = f"publicados hace {_sessions_between(release, today)} sesiones"
        summary = (
            f"Resultados de {instrument.symbol} el {release.isoformat()}{when_note}: {timing}. "
            "Riesgo de salto de precio (gap); sin dirección."
        )
        return MarketEvent(
            event_id=f"{CATEGORY}:{instrument.symbol}:{release.isoformat()}",
            detected_at=detected_at,
            category=CATEGORY,
            instruments=(instrument,),
            impact=p.impact,
            expected_direction=Direction.FLAT,
            urgency=urgency,
            confidence=p.confidence,
            summary=summary,
        )


def _parse_release(row: Mapping[str, Any], symbol: str) -> date | None:
    """Fecha de presentación de una fila, o ``None`` si la fila no sirve (otro símbolo, sin fecha, ilegible)."""
    if str(row.get("symbol", symbol)).upper() != symbol.upper():
        return None
    raw = row.get("date")
    if not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None
