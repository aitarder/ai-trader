"""Yahoo Finance (vía ``yfinance``): velas diarias de acciones, ETF e índices.

Decisiones:
- ``auto_adjust=False``: guardamos precios SIN ajustar. Los precios ajustados por dividendos y splits se
  recalculan hacia atrás cada vez que hay un dividendo nuevo, así que un precio de 2015 "ajustado" hoy
  contiene información de 2026 (look-ahead sutil). Los saltos por splits los detecta la limpieza y los
  ajustes se aplicarán más adelante de forma point-in-time.
- Velas diarias por defecto. Con ``interval="1h"`` (C23, ``yahoo:1h``) también velas de 1 h, y con ``"30m"`` /
  ``"15m"`` (``yahoo:30m``, ``yahoo:15m``, decisión #47) de 30 y 15 min: Yahoo las fecha por su APERTURA y solo guarda
  ~730 días de 1 h y ~60 días de 15/30 min; aquí se pasan a cierre y se descartan las que no son de la sesión (ver
  ``data/intraday.py``). Para más historia, ``ibkr:1h``.
- El rango del día incluye siempre la apertura y el cierre (:func:`day_range`): la vela de hoy llega a veces sin eso.
- Sesgo de supervivencia: Yahoo solo tiene los activos que existen hoy. Ver README de ``data/``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

from core.contracts import Instrument
from data.intraday import BarRow, check_timeframe, rows_to_raw
from data.models import DataSourceUnavailableError, RawBar
from data.sessions import SessionCalendar, SessionClose

# Yahoo rechaza velas de 1 h con más de 730 días y las de 15/30 min con más de 60; se pide 1 día antes del inicio,
# así que se deja margen.
YAHOO_INTRADAY_MAX_DAYS = 727
YAHOO_MAX_DAYS: dict[str, int] = {"1h": YAHOO_INTRADAY_MAX_DAYS, "30m": 57, "15m": 57}

HUNG_S = 10.0  # lo que espera yfinance a cada petición: tardar eso y no traer nada es que Yahoo no contesta
MAX_RANGE_GAP = 0.01  # lo más que puede salirse del rango del día la apertura o el cierre (se han visto hasta 0,6 %)

DailyRow = tuple[date, float, float, float, float, float]  # fecha, open, high, low, close, volume


def _yfinance() -> Any:
    try:
        import yfinance
    except ImportError as exc:
        raise DataSourceUnavailableError('falta yfinance: ejecuta  pip install -e ".[sources]"') from exc
    return yfinance


def download_table(symbols: Sequence[str], *, clock: Callable[[], float] = time.monotonic, **options: Any) -> Any:
    """``yfinance.download`` de varios símbolos (una tabla por símbolo). Antes pide uno, para ver si Yahoo contesta.

    Si Yahoo se traga las peticiones en vez de rechazarlas, ``yfinance`` agota la espera de todas y, con el motor recién
    arrancado, de una en una: con 90 valores, media hora. El vigilante cerraba el motor a los 20 minutos y al volver a
    arrancar pasaba lo mismo, sin dar un solo paso hasta que Yahoo contestaba.
    """
    yfinance = _yfinance()
    options = {"group_by": "ticker", "auto_adjust": False, "progress": False, "threads": True, **options}
    began = clock()
    first = yfinance.download(list(symbols[:1]), **options)
    if clock() - began >= HUNG_S and getattr(first, "empty", True):
        raise DataSourceUnavailableError("Yahoo no contesta")
    return first if len(symbols) == 1 else yfinance.download(list(symbols), **options)


def daily_rows_to_raw(rows: Iterable[DailyRow], session: SessionClose) -> list[RawBar]:
    """Convierte filas diarias (solo fecha) en velas fechadas por la hora real de cierre del mercado."""
    return [RawBar(session.close_utc(day), o, h, low, c, v) for day, o, h, low, c, v in rows]


def day_range(opened: float, high: float, low: float, closed: float) -> tuple[float, float]:
    """Máximo y mínimo del día, estirados lo justo para que quepan la apertura y el cierre.

    La tarde de la misma sesión, Yahoo da algunas velas diarias con la apertura o el cierre oficial algo fuera del rango
    (28-12-2026: 8 de 445 valores, hasta un 0,6 %; NKE, apertura 32,890 y mínimo 32,895). La limpieza las tira por
    incoherentes y ese valor se quedaba sin decidir hasta el día siguiente. En 952.000 velas de días anteriores no hay
    ninguna así: Yahoo las corrige después. Los dos son precios a los que se negoció, así que estirar el rango no
    inventa nada. Si se salen más de ``MAX_RANGE_GAP``, la vela está mal de verdad: va tal cual y la limpieza la tira.
    """
    top, bottom = max(high, opened, closed), min(low, opened, closed)
    if top <= high * (1 + MAX_RANGE_GAP) and bottom >= low * (1 - MAX_RANGE_GAP):
        return top, bottom
    return high, low


class YahooSource:
    """Descarga velas diarias con ``yfinance``."""

    name = "yahoo"

    def __init__(self, sessions: SessionCalendar, interval: str = "1d", *, now: datetime | None = None) -> None:
        if interval != "1d":
            check_timeframe(interval)
        self._sessions = sessions
        self._interval = interval
        self._now = now  # solo para los tests: "hoy" fijo al recortar el límite de ~730 días
        # Solo las velas de bolsa por horas (C23): ingest las cuenta en su informe.
        self.session_timeframe: str | None = None if interval == "1d" else interval
        self.dropped_off_session = 0

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> list[RawBar]:
        if self._interval != "1d":
            return self._fetch_intraday(instrument, start, end)
        yfinance = _yfinance()
        # yfinance trata "end" como exclusivo: pedimos un día más y filtramos después.
        frame: Any = yfinance.Ticker(instrument.symbol).history(
            start=start.astimezone(UTC).date(),
            end=end.astimezone(UTC).date() + timedelta(days=1),
            interval="1d",
            auto_adjust=False,
            actions=False,
        )
        rows: list[DailyRow] = []
        for index, row in frame.iterrows():
            opened, high, low, closed = (float(row[name]) for name in ("Open", "High", "Low", "Close"))
            high, low = day_range(opened, high, low, closed)
            rows.append((index.date(), opened, high, low, closed, float(row["Volume"])))
        bars = daily_rows_to_raw(rows, self._sessions.close_for(instrument))
        return [b for b in bars if start <= b.timestamp <= end]

    def splits(self, instrument: Instrument, since: datetime) -> list[tuple[date, float]]:
        """Splits desde ``since``: (ex-date, acciones nuevas por cada antigua)."""
        frame: Any = (
            _yfinance()
            .Ticker(instrument.symbol)
            .history(start=since.astimezone(UTC).date(), interval="1d", auto_adjust=False, actions=True)
        )
        if "Stock Splits" not in getattr(frame, "columns", ()):
            return []
        return [(index.date(), float(ratio)) for index, ratio in frame["Stock Splits"].items() if ratio > 0]

    def _fetch_intraday(self, instrument: Instrument, start: datetime, end: datetime) -> list[RawBar]:
        yfinance = _yfinance()
        session = self._sessions.close_for(instrument)
        now = self._now or datetime.now(UTC)
        # Yahoo rechaza pedir más historia de la que guarda (~730 días de 1 h, ~60 de 15/30 min): se recorta el inicio.
        first = max(start.astimezone(UTC), now - timedelta(days=YAHOO_MAX_DAYS[self._interval]))
        # La vela que cierra en ``start`` abrió antes: pedimos desde un día antes y filtramos después.
        frame: Any = yfinance.Ticker(instrument.symbol).history(
            start=first.date() - timedelta(days=1),
            end=end.astimezone(UTC).date() + timedelta(days=1),
            interval=self._interval,
            auto_adjust=False,
            actions=False,
        )
        rows: list[BarRow] = []
        for index, row in frame.iterrows():
            opened = index.to_pydatetime() if hasattr(index, "to_pydatetime") else index
            rows.append(
                (
                    opened,
                    float(row["Open"]),
                    float(row["High"]),
                    float(row["Low"]),
                    float(row["Close"]),
                    float(row["Volume"]),
                )
            )
        bars, self.dropped_off_session = rows_to_raw(rows, session, self._interval)
        return [b for b in bars if first <= b.timestamp <= end]
