"""Cripto vía CCXT (Kraken, Binance, etc.).

CCXT devuelve ``[apertura_ms, open, high, low, close, volume]``: la vela está fechada por su APERTURA.
Aquí la pasamos a CIERRE (apertura + duración). La última vela que devuelve el exchange suele estar aún
abierta; la limpieza la descarta porque su cierre es posterior al momento de la descarga.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from core.contracts import Instrument
from data.models import DataSourceUnavailableError, RawBar

TIMEFRAMES: dict[str, timedelta] = {
    "1m": timedelta(minutes=1),
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "4h": timedelta(hours=4),
    "1d": timedelta(days=1),
}


def _timeframe(timeframe: str) -> timedelta:
    try:
        return TIMEFRAMES[timeframe]
    except KeyError as exc:
        raise ValueError(f"timeframe no soportado: {timeframe} (usa uno de {sorted(TIMEFRAMES)})") from exc


def ccxt_rows_to_raw(rows: Iterable[Sequence[float]], timeframe: str) -> list[RawBar]:
    """Convierte filas OHLCV de CCXT (fechadas por apertura) en velas fechadas por cierre."""
    step = _timeframe(timeframe)
    out: list[RawBar] = []
    for row in rows:
        opened = datetime.fromtimestamp(row[0] / 1000, tz=UTC)
        out.append(RawBar(opened + step, float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])))
    return out


class CcxtSource:
    """Descarga velas de un exchange de cripto con paginación."""

    def __init__(self, exchange_id: str, timeframe: str = "1d", page_limit: int = 1000) -> None:
        self._exchange_id = exchange_id
        self._timeframe = timeframe
        self._step = _timeframe(timeframe)
        self._page_limit = page_limit
        self.name = f"ccxt:{exchange_id}"

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> list[RawBar]:
        try:
            import ccxt
        except ImportError as exc:
            raise DataSourceUnavailableError('falta ccxt: ejecuta  pip install -e ".[sources]"') from exc

        exchange: Any = getattr(ccxt, self._exchange_id)({"enableRateLimit": True})
        step_ms = int(self._step.total_seconds() * 1000)
        # La primera vela cuyo cierre cae en el rango abre un periodo antes de ``start``.
        since = int((start - self._step).timestamp() * 1000)
        end_ms = int(end.timestamp() * 1000)
        rows: list[Sequence[float]] = []
        while since <= end_ms:
            page: list[Sequence[float]] = exchange.fetch_ohlcv(
                instrument.symbol, self._timeframe, since=since, limit=self._page_limit
            )
            if not page:
                break
            rows.extend(page)
            last_open = int(page[-1][0])
            if last_open + step_ms <= since:  # el exchange no avanza: evitamos un bucle infinito
                break
            since = last_open + step_ms
        bars = ccxt_rows_to_raw(rows, self._timeframe)
        return [b for b in bars if start <= b.timestamp <= end]
