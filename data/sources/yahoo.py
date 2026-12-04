"""Yahoo Finance (vía ``yfinance``): velas diarias de acciones, ETF e índices.

Decisiones:
- ``auto_adjust=False``: guardamos precios SIN ajustar. Los precios ajustados por dividendos y splits se
  recalculan hacia atrás cada vez que hay un dividendo nuevo, así que un precio de 2015 "ajustado" hoy
  contiene información de 2026 (look-ahead sutil). Los saltos por splits los detecta la limpieza y los
  ajustes se aplicarán más adelante de forma point-in-time.
- Solo velas diarias: Yahoo fecha las velas intradía por su apertura y con historia corta; para eso
  usaremos IBKR.
- Sesgo de supervivencia: Yahoo solo tiene los activos que existen hoy. Ver README de ``data/``.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from core.contracts import Instrument
from data.models import DataSourceUnavailableError, RawBar
from data.sessions import SessionCalendar, SessionClose

DailyRow = tuple[date, float, float, float, float, float]  # fecha, open, high, low, close, volume


def daily_rows_to_raw(rows: Iterable[DailyRow], session: SessionClose) -> list[RawBar]:
    """Convierte filas diarias (solo fecha) en velas fechadas por la hora real de cierre del mercado."""
    return [RawBar(session.close_utc(day), o, h, low, c, v) for day, o, h, low, c, v in rows]


class YahooSource:
    """Descarga velas diarias con ``yfinance``."""

    name = "yahoo"

    def __init__(self, sessions: SessionCalendar) -> None:
        self._sessions = sessions

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> list[RawBar]:
        try:
            import yfinance
        except ImportError as exc:
            raise DataSourceUnavailableError('falta yfinance: ejecuta  pip install -e ".[sources]"') from exc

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
            rows.append(
                (
                    index.date(),
                    float(row["Open"]),
                    float(row["High"]),
                    float(row["Low"]),
                    float(row["Close"]),
                    float(row["Volume"]),
                )
            )
        bars = daily_rows_to_raw(rows, self._sessions.close_for(instrument))
        return [b for b in bars if start <= b.timestamp <= end]
