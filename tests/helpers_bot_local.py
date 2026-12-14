"""Ayudas de los tests del bot local (S39): procesos falsos y esperas cortas."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any


class FakeProc:
    """Proceso falso: ``poll()`` devuelve ``None`` hasta que se le da un código de salida."""

    _next_pid = 1000

    def __init__(self, code: int | None = None) -> None:
        FakeProc._next_pid += 1
        self.pid = FakeProc._next_pid
        self.code = code
        self.terminated = False
        self.killed = False

    def poll(self) -> int | None:
        return self.code

    def terminate(self) -> None:
        self.terminated = True
        self.code = -15

    def kill(self) -> None:
        self.killed = True
        self.code = -9

    def wait(self, timeout: float | None = None) -> int | None:
        return self.code


class FakePopen:
    """Fábrica de procesos falsos: cada llamada saca el siguiente código de ``codes`` (``None`` = sigue vivo)."""

    def __init__(self, codes: list[int | None]) -> None:
        self.codes = list(codes)
        self.calls: list[list[str]] = []
        self.procs: list[FakeProc] = []

    def __call__(self, command: list[str], **kwargs: Any) -> FakeProc:
        self.calls.append(list(command))
        proc = FakeProc(self.codes.pop(0) if self.codes else None)
        self.procs.append(proc)
        return proc


def wait_until(cond: Callable[[], bool], seconds: float = 3.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return cond()
