"""Operaciones de bolsa en directo por el canal gratuito de Finnhub (websocket).

Límites del plan gratuito, que aquí no se superan nunca:

- UNA conexión por clave. Solo la abre el motor en bucle; si se corta, se espera cada vez más (``BACKOFF_S``) antes de
  volver, y la espera no se olvida hasta que la conexión aguanta ``HEALTHY_S``: dos programas con la misma clave se
  echarían el uno al otro sin parar.
- 50 símbolos a la vez (``MAX_SYMBOLS``). Los demás siguen con Yahoo.
- Las altas y bajas de símbolos se mandan espaciadas (``PACE_S``).

Es solo el cable: recibe, entrega cada operación a ``on_trades`` y avisa de cada corte con ``on_down``. Quien hace velas
con ellas y decide si valen es ``engine.live_bars``. Solo se conecta cerca de la sesión (``wanted``).

La clave va en la dirección de la conexión, así que de un fallo solo se guarda su tipo, nunca su texto.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager
from typing import Any, NamedTuple, Protocol

URL = "wss://ws.finnhub.io"
MAX_SYMBOLS = 50
PACE_S = 0.05
SILENCE_S = 90.0  # sin ningún mensaje (ni el latido de Finnhub) en este tiempo, la conexión está muerta
HEALTHY_S = 120.0
BACKOFF_S = (5.0, 15.0, 60.0, 120.0, 300.0)
POLL_S = 1.0


class Trade(NamedTuple):
    symbol: str
    price: float
    volume: float
    at: float  # hora de la operación (segundos UTC)


class Socket(Protocol):
    def send(self, message: str) -> None: ...

    def recv(self, timeout: float | None = None) -> str | bytes: ...


Connect = Callable[[str], AbstractContextManager[Any]]


def _connect(url: str) -> AbstractContextManager[Any]:  # pragma: no cover - red real
    from websockets.sync.client import connect

    connection: AbstractContextManager[Any] = connect(url, open_timeout=15, close_timeout=5)
    return connection


def parse_trades(message: str | bytes) -> list[Trade]:
    """Operaciones de un mensaje de Finnhub; vacío si es un latido, un aviso o algo que no se entiende."""
    try:
        data = json.loads(message)
    except ValueError:
        return []
    if not isinstance(data, dict) or data.get("type") != "trade" or not isinstance(data.get("data"), list):
        return []
    out: list[Trade] = []
    for row in data["data"]:
        try:
            trade = Trade(str(row["s"]), float(row["p"]), float(row.get("v") or 0.0), float(row["t"]) / 1000.0)
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if 0 < trade.price < float("inf") and 0 <= trade.volume < float("inf"):
            out.append(trade)
    return out


class FinnhubStream:
    """Hilo que mantiene la conexión. ``set_symbols`` cambia la lista sin reconectar."""

    def __init__(
        self,
        key: str,
        *,
        on_trades: Callable[[Sequence[Trade]], None],
        on_subscribed: Callable[[str], None],
        on_down: Callable[[], None],
        wanted: Callable[[], bool] = lambda: True,
        max_symbols: int = MAX_SYMBOLS,
        connect: Connect | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wait: Callable[[float], object] | None = None,
    ) -> None:
        if not key:
            raise ValueError("falta la clave de Finnhub")
        self._key = key
        self._on_trades, self._on_subscribed, self._on_down = on_trades, on_subscribed, on_down
        self._wanted = wanted
        self._max = min(max_symbols, MAX_SYMBOLS)
        self._connect = connect or _connect
        self._monotonic = monotonic
        self._stop = threading.Event()
        self._wait = wait or self._stop.wait
        self._lock = threading.Lock()
        self._symbols: tuple[str, ...] = ()
        self._thread: threading.Thread | None = None
        self.error: str | None = None  # tipo del último fallo (sin textos: podrían llevar la clave)

    def set_symbols(self, symbols: Iterable[str]) -> None:
        with self._lock:
            self._symbols = tuple(dict.fromkeys(symbols))[: self._max]

    def symbols(self) -> tuple[str, ...]:
        with self._lock:
            return self._symbols

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self.run, name="finnhub", daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)

    def _needed(self) -> bool:
        return not self._stop.is_set() and bool(self.symbols()) and self._wanted()

    def run(self) -> None:
        failures = 0
        while not self._stop.is_set():
            if not self._needed():
                self._wait(POLL_S)
                continue
            began = self._monotonic()
            try:
                with self._connect(f"{URL}?token={self._key}") as socket:
                    self._listen(socket)
                self.error = None  # se cerró porque ya no hacía falta
                failures = 0
                continue
            except Exception as exc:  # red, clave rechazada, falta la librería...: Yahoo cubre mientras tanto
                self.error = type(exc).__name__
            finally:
                self._on_down()
            if self._monotonic() - began >= HEALTHY_S:
                failures = 0
            self._wait(BACKOFF_S[min(failures, len(BACKOFF_S) - 1)])
            failures += 1

    def _listen(self, socket: Socket) -> None:
        active: list[str] = []
        heard = self._monotonic()
        while self._needed():
            target = self.symbols()
            if set(target) != set(active):
                # Primero las bajas: así nunca hay más de los permitidos a la vez.
                for symbol in [s for s in active if s not in target]:
                    self._send(socket, "unsubscribe", symbol)
                    active.remove(symbol)
                for symbol in [s for s in target if s not in active]:
                    self._send(socket, "subscribe", symbol)
                    active.append(symbol)
                    self._on_subscribed(symbol)
            try:
                message = socket.recv(timeout=POLL_S)
            except TimeoutError:
                if self._monotonic() - heard > SILENCE_S:
                    raise ConnectionError("Finnhub en silencio") from None
                continue
            heard = self._monotonic()
            self.error = None
            trades = parse_trades(message)
            if trades:
                self._on_trades(trades)

    def _send(self, socket: Socket, kind: str, symbol: str) -> None:
        socket.send(json.dumps({"type": kind, "symbol": symbol}))
        self._wait(PACE_S)
