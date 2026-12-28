"""Avisa cuando dejan de llegar velas nuevas con la bolsa abierta.

``yfinance`` se traga casi todos los fallos (sin internet, un error de Yahoo, un cambio en su web) y devuelve una tabla
vacía. Para el motor no había ningún error, solo que no llegaban velas: dejaba de decidir y nadie se enteraba hasta que
los datos pasaban de ``max_bar_age_hours`` (4 días).

Aquí se mira el resultado, no la causa. Un activo va con retraso si, con su mercado abierto, le falta la vela que ya
debería tener. Si le pasa a una parte del universo y dura ``PATIENCE``, sale UN aviso; cuando vuelven, otro.

Solo mira cripto y las bolsas de Nueva York: de las demás no hay calendario de festivos y un festivo parecería un
fallo. A una vela diaria le basta con llegar antes de la apertura siguiente, que es cuando entra su orden.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from core.contracts import AssetClass, Instrument
from core.market_calendar import NEW_YORK, UsMarketCalendar
from data.sessions import SessionCalendar
from execution.order_style import DAILY_SPACING

PATIENCE = timedelta(minutes=30)  # un corte corto se arregla solo en uno de los pasos siguientes: no se avisa
MIN_SHARE = 0.2  # parte de los activos que tiene que ir con retraso: que suspendan un valor no es un fallo de la fuente


def _opened(instrument: Instrument, now: datetime, sessions: SessionCalendar) -> datetime | None:
    """Apertura de la sesión en curso; ``None`` si su mercado está cerrado o no se conoce su calendario."""
    if instrument.asset_class is AssetClass.CRYPTO:
        return datetime.min.replace(tzinfo=UTC)
    if sessions.close_for(instrument).timezone != NEW_YORK:
        return None
    calendar = UsMarketCalendar()
    session = calendar.session(calendar.local_day(now))
    return session[0] if session is not None and session[0] <= now < session[1] else None


def bar_late(
    instrument: Instrument,
    spacing: timedelta | None,
    last: datetime | None,
    now: datetime,
    sessions: SessionCalendar,
    grace: timedelta,
    daily_close: datetime | None = None,
) -> bool | None:
    """¿Le falta la vela que ya debería tener? ``None`` si aún no se puede saber (cerrado, recién abierto...).

    ``last``: cierre de su última vela (``None`` = ninguna). ``grace``: lo que tarda una vela en estar disponible y
    descargada tras su cierre. ``daily_close``, en velas diarias: el último cierre cuya vela ya debería tener."""
    if spacing is None:
        return None
    opened = _opened(instrument, now, sessions)
    if spacing >= DAILY_SPACING:
        return None if opened is None or daily_close is None else last is None or last < daily_close
    due = spacing + grace
    if opened is None or now - opened <= due:
        return None
    return last is None or now - max(opened, last) > due


class BarWatch:
    """Lleva la cuenta entre pasos. ``check`` devuelve el aviso que toque apuntar, o ``None``."""

    def __init__(self) -> None:
        self._since: datetime | None = None  # primer paso en que se vio el retraso
        self._warned = False

    def check(self, late: Mapping[str, bool], now: datetime) -> str | None:
        """``late``: símbolo → si va con retraso, solo de los activos en los que se puede saber (:func:`bar_late`)."""
        if not late:  # sin sesión o recién abierta: no dice nada, ni bueno ni malo
            self._since = None
            return None
        names = [symbol for symbol, is_late in late.items() if is_late]
        if len(names) < max(1.0, MIN_SHARE * len(late)):
            self._since = None
            if not self._warned:
                return None
            self._warned = False
            return "datos: se acabó el fallo de las velas, vuelven a llegar y el bot decide con normalidad"
        if self._since is None:
            self._since = now
        if self._warned or now - self._since < PATIENCE:
            return None
        self._warned = True
        shown = ", ".join(names[:3]) + (f" y {len(names) - 3} más" if len(names) > 3 else "")
        return (
            f"datos: no se pudo bajar ninguna vela nueva de {len(names)} de {len(late)} activos con la bolsa abierta "
            f"({shown}). Sin velas nuevas el bot no decide nada con ellos; los stops puestos en IBKR siguen activos. "
            "Se vuelve a intentar en cada paso"
        )
