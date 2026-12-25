"""El cable de Finnhub: límites del plan gratis, cortes y esperas (sin red; un caso contra un websocket local)."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import pytest

from execution.finnhub_stream import BACKOFF_S, FinnhubStream, Trade, parse_trades


def test_mensajes() -> None:
    row = {"s": "AAPL", "p": 270.5, "v": 100, "t": 1_800_000_000_500, "c": ["1"]}
    text = json.dumps({"type": "trade", "data": [row, {"s": "X"}, {**row, "p": 0}, "mal"]})
    assert parse_trades(text) == [Trade("AAPL", 270.5, 100.0, 1_800_000_000.5)]
    for other in ('{"type":"ping"}', '{"type":"error","msg":"no"}', "basura", "[]"):
        assert parse_trades(other) == []


class Harness:
    def __init__(self, script: Callable[[Any], Iterator[object]], *, rounds: int, max_symbols: int = 50) -> None:
        self.sent: list[tuple[str, str]] = []
        self.waits: list[float] = []
        self.urls: list[str] = []
        self.trades: list[Trade] = []
        self.subscribed: list[str] = []
        self.downs = 0
        self.clock = 0.0
        self.rounds = rounds
        self.script = script
        self.stream = FinnhubStream(
            "clave-secreta", on_trades=self.trades.extend, on_subscribed=self.subscribed.append, on_down=self.down,
            wanted=lambda: self.rounds > 0, max_symbols=max_symbols, connect=self.connect,
            monotonic=lambda: self.clock, wait=self.wait,
        )  # fmt: skip

    def down(self) -> None:
        self.downs += 1

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.clock += seconds
        if self.rounds <= 0:
            self.stream._stop.set()

    @contextmanager
    def connect(self, url: str) -> Iterator[Any]:
        self.urls.append(url)
        self.rounds -= 1
        steps = self.script(self)
        harness = self

        class Socket:
            def send(self, message: str) -> None:
                data = json.loads(message)
                harness.sent.append((data["type"], data["symbol"]))

            def recv(self, timeout: float | None = None) -> str:
                harness.clock += timeout or 0
                item = next(steps)
                if isinstance(item, BaseException):
                    raise item
                return str(item)

        self.rounds += 1  # abierta: hace falta mientras dure
        try:
            yield Socket()
        finally:
            self.rounds -= 1


def test_cambia_la_lista_sin_reconectar_y_nunca_pasa_del_tope() -> None:
    def script(h: Harness) -> Iterator[object]:
        yield '{"type":"trade","data":[{"s":"A","p":1,"v":2,"t":1000}]}'
        h.stream.set_symbols(["B", "D", "E"])
        yield '{"type":"ping"}'
        yield ConnectionError("fin")

    h = Harness(script, rounds=1, max_symbols=2)
    h.stream.set_symbols(["A", "B", "C"])
    h.stream.run()
    assert h.sent == [("subscribe", "A"), ("subscribe", "B"), ("unsubscribe", "A"), ("subscribe", "D")]
    assert h.trades == [Trade("A", 1.0, 2.0, 1.0)] and len(h.urls) == 1 and h.downs == 1


def test_si_la_echan_una_y_otra_vez_espera_cada_vez_mas() -> None:
    def script(h: Harness) -> Iterator[object]:
        yield ConnectionError("https://…token=clave-secreta")

    h = Harness(script, rounds=7)
    h.stream.set_symbols(["A"])
    h.stream.run()
    long_waits = [w for w in h.waits if w >= BACKOFF_S[0]]
    assert long_waits == [*BACKOFF_S, BACKOFF_S[-1], BACKOFF_S[-1]]
    assert h.stream.error == "ConnectionError"  # el tipo, nunca el texto: podría llevar la clave


def test_en_silencio_se_da_por_muerta() -> None:
    def script(h: Harness) -> Iterator[object]:
        while True:
            yield TimeoutError()

    h = Harness(script, rounds=1)
    h.stream.set_symbols(["A"])
    h.stream.run()
    assert h.downs == 1 and h.stream.error == "ConnectionError" and h.clock < 200


def test_contra_un_websocket_de_verdad(monkeypatch: pytest.MonkeyPatch) -> None:
    server_module = pytest.importorskip("websockets.sync.server")
    asked: list[str] = []

    def handler(connection: Any) -> None:
        asked.append(json.loads(connection.recv())["symbol"])
        connection.send('{"type":"ping"}')
        connection.send('{"type":"trade","data":[{"s":"AAPL","p":270.5,"v":10,"t":1800000000000,"c":["1"]}]}')
        connection.recv()  # hasta que cierre el otro

    got = threading.Event()
    trades: list[Trade] = []

    def on_trades(new: Sequence[Trade]) -> None:
        trades.extend(new)
        got.set()

    with server_module.serve(handler, "127.0.0.1", 0) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.socket.getsockname()[1]
        monkeypatch.setattr("execution.finnhub_stream.URL", f"ws://127.0.0.1:{port}")
        monkeypatch.setenv("NO_PROXY", "127.0.0.1")
        stream = FinnhubStream("k", on_trades=on_trades, on_subscribed=lambda s: None, on_down=lambda: None)
        stream.set_symbols(["AAPL"])
        stream.start()
        assert got.wait(10)
        stream.close()
        server.shutdown()
    assert asked == ["AAPL"] and trades[0].price == 270.5
