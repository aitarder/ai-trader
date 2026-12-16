"""Históricos de velas intradía de IBKR (``reqHistoricalData``: 1 hora, 30 y 15 min) de acciones y ETF (C23).

Es solo LECTURA de históricos: no envía órdenes. Necesita TWS o IB Gateway abierto (la cuenta paper vale) y
``pip install -e ".[ibkr]"``. Las velas se piden con ``useRTH=True`` (solo sesión regular) y fecha en UTC
(``formatDate=2``); IBKR las fecha por su APERTURA, así que aquí se pasan a cierre igual que en Yahoo.

El cliente real (``IbAsyncHistoryClient``) se separa de la fuente (``IbkrHistorySource``) para probarla sin red con un
cliente falso. IBKR limita las peticiones (pacing): se pide por tramos de ``chunk`` hacia atrás con una pausa.
"""

from __future__ import annotations

import importlib
import os
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

from core.contracts import Instrument
from data.intraday import SESSION_TIMEFRAMES, BarRow, check_timeframe, rows_to_raw
from data.models import DataSourceUnavailableError, RawBar
from data.sessions import SessionCalendar

_BAR_SIZE = {"1h": "1 hour", "30m": "30 mins", "15m": "15 mins"}
# Tramo por petición: IBKR solo da velas de menos de 30 min en tramos de hasta una semana.
_DEFAULT_CHUNK = {"1h": "1 M", "30m": "1 M", "15m": "1 W"}


class HistoryClient(Protocol):
    """Lo mínimo que la fuente necesita de IBKR."""

    def history(self, instrument: Instrument, end: datetime, duration: str, bar_size: str) -> Sequence[BarRow]:
        """Velas de ``bar_size`` antes de ``end`` (UTC), ``duration`` hacia atrás, fechadas por su inicio."""
        ...


class IbAsyncHistoryClient:
    """Cliente real con ``ib_async``: ``IBKR_HOST``/``IBKR_PORT`` como el broker y un ``clientId`` propio."""

    def __init__(self, host: str | None = None, port: int | None = None, client_id: int | None = None) -> None:
        try:
            self._lib: Any = importlib.import_module("ib_async")
        except ImportError as exc:
            raise DataSourceUnavailableError('falta ib_async: ejecuta  pip install -e ".[ibkr]"') from exc
        self._ib: Any = self._lib.IB()
        self._host = host or os.environ.get("IBKR_HOST") or "127.0.0.1"
        self._port = port or int(os.environ.get("IBKR_PORT") or 7497)
        # distinto del clientId del broker para no expulsar su sesión
        self._client_id = client_id or int(os.environ.get("IBKR_CLIENT_ID_DATOS") or 31)
        self._contracts: dict[str, Any] = {}

    def _connect(self) -> None:
        if not self._ib.isConnected():
            try:
                self._ib.connect(self._host, self._port, clientId=self._client_id, timeout=10, readonly=True)
            except Exception as exc:
                raise DataSourceUnavailableError(
                    f"no se pudo conectar a IBKR en {self._host}:{self._port}: {exc}"
                ) from exc

    def history(self, instrument: Instrument, end: datetime, duration: str, bar_size: str) -> Sequence[BarRow]:
        self._connect()
        key = f"{instrument.symbol}|{instrument.currency}"
        if key not in self._contracts:
            qualified = self._ib.qualifyContracts(self._lib.Stock(instrument.symbol, "SMART", instrument.currency))
            if not qualified or qualified[0] is None:
                raise DataSourceUnavailableError(f"IBKR no reconoce {instrument.symbol} ({instrument.currency})")
            self._contracts[key] = qualified[0]
        bars = self._ib.reqHistoricalData(
            self._contracts[key],
            endDateTime=end.astimezone(UTC).strftime("%Y%m%d-%H:%M:%S"),
            durationStr=duration,
            barSizeSetting=bar_size,
            whatToShow="TRADES",
            useRTH=True,
            formatDate=2,
            timeout=60,
        )
        return [
            (b.date, float(b.open), float(b.high), float(b.low), float(b.close), float(b.volume)) for b in bars or []
        ]

    def disconnect(self) -> None:
        if self._ib.isConnected():
            self._ib.disconnect()


class IbkrHistorySource:
    """Velas intradía de IBKR detrás de la interfaz ``DataSource``."""

    name = "ibkr"

    def __init__(
        self,
        sessions: SessionCalendar,
        timeframe: str = "1h",
        *,
        client: HistoryClient | None = None,
        chunk: str | None = None,
        pause_s: float = 2.0,
        sleep: Callable[[float], None] = time.sleep,
        max_requests: int = 400,
    ) -> None:
        check_timeframe(timeframe)
        self._sessions = sessions
        self._timeframe = timeframe
        self._client = client
        self._chunk = chunk or _DEFAULT_CHUNK[timeframe]
        self._pause_s = pause_s
        self._sleep = sleep
        self._max_requests = max_requests
        self.session_timeframe: str | None = timeframe
        self.dropped_off_session = 0

    def _get_client(self) -> HistoryClient:
        if self._client is None:
            self._client = IbAsyncHistoryClient()
        return self._client

    def close(self) -> None:
        """Suelta la conexión con IBKR: el ``clientId`` de datos es uno solo y otra fuente no podría usarlo (326)."""
        disconnect = getattr(self._client, "disconnect", None)
        if callable(disconnect):
            disconnect()

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> list[RawBar]:
        client = self._get_client()
        session = self._sessions.close_for(instrument)
        rows: list[BarRow] = []
        cursor = end.astimezone(UTC)
        oldest = start.astimezone(UTC) - SESSION_TIMEFRAMES[self._timeframe]  # la vela que cierra en ``start``
        for request in range(self._max_requests):
            if request:
                self._sleep(self._pause_s)  # pacing de IBKR
            chunk = list(client.history(instrument, cursor, self._chunk, _BAR_SIZE[self._timeframe]))
            if not chunk:
                break
            if any(row[0].tzinfo is None for row in chunk):
                raise DataSourceUnavailableError("IBKR devolvió velas sin zona horaria: no se pueden fechar")
            rows.extend(chunk)
            earliest = min(row[0] for row in chunk).astimezone(UTC)
            if earliest <= oldest or earliest >= cursor:  # llegamos al inicio, o IBKR no retrocede
                break
            cursor = earliest  # el siguiente tramo termina donde empieza este
        bars, self.dropped_off_session = rows_to_raw(rows, session, self._timeframe)
        return [b for b in bars if start <= b.timestamp <= end]
