"""Calendario de la bolsa de EE. UU. (NYSE/Nasdaq), del bloque S29. Lo usan ``portfolio/``, ``engine/``, los informes
y la salud de la app: por eso vive en ``core/`` y no depende de ningún módulo.

``data/sessions.py`` da la sesión normal (09:30-16:00 de Nueva York, con el horario de verano de ``zoneinfo``) pero
trata los festivos como sesión y los cierres anticipados (13:00) como cierre normal: es el lado seguro para fechar
velas (nunca antes de tiempo), pero para operar en directo hace falta saber además:

- qué días NO hay sesión (para no esperar velas que no llegarán ni contar un festivo como día de stop);
- a qué hora cierra de verdad la sesión (13:00 antes de Independencia, tras Acción de Gracias y en Nochebuena),
  para que la última vela del día se decida al cierre real y no tres horas después, y para no mandar una entrada
  con la bolsa ya cerrada (se quedaría en cola hasta la siguiente apertura).

Las reglas son las publicadas por NYSE y se calculan para cualquier año (no hace falta actualizar listas):
Año Nuevo, Martin Luther King (3.er lunes de enero), Presidentes (3.er lunes de febrero), Viernes Santo, Memorial
Day (último lunes de mayo), Juneteenth (19 de junio, desde 2022), Independencia (4 de julio), Trabajo (1.er lunes
de septiembre), Acción de Gracias (4.º jueves de noviembre) y Navidad. Si cae en sábado se cierra el viernes
anterior y si cae en domingo, el lunes siguiente (salvo Año Nuevo en sábado: NYSE no cierra el 31 de diciembre).
Cierres excepcionales (funerales de Estado, huracanes) no se pueden prever: van en ``extra_closed``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

NEW_YORK = "America/New_York"
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """El ``n``-ésimo ``weekday`` (0 = lunes) del mes; ``n = -1`` es el último."""
    if n > 0:
        first = date(year, month, 1)
        return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))
    last = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _easter(year: int) -> date:
    """Domingo de Pascua (algoritmo anónimo gregoriano)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month = (h + m - 7 * n + 114) // 31
    day = (h + m - 7 * n + 114) % 31 + 1
    return date(year, month, day)


def _observed(day: date) -> date:
    """Día en que se cierra un festivo de fecha fija: sábado → viernes, domingo → lunes."""
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


@lru_cache(maxsize=64)
def us_holidays(year: int) -> frozenset[date]:
    """Días sin sesión de NYSE en ``year`` (sin contar fines de semana)."""
    days = {
        _nth_weekday(year, 1, 0, 3),  # Martin Luther King
        _nth_weekday(year, 2, 0, 3),  # Presidentes
        _easter(year) - timedelta(days=2),  # Viernes Santo
        _nth_weekday(year, 5, 0, -1),  # Memorial Day
        _observed(date(year, 7, 4)),
        _nth_weekday(year, 9, 0, 1),  # Trabajo
        _nth_weekday(year, 11, 3, 4),  # Acción de Gracias
        _observed(date(year, 12, 25)),
    }
    new_year = date(year, 1, 1)
    if new_year.weekday() != 5:  # en sábado NYSE no cierra el viernes 31 (regla 7.2 de NYSE)
        days.add(_observed(new_year))
    if year >= 2022:
        days.add(_observed(date(year, 6, 19)))  # Juneteenth
    return frozenset(d for d in days if d.year == year)


@lru_cache(maxsize=64)
def us_early_closes(year: int) -> frozenset[date]:
    """Días con cierre a las 13:00: víspera de Independencia, viernes tras Acción de Gracias y Nochebuena."""
    holidays = us_holidays(year)
    out = {_nth_weekday(year, 11, 3, 4) + timedelta(days=1)}
    july3 = date(year, 7, 3)
    if july3.weekday() < 5 and july3 not in holidays and date(year, 7, 4).weekday() < 5:
        out.add(july3)
    christmas_eve = date(year, 12, 24)
    if christmas_eve.weekday() < 5 and christmas_eve not in holidays:
        out.add(christmas_eve)
    return frozenset(out)


@dataclass(frozen=True, slots=True)
class UsMarketCalendar:
    """Sesiones reales de la bolsa de EE. UU., en UTC. Todo ``datetime`` que devuelve lleva zona UTC."""

    extra_closed: frozenset[date] = field(default_factory=frozenset)

    @classmethod
    def with_closures(cls, days: Iterable[date]) -> UsMarketCalendar:
        return cls(frozenset(days))

    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5 and day not in us_holidays(day.year) and day not in self.extra_closed

    def is_early_close(self, day: date) -> bool:
        return self.is_trading_day(day) and day in us_early_closes(day.year)

    def session(self, day: date) -> tuple[datetime, datetime] | None:
        """``(apertura, cierre)`` de ``day`` en UTC, o ``None`` si ese día no hay sesión."""
        if not self.is_trading_day(day):
            return None
        zone = ZoneInfo(NEW_YORK)
        close = EARLY_CLOSE if self.is_early_close(day) else REGULAR_CLOSE
        return (
            datetime.combine(day, REGULAR_OPEN, tzinfo=zone).astimezone(UTC),
            datetime.combine(day, close, tzinfo=zone).astimezone(UTC),
        )

    def hour_bars(self, day: date) -> list[tuple[datetime, datetime]]:
        """Velas de 1 h ``(inicio, cierre)`` en UTC: desde la apertura, de hora en hora, la última cortada al cierre.

        Día normal: 09:30... 15:30-16:00 (7 velas). Cierre anticipado: 09:30... 12:30-13:00 (4 velas). Festivo: [].
        """
        session = self.session(day)
        if session is None:
            return []
        opens, closes = session
        out: list[tuple[datetime, datetime]] = []
        cursor = opens
        while cursor < closes:
            stop = min(cursor + timedelta(hours=1), closes)
            out.append((cursor, stop))
            cursor = stop
        return out

    def is_open(self, moment: datetime) -> bool:
        session = self.session(self.local_day(moment))
        return session is not None and session[0] <= moment < session[1]

    def next_session(self, moment: datetime) -> tuple[datetime, datetime]:
        """La sesión en curso o la siguiente que aún no ha cerrado en ``moment``."""
        day = self.local_day(moment)
        for _ in range(15):  # nunca hay más de 4 días seguidos sin sesión
            session = self.session(day)
            if session is not None and moment < session[1]:
                return session
            day += timedelta(days=1)
        raise RuntimeError("no se encontró sesión en 15 días: revisa extra_closed")

    def last_closed_bar(self, moment: datetime, margin: timedelta = timedelta(0)) -> tuple[datetime, datetime] | None:
        """La última vela de 1 h ya CERRADA (cierre + ``margin`` <= ``moment``) de hoy o de la sesión anterior.

        Nunca devuelve una vela a medias: la que está en curso queda fuera hasta que pase su cierre.
        """
        day = self.local_day(moment)
        for _ in range(15):
            done = [bar for bar in self.hour_bars(day) if bar[1] + margin <= moment]
            if done:
                return done[-1]
            day -= timedelta(days=1)
        return None

    @staticmethod
    def local_day(moment: datetime) -> date:
        if moment.tzinfo is None:
            raise ValueError("el momento debe llevar zona horaria")
        return moment.astimezone(ZoneInfo(NEW_YORK)).date()
