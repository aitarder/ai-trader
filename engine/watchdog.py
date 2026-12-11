"""Vigilante del bucle del motor: si un paso se queda colgado, termina el proceso para que lo relance su lanzador.

Caso real (9 dic, Surface): el ordenador se suspendió en mitad de un paso y, al despertar, una descarga quedó
esperando para siempre en una conexión medio cerrada. El proceso seguía vivo, sin errores y sin dar pasos, así que
``motor.bat`` (o ``arrancar_motor.sh`` en Docker) no podía relanzarlo.

El bucle llama a :meth:`Watchdog.beat` en cada vuelta y durante la espera. Un hilo aparte comprueba cada
``check_every`` segundos; si pasan más de ``timeout`` segundos sin latido, avisa en stderr y sale con
``EXIT_HUNG`` (``os._exit``: un hilo colgado en una llamada de red no deja salir de otra forma). Al salir así no
hay orden a medias: el broker y el libro se concilian al arrancar, como tras cualquier otro corte.

Si el propio hilo vigilante se retrasa mucho entre dos comprobaciones (el ordenador estaba suspendido), no culpa al
bucle de esa pausa: vuelve a contar desde ese momento.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable
from datetime import timedelta

EXIT_HUNG = 75  # distinto de 2 (configuración) y 4 (descuadre): el lanzador lo relanza


def watchdog_timeout(interval: timedelta) -> float:
    """Segundos sin latido antes de dar el bucle por colgado: 4 intervalos y nunca menos de 20 min."""
    return max(4 * interval.total_seconds(), 20 * 60.0)


class Watchdog:
    """Cuenta el tiempo desde el último latido con un reloj monótono (inyectable en los tests)."""

    def __init__(
        self,
        timeout: float,
        *,
        check_every: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        on_hung: Callable[[float], None] | None = None,
    ) -> None:
        if timeout <= 0 or check_every <= 0:
            raise ValueError("watchdog: timeout y check_every deben ser positivos")
        self.timeout = timeout
        self.check_every = check_every
        self._clock = clock
        self._on_hung = on_hung or _exit_hung
        self._last_beat = clock()
        self._last_check = self._last_beat
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def beat(self) -> None:
        with self._lock:
            self._last_beat = self._clock()

    def check(self) -> bool:
        """Una comprobación. Devuelve ``True`` (y llama a ``on_hung``) si el bucle está colgado."""
        now = self._clock()
        with self._lock:
            gap = now - self._last_check
            self._last_check = now
            if gap > 3 * self.check_every:
                # El vigilante tampoco ha corrido: el equipo estaba suspendido. Se cuenta desde ahora.
                self._last_beat = now
                return False
            silent = now - self._last_beat
        if silent > self.timeout:
            self._on_hung(silent)
            return True
        return False

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self.check_every):
            if self.check():
                return


def _exit_hung(silent: float) -> None:
    print(
        f"VIGILANTE: el motor lleva {silent / 60:.0f} min sin dar pasos (colgado, p. ej. una descarga tras "
        f"suspender el equipo). Se sale con código {EXIT_HUNG} para que el lanzador lo relance.",
        file=sys.stderr,
        flush=True,
    )
    os._exit(EXIT_HUNG)
