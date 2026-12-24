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
Las fechas vistas se guardan en memoria mientras dura el proceso, así que el día siguiente a la presentación se sigue
sabiendo aunque Yahoo ya muestre la del trimestre que viene. Si Yahoo falla, no hay fecha (lado neutral, se avisa una
vez en el log): esta regla solo reduce entradas, nunca abre nada.

Solo en vivo (paper y real): el calendario de Yahoo no dice cuándo se anunció cada fecha, así que en backtest sería
mirar el futuro. Ahí no se aplica.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from core.market_calendar import UsMarketCalendar

log = logging.getLogger(__name__)

_NY = ZoneInfo("America/New_York")
WARM_RETRY = timedelta(minutes=30)  # entre dos intentos de adelantar las fechas del día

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


def yahoo_fetch(symbol: str) -> list[date]:  # pragma: no cover - red real
    """Fechas de resultados de ``symbol`` según Yahoo. Lanza si Yahoo no responde."""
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
    return sorted(found)


class CachedEarningsDates:
    """Fechas por símbolo con una consulta como mucho por día de Nueva York (ver el docstring del módulo)."""

    def __init__(self, fetch: Fetcher = yahoo_fetch) -> None:
        self._fetch = fetch
        self._dates: dict[str, set[date]] = {}
        self._fetched_on: dict[str, date] = {}
        self._warned: set[str] = set()
        self._warmed_at: datetime | None = None

    def warm(self, symbols: Sequence[str], now: datetime, *, workers: int = 4) -> int:
        """Adelanta la consulta del día de ``symbols``, varios a la vez. Devuelve cuántos se han conseguido.

        Un fallo aquí NO cuenta como consultado: se vuelve a intentar (como mucho cada ``WARM_RETRY``) y, si no,
        cuando el motor vaya a decidir, como siempre."""
        today = now.astimezone(_NY).date()
        missing = [s for s in dict.fromkeys(symbols) if self._fetched_on.get(s.upper()) != today]
        if not missing or (self._warmed_at is not None and now - self._warmed_at < WARM_RETRY):
            return 0
        self._warmed_at = now

        def one(symbol: str) -> tuple[str, set[date]] | None:
            try:
                return symbol.upper(), set(self._fetch(symbol))
            except Exception as exc:  # noqa: BLE001 - se reintenta más tarde
                log.debug("fechas de resultados de %s sin adelantar: %s", symbol, exc)
                return None

        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="resultados") as pool:
            done = [found for found in pool.map(one, missing) if found is not None]
        for key, dates in done:
            self._dates.setdefault(key, set()).update(dates)
            self._fetched_on[key] = today
        return len(done)

    def release_dates(self, symbol: str, now: datetime) -> Sequence[date]:
        today = now.astimezone(_NY).date()
        key = symbol.upper()
        if self._fetched_on.get(key) != today:
            self._fetched_on[key] = today  # también si falla: no se reintenta en cada paso del día
            try:
                self._dates.setdefault(key, set()).update(self._fetch(symbol))
            except Exception as exc:  # noqa: BLE001 - cualquier fallo de la fuente = sin fecha (lado neutral)
                if key not in self._warned:
                    self._warned.add(key)
                    log.warning("fechas de resultados de %s no disponibles: %s", symbol, exc)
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
