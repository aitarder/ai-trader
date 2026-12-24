"""Fechas de resultados de cada acción para no abrir en días de resultados (decisión #50).

En los días de resultados una acción salta mucho más que de costumbre y los stops saltan por ruido. El motor
(``Engine.earnings`` + ``engine_config.earnings_blackout_days``) no abre posiciones nuevas en una acción desde N días de
bolsa antes hasta N días después de su presentación. Cerrar y los stops siguen igual.

Fuente: Yahoo (``yfinance``), gratis y sin clave, la misma que ya da las velas en la Surface. Por acción se piden:

- ``Ticker.calendar["Earnings Date"]``: la próxima presentación (una fecha o un rango de dos).
- ``Ticker.get_earnings_dates``: las últimas y próximas presentaciones (puede fallar según la versión de yfinance).

Cada acción se pide como mucho una vez por día de Nueva York, cuando el motor va a decidir sobre ella sin posición
abierta o, mejor, antes de abrir (``CachedEarningsDates.warm``, con los mercados cerrados) para no retrasar el primer
paso de la sesión.
Las fechas ya pasadas se guardan en memoria mientras dura el proceso, así que el día siguiente a la presentación se
sigue sabiendo aunque Yahoo ya muestre la del trimestre que viene; las que aún no han llegado son las de la última
respuesta (las empresas las cambian). Si Yahoo falla, no hay fecha (lado neutral: esta regla solo reduce entradas,
nunca abre nada) y ``outage`` da el aviso para el diario. Las consultas tienen un tope de tiempo (``MAX_SPENT_S``):
pasado, no se pregunta por nadie más durante ``RETRY``. Cada una puede esperar 30 s y, con 90 valores de uno en uno, el
paso duraría más de los 20 minutos que da el vigilante, que cerraría el motor una y otra vez.

Solo en vivo (paper y real): el calendario de Yahoo no dice cuándo se anunció cada fecha, así que en backtest sería
mirar el futuro. Ahí no se aplica.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from core.market_calendar import UsMarketCalendar

log = logging.getLogger(__name__)

_NY = ZoneInfo("America/New_York")
RETRY = timedelta(minutes=30)  # entre dos intentos: de adelantar las fechas del día o de un valor que falló
MAX_SPENT_S = 300.0  # segundos de consultas cada ``RETRY``...
FAILED_WEIGHT = 5.0  # ...y uno perdido en una que falla cuenta por cinco: con Yahoo colgado, un minuto
# Parte de las acciones preguntadas hoy (y al menos 3) que tiene que quedarse sin fecha para avisar: que falte la de una
# suelta no es un fallo de Yahoo.
MIN_SHARE = 0.2
DOWN = (
    "resultados: no se pudo saber qué día los presentan las empresas (Yahoo no da las fechas). Mientras tanto el bot "
    "puede entrar en una que los presente. Se vuelve a preguntar cada media hora"
)
BACK = "resultados: se acabó el fallo, Yahoo vuelve a dar las fechas"

Fetcher = Callable[[str], Iterable[date]]


class EarningsDates(Protocol):
    """Lo que el motor usa: fechas de presentación conocidas de un símbolo (en ``now``)."""

    def release_dates(self, symbol: str, now: datetime) -> Sequence[date]: ...


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.astimezone(_NY).date() if value.tzinfo is not None else value.date()
    if isinstance(value, date):
        return value
    to_py = getattr(value, "to_pydatetime", None)  # pandas.Timestamp
    if callable(to_py):
        return _as_date(to_py())
    return None


def yahoo_fetch(symbol: str) -> list[date]:
    """Fechas de resultados de ``symbol`` según Yahoo. Lanza si no da ninguna.

    ``yfinance`` se traga los errores de Yahoo (401, 500...) y devuelve un calendario vacío: contaba como «no presenta
    nada» y ese día se podía entrar en plena presentación."""
    import yfinance as yf

    ticker = yf.Ticker(symbol)
    found: set[date] = set()
    calendar = ticker.calendar
    raw = calendar.get("Earnings Date") if isinstance(calendar, dict) else None
    for value in raw if isinstance(raw, list | tuple) else [raw]:
        day = _as_date(value)
        if day is not None:
            found.add(day)
    try:
        frame = ticker.get_earnings_dates(limit=8)
        if frame is not None:
            for value in frame.index:
                day = _as_date(value)
                if day is not None:
                    found.add(day)
    except Exception as exc:  # noqa: BLE001 - según la versión de yfinance; la otra vía ya da la próxima fecha
        log.debug("get_earnings_dates de %s no disponible: %s", symbol, exc)
    if not found:
        raise LookupError("Yahoo no da ninguna fecha")
    return sorted(found)


class CachedEarningsDates:
    """Fechas por símbolo con una consulta buena como mucho por día de Nueva York (ver el docstring del módulo)."""

    def __init__(self, fetch: Fetcher = yahoo_fetch, *, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._fetch = fetch
        self._monotonic = monotonic
        self._dates: dict[str, set[date]] = {}
        self._fetched_on: dict[str, date] = {}
        self._failed_at: dict[str, datetime] = {}
        self._warned: set[str] = set()
        self._warmed_at: datetime | None = None
        self._spent = 0.0  # segundos de consultas desde ``_spending_since``
        self._spending_since: datetime | None = None
        self._down_until: datetime | None = None
        self._told = False  # ya se avisó de que Yahoo no da las fechas

    def warm(self, symbols: Sequence[str], now: datetime, *, workers: int = 4) -> int:
        """Adelanta la consulta del día de ``symbols``, varios a la vez. Devuelve cuántos se han conseguido.

        Un fallo aquí NO cuenta como consultado: se vuelve a intentar (como mucho cada ``RETRY``) y, si no, cuando el
        motor vaya a decidir, como siempre. Van por tandas: si una entera falla (Yahoo está caído) o se pasa del
        tope de tiempo, no se sigue."""
        today = now.astimezone(_NY).date()
        missing = [s for s in dict.fromkeys(symbols) if self._fetched_on.get(s.upper()) != today]
        if not missing or (self._warmed_at is not None and now - self._warmed_at < RETRY):
            return 0
        self._warmed_at = now

        def one(symbol: str) -> tuple[str, set[date]] | None:
            try:
                return symbol, set(self._fetch(symbol))
            except Exception as exc:  # noqa: BLE001 - se reintenta más tarde
                log.debug("fechas de resultados de %s sin adelantar: %s", symbol, exc)
                return None

        done = 0
        size = 2 * workers
        began = self._monotonic()
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="resultados") as pool:
            for first in range(0, len(missing), size):
                found = [item for item in pool.map(one, missing[first : first + size]) if item is not None]
                for symbol, dates in found:
                    self._save(symbol, dates, today)
                done += len(found)
                if not found or self._monotonic() - began >= MAX_SPENT_S:
                    break
        return done

    def outage(self, now: datetime) -> str | None:
        """Aviso para el diario cuando Yahoo deja de dar las fechas, y otro cuando vuelve (uno por racha)."""
        today = now.astimezone(_NY).date()
        good = sum(day == today for day in self._fetched_on.values())
        failed = sum(
            at.astimezone(_NY).date() == today and self._fetched_on.get(key) != today
            for key, at in self._failed_at.items()
        )
        hanging = self._down_until is not None and now < self._down_until
        down = hanging or failed >= max(3.0, MIN_SHARE * (good + failed))
        if down == self._told or not (down or good):
            return None
        self._told = down
        return DOWN if down else BACK

    def _save(self, symbol: str, dates: Iterable[date], today: date) -> None:
        key = symbol.upper()
        past = {day for day in self._dates.get(key, ()) if day <= today}
        self._dates[key] = past | set(dates)
        self._fetched_on[key] = today

    def _spend(self, seconds: float, now: datetime) -> None:
        if self._spending_since is None or now - self._spending_since >= RETRY:
            self._spending_since, self._spent = now, 0.0
        self._spent += seconds
        if self._spent >= MAX_SPENT_S:
            self._down_until = now + RETRY
            log.warning("Yahoo no responde con las fechas de resultados: se le vuelve a preguntar en %s", RETRY)

    def _should_ask(self, key: str, now: datetime) -> bool:
        if self._fetched_on.get(key) == now.astimezone(_NY).date():
            return False
        if self._down_until is not None and now < self._down_until:
            return False
        failed = self._failed_at.get(key)
        return failed is None or now - failed >= RETRY

    def release_dates(self, symbol: str, now: datetime) -> Sequence[date]:
        key = symbol.upper()
        if self._should_ask(key, now):
            asked, weight = self._monotonic(), 1.0
            try:
                self._save(symbol, self._fetch(symbol), now.astimezone(_NY).date())
            except Exception as exc:  # noqa: BLE001 - cualquier fallo de la fuente = sin fecha (lado neutral)
                weight = FAILED_WEIGHT
                self._failed_at[key] = now
                if key not in self._warned:
                    self._warned.add(key)
                    log.warning("fechas de resultados de %s no disponibles: %s", symbol, exc)
            self._spend(weight * (self._monotonic() - asked), now)
        return sorted(self._dates.get(key, ()))


def business_days_between(a: date, b: date) -> int:
    """Días de bolsa de EE. UU. de ``a`` a ``b`` sin contar ``a``; negativo si ``b`` es anterior.

    Los festivos no cuentan: con resultados el 24 de diciembre tras el cierre, la primera sesión que los recoge es la
    del 28 (a un día de bolsa), y contando de lunes a viernes ese día ya se podía entrar."""
    if a == b:
        return 0
    calendar = UsMarketCalendar()
    step = 1 if b > a else -1
    count, day = 0, a
    while day != b:
        day = date.fromordinal(day.toordinal() + step)
        if calendar.is_trading_day(day):
            count += step
    return count


def near_release(dates: Iterable[date], now: datetime, days: int) -> date | None:
    """La presentación a ``days`` días de bolsa o menos de hoy (Nueva York), o ``None``."""
    today = now.astimezone(_NY).date()
    for release in sorted(dates):
        if abs(business_days_between(today, release)) <= days:
            return release
    return None


__all__ = ["CachedEarningsDates", "EarningsDates", "business_days_between", "near_release", "yahoo_fetch"]
