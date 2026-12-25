"""Competición de bots simulados en la app: la lanza sola cada noche en el ordenador del bot y enseña quién va ganando.

La simulación (``engine.competition``) corre en un proceso aparte, con prioridad baja, solo con la bolsa cerrada, el
ordenador enchufado y memoria libre de sobra; si algo de eso deja de cumplirse, se para y ese día se repite después. No
comparte nada con el motor de verdad: ni candado, ni órdenes, ni avisos al móvil.

Aquí solo se decide cuándo lanzarla, se guarda la lista del día (el motor la sobrescribe cada sesión) y se lee su
resultado.

Ruta: ``GET /competicion``.
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from core.files import read_text
from core.market_calendar import UsMarketCalendar
from engine.competition import Checkpoint, CompetitionConfig, capture_list, market_closed, pending_days
from product_api import recursos
from product_api.bot_local import default_popen, terminate_tree, utf8_env

EVERY_S = 60.0
RETRY = timedelta(hours=1)
MAX_LOG = 1_000_000
START_MB = 900  # memoria libre para empezar (una noche con 90 valores llega a ocupar unos 550)
STOP_MB = 300  # por debajo se para: la app, el motor e IB Gateway la necesitan antes


def machine_problem(needed_mb: int) -> str | None:
    """Por qué este ordenador no está para trabajo extra, o ``None`` si puede."""
    if recursos.on_battery():
        return "En pausa: el ordenador está sin enchufar."
    free = recursos.free_memory_mb()
    if free is not None and free < needed_mb:
        return f"En pausa: queda poca memoria libre ({free} MB)."
    return None


def command() -> list[str]:
    """Empaquetado, ``sys.executable`` es el servidor de la app, que acepta ``-m`` como Python."""
    return [sys.executable, "-m", "engine.competition"]


def _low_priority(kwargs: dict[str, Any]) -> dict[str, Any]:
    """En Windows, por debajo de lo normal: el motor y la app van antes."""
    if sys.platform.startswith("win"):  # pragma: no cover - solo Windows
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0
        )
    return kwargs


class CompetitionRunner:
    """Bucle que guarda las listas del día y, con la bolsa cerrada y sesiones pendientes, lanza la simulación."""

    def __init__(
        self,
        home: Path,
        active: Callable[[], bool],
        *,
        load: Callable[[], CompetitionConfig] = CompetitionConfig.from_config,
        record_path: Callable[[], Path] | None = None,
        popen: Callable[..., Any] = default_popen,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        machine: Callable[[int], str | None] = machine_problem,
    ) -> None:
        self.home = home
        self.root = home / "engine_state" / "paper"
        self.log_path = home / "engine_state" / "logs" / "competicion.log"
        self._active = active
        self._load = load
        self._record_path = record_path or self._live_record
        self._popen = popen
        self._now = now
        self._machine = machine
        self._calendar = UsMarketCalendar()
        self._proc: Any = None
        self._next_try: datetime | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self.problem: str | None = None

    def _live_record(self) -> Path:
        from engine.live import LiveConfig

        return self.home / LiveConfig.from_config().realtime.record_path

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _pending(self, config: CompetitionConfig, now: datetime) -> bool:
        points = (Checkpoint.load(p.folder(self.root), config.capital) for p in config.profiles)
        return any(pending_days(point.last_day, now, self._calendar, self.root) for point in points)

    def tick(self) -> bool:
        """Una vuelta. ``True`` si ha lanzado la simulación."""
        with self._lock:
            if self._stop.is_set():
                return False
            now = self._now()
            if self.running:
                self._watch(now)
                return False
            if self._proc is not None:  # acaba de terminar
                code, self._proc = self._proc.poll(), None
                self.problem = None if code == 0 else "La última simulación no terminó. Se reintenta sola."
                self._next_try = None if code == 0 else now + RETRY
            if not self._active():
                return False
            config = self._load()
            if not config.active:
                return False
            capture_list(self._record_path(), self.root)
            if self._next_try is not None and now < self._next_try:
                return False
            if not market_closed(now, self._calendar) or not self._pending(config, now):
                return False
            self.problem = self._machine(START_MB)
            if self.problem is not None:
                return False
            self._launch(now)
            return True

    def _watch(self, now: datetime) -> None:
        """Con la simulación en marcha: la para si va a empezar el día del motor o el ordenador ya no puede."""
        reason = self._machine(STOP_MB)
        if reason is None and market_closed(now, self._calendar):
            return
        terminate_tree(self._proc)
        self._proc = None
        self.problem = reason or "En pausa hasta el cierre de la bolsa."
        self._next_try = now + RETRY

    def _launch(self, now: datetime) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        fresh = self.log_path.exists() and self.log_path.stat().st_size > MAX_LOG
        with self.log_path.open("wb" if fresh else "ab") as log:
            log.write(f"\n--- {now.isoformat(timespec='seconds')}\n".encode())
            log.flush()
            self._proc = self._popen(
                command(), **_low_priority({"cwd": self.home, "env": utf8_env(), "stdout": log, "stderr": log})
            )

    def start(self, every: float = EVERY_S) -> threading.Thread:
        def loop() -> None:
            while not self._stop.wait(every):
                try:
                    self.tick()
                except Exception as exc:  # la competición nunca debe afectar al bot ni a la app
                    self.problem = f"No se ha podido lanzar la simulación: {exc}"
                    self._next_try = self._now() + RETRY

        thread = threading.Thread(target=loop, name="competicion", daemon=True)
        thread.start()
        return thread

    def shutdown(self) -> None:
        """Al cerrar la app (o al actualizarse): lo que esté a medias se repite entero la próxima vez."""
        self._stop.set()
        with self._lock:
            terminate_tree(self._proc)

    def estado(self) -> dict[str, Any]:
        """Lo que enseña la app."""
        try:
            config = self._load()
        except (OSError, ValueError) as exc:
            return {
                "encendida": False,
                "simulando": False,
                "problema": f"Configuración: {exc}",
                "clasificacion": None,
                "versiones": [],
            }
        board = None
        with contextlib.suppress(OSError, ValueError):
            board = json.loads(read_text(self.root / "clasificacion.json"))
        return {
            "encendida": config.active and self._active(),
            "simulando": self.running,
            "problema": self.problem,
            "clasificacion": board,
            "versiones": [{"id": p.name, "nombre": p.label or p.name, "que_cambia": p.about} for p in config.profiles],
        }


def add_routes(app: FastAPI, runner: CompetitionRunner, deps: Sequence[Any]) -> None:
    @app.get("/competicion", dependencies=list(deps))
    def competicion() -> dict[str, Any]:
        return runner.estado()
