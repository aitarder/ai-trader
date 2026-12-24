"""«Este ordenador es el bot» (bloque S39): el servidor de la app arranca, vigila y relanza el motor.

Hoy, montar el bot en la Surface se hace a mano (``servidor/windows/*.bat``, Programador de tareas). Aquí está lo
mismo, pero desde la app y sin quitar nada de lo anterior (los scripts siguen valiendo como alternativa):

- :class:`Supervisor`: lanza un proceso hijo (el motor ``engine.live --bucle`` o IB Gateway), lo vigila y lo relanza
  si se cae, igual que ``motor.bat``: espera 60 s y vuelve a lanzar, salvo las paradas que necesitan a una persona
  (código 2 = configuración, 4 = descuadre de posiciones con IBKR). El vigilante del PR #107
  (``engine/watchdog.py``) sigue dentro del motor: si un paso se cuelga, el motor sale con 75 y este gestor lo relanza.
- :class:`KeepAwake`: evita la suspensión del equipo mientras el motor opera (Windows ``SetThreadExecutionState``,
  Mac ``caffeinate``, Linux ``systemd-inhibit`` si existe).
- :class:`BotLocalConfig`: ``<carpeta de datos>/bot_local.json`` (modo «este ordenador es el bot», mantener despierto…).
- :class:`BotLocalService`: junta todo y es lo que usan las rutas (``bot_local_routes.py``) y el servidor de la app.

Solo paper: si el puerto de IBKR del ``.env`` es de dinero real (``REAL_MONEY_PORTS``) el motor no se arranca.
Todo lo que toca el sistema (procesos, hilos, API de Windows) es inyectable para los tests.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.files import write_text
from execution.settings import REAL_MONEY_PORTS

EXIT_CONFIG = 2  # configuración: hace falta una persona
EXIT_MISMATCH = 4  # descuadre de posiciones con IBKR al arrancar: hace falta una persona
HUMAN_EXITS: frozenset[int] = frozenset({EXIT_CONFIG, EXIT_MISMATCH})
RELAUNCH_SECONDS = 60.0
UTF8_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}

# Estados de un proceso vigilado (los textos para el usuario los pone la app).
STOPPED = "parado"
WAITING = "esperando"
RUNNING = "en_marcha"
RELAUNCHING = "relanzando"
NEEDS_HUMAN = "necesita_persona"

Popen = Callable[..., Any]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def utf8_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Entorno para los hijos con salida UTF-8 (la consola de Windows usa cp1252 y rompe con «→»)."""
    return {**(os.environ if base is None else base), **UTF8_ENV}


def engine_command() -> list[str]:
    """``python -m engine.live --bucle``. Empaquetado, ``sys.executable`` es el sidecar, que acepta ``-m``."""
    return [sys.executable, "-m", "engine.live", "--bucle"]


def terminate_tree(proc: Any, timeout: float = 10.0) -> None:
    """Para un proceso (y, con procesos reales, a sus hijos) con educación y, si no responde, a la fuerza.

    Con un objeto que no es un ``subprocess.Popen`` (los falsos de los tests) solo usa su ``terminate``/``kill``.
    """
    if proc is None or proc.poll() is not None:
        return
    real = isinstance(proc, subprocess.Popen)
    try:
        if real and sys.platform.startswith("win"):  # pragma: no cover - solo Windows
            subprocess.run(  # noqa: S603 - programa fijo
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        elif real:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                proc.terminate()
        else:
            proc.terminate()
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        if real and not sys.platform.startswith("win"):
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        proc.kill()
    except (OSError, ValueError):
        pass


def default_popen(*args: Any, **kwargs: Any) -> Any:  # pragma: no cover - procesos reales
    """``subprocess.Popen`` sin ventana de consola en Windows y en su propio grupo en Mac y Linux.

    Sin heredar la entrada estándar: en Windows, crear un proceso que la hereda se cuelga mientras otro hilo la lee
    (``sidecar.watch_input``)."""
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    if sys.platform.startswith("win"):
        kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0))
    else:
        kwargs.setdefault("start_new_session", True)
    return subprocess.Popen(*args, **kwargs)  # noqa: S603


def tail_file(path: Path, lines: int = 200, max_bytes: int = 200_000) -> list[str]:
    """Últimas ``lines`` líneas de un log (lee solo el final del archivo)."""
    if not path.exists():
        return []
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            data = handle.read()
    except OSError:
        return []
    text = data.decode("utf-8", "replace")
    return list(deque(text.splitlines(), maxlen=max(1, lines)))


# --- supervisor ----------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class SupervisorSpec:
    """Qué lanzar y cómo vigilarlo."""

    name: str
    command: Callable[[], Sequence[str]]
    cwd: Path
    log: Path
    env: Callable[[], dict[str, str]] = utf8_env
    wait_for: Callable[[], str | None] = lambda: None  # motivo de espera, o None si ya se puede lanzar
    no_relaunch: frozenset[int] = HUMAN_EXITS
    relaunch_after: float = RELAUNCH_SECONDS
    poll: float = 0.5
    wait_poll: float = 10.0
    # Vivo pero sin servicio (16-12: IB Gateway se quedó en el inicio de sesión con «Unrecognized Username or
    # Password» de 8:02 a 11:26 y nadie lo relanzó, porque el proceso seguía vivo). Si ``serving`` dice que no durante
    # ``stuck_after`` segundos seguidos, se termina el proceso y se relanza como si se hubiera caído. Como mucho
    # ``max_stuck_restarts`` veces cada 24 h (cada intento fallido de entrar cuenta en IBKR); después, una persona.
    serving: Callable[[], bool] | None = None
    stuck_after: float = 600.0
    stuck_check_every: float = 60.0
    max_stuck_restarts: int = 3
    # 21-12: IBKR frenó los inicios de sesión («Authenticating (trying for another 18 seconds)...») de 00:07 a 01:45.
    # Los 3 relanzamientos se gastaron en 33 min (uno por minuto) y el Gateway quedó parado hasta que se reabrió la
    # app. Ahora: espera creciente entre relanzamientos seguidos sin servicio (el último valor se repite; vacío =
    # ``relaunch_after``), y solo cuentan para el tope los que ``stuck_counts`` diga (p. ej. contraseña rechazada,
    # que sí puede bloquear la cuenta). Con el tope agotado no se queda parado para siempre: espera a que se libere
    # un hueco de la ventana de 24 h (o a que una persona pulse Arrancar) y vuelve a intentarlo.
    stuck_backoff: tuple[float, ...] = ()
    stuck_counts: Callable[[], bool] = lambda: True
    # ``serving`` ya dice que sí antes de lanzar nada: hay otro abierto que no es hijo nuestro (IB Gateway sigue vivo al
    # actualizar la app). No se lanza un segundo, pero se vigila: si deja de dar servicio ``stuck_after`` segundos
    # seguidos, se lanza el nuestro. Antes nadie lo vigilaba y, si se cerraba, el motor se quedaba esperando.
    adopt_running: bool = False


STUCK_WINDOW_SECONDS = 86_400.0  # ventana del tope de relanzamientos por estar sin servicio
STEADY_SECONDS = 1_800.0  # en marcha este rato = arrancó bien: la siguiente caída no cuenta como «seguida»


@dataclass(slots=True)
class _Run:
    """Una vigilancia, de ``start`` a ``stop``: su aviso de parar y el proceso que ha lanzado ella.

    Cada arranque tiene la suya: ``stop`` no espera para siempre al hilo, y si el anterior seguía ocupado al volver a
    arrancar, con un aviso compartido volvía a la vida y lanzaba un segundo motor.
    """

    stop: threading.Event = field(default_factory=threading.Event)
    proc: Any = None


class Supervisor:
    """Lanza un proceso, lo vigila y lo relanza. Un hilo propio por proceso; ``stop()`` lo para todo."""

    def __init__(
        self,
        spec: SupervisorSpec,
        *,
        popen: Popen = default_popen,
        terminate: Callable[[Any], None] = terminate_tree,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.spec = spec
        self._popen = popen
        self._terminate = terminate
        self._clock = clock
        self._stuck_restarts: list[float] = []  # cuándo se relanzó por estar sin servicio (reloj de ``clock``)
        self._stuck_note: str | None = None  # por qué terminó el último proceso, si lo terminó la vigilancia
        self._stuck_gave_up = False
        self._stuck_streak = 0  # relanzamientos seguidos por estar sin servicio (vuelve a 0 al dar servicio)
        self._lock = threading.RLock()
        self._run = _Run()
        self._wake = threading.Event()  # una persona pulsa Arrancar mientras espera tras agotar el tope
        self._thread: threading.Thread | None = None
        self._state = STOPPED
        self._detail = "Parado."
        self._since = _now()
        self._launches = 0
        self._streak = 0  # caídas seguidas sin haber aguantado STEADY_SECONDS en marcha
        self._last_code: int | None = None

    # --- estado ---------------------------------------------------------------------------------------------------

    def _set(self, state: str, detail: str, run: _Run | None = None) -> None:
        with self._lock:
            if run is not None and run.stop.is_set():
                return  # el hilo de una vigilancia ya parada: lo que se enseña es «Parado» (o la siguiente)
            # ``desde`` = desde cuándo está así. Al esperar a IBKR se pasa por aquí cada 10 s: si se renovara cada vez,
            # el aviso al móvil de «lleva 10 min sin poder arrancar» no saldría nunca.
            if state != self._state:
                self._since = _now()
            self._state, self._detail = state, detail

    def _note(self, text: str) -> None:
        """Una línea en el log del proceso (el mismo archivo donde escribe el hijo)."""
        try:
            self.spec.log.parent.mkdir(parents=True, exist_ok=True)
            with self.spec.log.open("ab") as handle:
                handle.write(f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {text}\n".encode())
        except OSError:
            pass

    @property
    def running(self) -> bool:
        """¿Hay un hilo vigilando (aunque el hijo esté esperando para relanzarse)?"""
        thread = self._thread
        return thread is not None and thread.is_alive()

    def status(self) -> dict[str, Any]:
        with self._lock:
            pid = getattr(self._alive_child(self._run), "pid", None)
            return {
                "estado": self._state,
                "detalle": self._detail,
                "pid": pid,
                "desde": self._since,
                "lanzamientos": self._launches,
                "caidas_seguidas": self._streak,
                "ultimo_codigo": self._last_code,
                "vigilando": self.running,
            }

    # --- control --------------------------------------------------------------------------------------------------

    def start(self) -> bool:
        """Empieza a vigilar y lanzar. ``False`` si ya estaba en marcha."""
        with self._lock:
            if self.running:
                if self._state == NEEDS_HUMAN:  # esperando tras agotar el tope: se relanza ya
                    self._wake.set()
                    return True
                return False
            self._run = _Run()
            self._wake.clear()
            self._stuck_note, self._stuck_gave_up, self._stuck_streak, self._streak = None, False, 0, 0
            self._set(WAITING, "Arrancando…")
            self._thread = threading.Thread(
                target=self._loop, args=(self._run,), name=f"vigilar-{self.spec.name}", daemon=True
            )
            self._thread.start()
            return True

    def stop(self, timeout: float = 15.0) -> None:
        run = self._run
        run.stop.set()
        self._terminate(run.proc)
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)
        with self._lock:
            self._thread = None
        self._set(STOPPED, "Parado desde la app.")
        self._note(f"{self.spec.name}: parado desde la app")

    def restart(self) -> None:
        self.stop()
        self.start()

    # --- el hilo vigilante ----------------------------------------------------------------------------------------

    def _loop(self, run: _Run) -> None:
        """El hilo vigilante. Un error inesperado (p. ej. sin memoria) no lo mata: sin él nadie relanzaría el motor."""
        while not run.stop.is_set():
            try:
                return self._supervise(run)
            except Exception as exc:
                self._note(f"{self.spec.name}: error al vigilar ({type(exc).__name__}: {exc}); se sigue vigilando")
                run.stop.wait(self.spec.relaunch_after)

    def _supervise(self, run: _Run) -> None:
        while not run.stop.is_set():
            reason = self._safe_wait_for()
            if reason:
                self._set(WAITING, reason, run)
                run.stop.wait(self.spec.wait_poll)
                continue
            if self.spec.adopt_running and self._already_serving():
                self._watch_adopted(run)
                continue
            if run.stop.is_set():  # la comprobación de antes puede tardar
                return
            proc = self._alive_child(run) or self._launch(run)
            if proc is None:
                if self._state == NEEDS_HUMAN:
                    return
                run.stop.wait(self.spec.relaunch_after)
                continue
            started = self._clock()
            code = self._watch(proc, run)
            self._streak = 1 if self._clock() - started >= STEADY_SECONDS else self._streak + 1
            if run.stop.is_set():
                # ``stop`` pudo llegar mientras se lanzaba, sin proceso aún que terminar: que no quede huérfano (dos
                # motores a la vez).
                self._terminate(proc)
                return
            self._last_code = code
            stuck, self._stuck_note = self._stuck_note, None
            if self._stuck_gave_up:
                self._stuck_gave_up = False
                wait = self._until_free_slot()
                resume = time.time() + wait
                msg = (
                    f"{self.spec.name} no da servicio tras {len(self._stuck_restarts)} relanzamientos en 24 h "
                    "(p. ej. IBKR rechaza el usuario o la contraseña): no se reintenta antes para no bloquear la "
                    f"cuenta. Se reintenta solo a las {datetime.fromtimestamp(resume).strftime('%H:%M')}, "
                    "o antes si una persona pulsa Arrancar."
                )
                self._note(msg)
                self._set(NEEDS_HUMAN, msg, run)
                if self._pause(wait, run):
                    self._stuck_streak = 0
                continue
            if stuck is not None:
                wait = self._stuck_wait()
                self._note(f"{stuck}; se relanza en {wait:g} segundos")
                self._set(RELAUNCHING, f"{stuck}; se relanza en {wait:g} s.", run)
                run.stop.wait(wait)
                continue
            if code in self.spec.no_relaunch:
                msg = (
                    f"{self.spec.name} se ha parado (código {code}): hace falta una persona. "
                    "Mira el registro, arregla lo que dice y pulsa Arrancar."
                )
                self._note(msg)
                self._set(NEEDS_HUMAN, msg, run)
                return
            wait = self.spec.relaunch_after
            self._note(f"{self.spec.name} terminó con código {code}; se relanza en {wait:g} segundos")
            self._set(RELAUNCHING, f"Terminó con código {code}; se relanza en {wait:g} s.", run)
            run.stop.wait(wait)

    def _stuck_wait(self) -> float:
        """Espera antes del relanzamiento n.º ``_stuck_streak`` seguido por estar sin servicio."""
        backoff = self.spec.stuck_backoff
        if not backoff:
            return self.spec.relaunch_after
        return backoff[min(self._stuck_streak, len(backoff)) - 1]

    def _until_free_slot(self) -> float:
        """Segundos hasta que el relanzamiento más antiguo salga de la ventana de 24 h (al menos ``relaunch_after``)."""
        if not self._stuck_restarts:
            return self.spec.relaunch_after
        left = min(self._stuck_restarts) + STUCK_WINDOW_SECONDS - self._clock()
        return max(left, self.spec.relaunch_after)

    def _pause(self, seconds: float, run: _Run) -> bool:
        """Espera ``seconds`` o hasta Parar/Arrancar. ``True`` si la despertó una persona con Arrancar."""
        end = time.monotonic() + seconds
        while not run.stop.is_set() and not self._wake.is_set():
            left = end - time.monotonic()
            if left <= 0:
                break
            run.stop.wait(min(left, 1.0))
        woke = self._wake.is_set()
        self._wake.clear()
        return woke

    def _safe_wait_for(self) -> str | None:
        try:
            return self.spec.wait_for()
        except Exception as exc:  # una comprobación rota no debe matar al vigilante
            return f"No puedo comprobar si se puede arrancar: {exc}"

    def _already_serving(self) -> bool:
        try:
            return self.spec.serving is not None and bool(self.spec.serving())
        except Exception:  # sin poder comprobarlo, se lanza el nuestro como siempre
            return False

    @staticmethod
    def _alive_child(run: _Run) -> Any:
        """El proceso que ya lanzó esta vigilancia, si sigue vivo (p. ej. tras un error al vigilarlo)."""
        return run.proc if run.proc is not None and run.proc.poll() is None else None

    def _watch_adopted(self, run: _Run) -> None:
        """Vigila un servicio que ya estaba abierto y no hemos lanzado, hasta que se pide parar o lleva ``stuck_after``
        sin responder (un corte corto no cuenta: IB Gateway se reinicia solo cada día)."""
        spec = self.spec
        self._note(f"{spec.name}: ya estaba abierto; no se lanza otro, se vigila")
        self._set(RUNNING, "Ya estaba abierto: se vigila.", run)
        down_since: float | None = None
        while not run.stop.is_set():
            run.stop.wait(spec.stuck_check_every)
            if self._already_serving():
                down_since = None
                continue
            now = self._clock()
            if down_since is None:
                down_since = now
            elif now - down_since >= spec.stuck_after:
                self._note(f"{spec.name}: el que ya estaba abierto lleva {spec.stuck_after / 60:g} min sin responder")
                return

    def _launch(self, run: _Run) -> Any:
        """El proceso lanzado, o ``None``: el estado dice si se reintenta (fallo pasajero) o hace falta una persona."""
        try:
            command = list(self.spec.command())
            self.spec.log.parent.mkdir(parents=True, exist_ok=True)
            with self.spec.log.open("ab") as log:
                self._note(f"{self.spec.name}: arranca ({' '.join(command)})")
                proc = self._popen(
                    command,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    cwd=str(self.spec.cwd),
                    env=self.spec.env(),
                )
        except OSError as exc:
            # Registro abierto por otro programa, «el archivo de paginación es demasiado pequeño»...: se pasa solo. Si
            # falta el programa o su carpeta, no.
            passing = not isinstance(exc, FileNotFoundError | NotADirectoryError)
            self._not_launched(exc, RELAUNCHING if passing else NEEDS_HUMAN, run)
            return None
        except Exception as exc:
            self._not_launched(exc, NEEDS_HUMAN, run)
            return None
        with self._lock:
            run.proc = proc
            self._launches += 1
        self._set(RUNNING, "En marcha.", run)
        return proc

    def _not_launched(self, exc: Exception, state: str, run: _Run) -> None:
        msg = f"No se ha podido arrancar {self.spec.name}: {exc}"
        if state == RELAUNCHING:
            msg += f"; se reintenta en {self.spec.relaunch_after:g} s."
        self._note(msg)
        self._set(state, msg, run)

    def _watch(self, proc: Any, run: _Run) -> int | None:
        spec = self.spec
        down_since: float | None = self._clock()  # recién lanzado: aún no da servicio
        next_check = self._clock() + spec.stuck_check_every
        ended = False  # ya se pidió terminarlo por estar sin servicio
        while not run.stop.is_set():
            code = proc.poll()
            if code is not None:
                return int(code)
            if spec.serving is not None and not ended and self._clock() >= next_check:
                now = self._clock()
                next_check = now + spec.stuck_check_every
                if self._safe_serving():
                    down_since = None
                    self._stuck_streak = 0
                elif down_since is None:
                    down_since = now
                elif now - down_since >= spec.stuck_after:
                    self._end_stuck(proc, now)
                    ended = True
            run.stop.wait(spec.poll)
        return None

    def _safe_serving(self) -> bool:
        assert self.spec.serving is not None
        try:
            return bool(self.spec.serving())
        except Exception:  # una comprobación rota no debe matar al proceso: se da por bueno
            return True

    def _end_stuck(self, proc: Any, now: float) -> None:
        """Termina un proceso vivo que lleva ``stuck_after`` sin servicio; ``_loop`` decide si se relanza."""
        spec = self.spec
        self._stuck_restarts = [t for t in self._stuck_restarts if now - t < STUCK_WINDOW_SECONDS]
        minutes = spec.stuck_after / 60
        try:
            counts = bool(spec.stuck_counts())
        except Exception:  # sin saber la causa, se cuenta (lo prudente con la cuenta de IBKR)
            counts = True
        if counts and len(self._stuck_restarts) >= spec.max_stuck_restarts:
            self._stuck_gave_up = True
            self._note(f"{spec.name} lleva {minutes:g} min vivo sin dar servicio y ya no quedan reintentos: se para")
        else:
            self._stuck_streak += 1
            if counts:
                self._stuck_restarts.append(now)
                tally = f"reintento {len(self._stuck_restarts)} de {spec.max_stuck_restarts} en 24 h"
            else:
                tally = f"reintento seguido n.º {self._stuck_streak} (no cuenta para el tope)"
            self._stuck_note = (
                f"{spec.name} llevaba {minutes:g} min vivo sin dar servicio (p. ej. sin entrar en IBKR); {tally}"
            )
            self._note(f"{self._stuck_note}: se termina")
        self._terminate(proc)


# --- que no se duerma el equipo -----------------------------------------------------------------------------------

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001


def _windows_execution_state(flags: int) -> int:  # pragma: no cover - solo Windows
    import ctypes

    return int(ctypes.windll.kernel32.SetThreadExecutionState(flags))  # type: ignore[attr-defined,unused-ignore]


class KeepAwake:
    """Evita que el equipo se suspenda mientras el motor opera. Apagado y encendido son idempotentes."""

    def __init__(
        self,
        *,
        platform: str | None = None,
        popen: Popen = default_popen,
        which: Callable[[str], str | None] = shutil.which,
        windows_state: Callable[[int], int] = _windows_execution_state,
    ) -> None:
        self.platform = sys.platform if platform is None else platform
        self._popen = popen
        self._which = which
        self._windows_state = windows_state
        self._lock = threading.Lock()
        self._child: Any = None
        self._thread: threading.Thread | None = None
        self._release = threading.Event()
        self.method: str | None = None

    @property
    def active(self) -> bool:
        return self.method is not None

    def info(self) -> dict[str, Any]:
        return {"activo": self.active, "metodo": self.method}

    def enable(self) -> str | None:
        """Activa el bloqueo. Devuelve el método usado, o ``None`` si este sistema no tiene ninguno."""
        with self._lock:
            if self.method is not None:
                return self.method
            if self.platform.startswith("win"):
                self._enable_windows()
            elif self.platform == "darwin":
                self._enable_child("caffeinate", ["caffeinate", "-i", "-s", "-w", str(os.getpid())], "caffeinate")
            else:
                self._enable_child(
                    "systemd-inhibit",
                    [
                        "systemd-inhibit",
                        "--what=sleep:idle",
                        "--who=AI Trader",
                        "--why=El bot esta operando",
                        "--mode=block",
                        "sleep",
                        "infinity",
                    ],
                    "systemd-inhibit",
                )
            return self.method

    def disable(self) -> None:
        with self._lock:
            if self.method is None:
                return
            if self._thread is not None:
                self._release.set()
                self._thread.join(5)
                self._thread = None
            if self._child is not None:
                terminate_tree(self._child, 3)
                self._child = None
            self.method = None

    def _enable_windows(self) -> None:
        ready = threading.Event()
        self._release.clear()

        def hold() -> None:  # el estado de ejecución es por hilo: este hilo lo mantiene hasta soltar
            self._windows_state(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
            ready.set()
            self._release.wait()
            self._windows_state(ES_CONTINUOUS)

        self._thread = threading.Thread(target=hold, name="mantener-despierto", daemon=True)
        self._thread.start()
        ready.wait(5)
        self.method = "SetThreadExecutionState"

    def _enable_child(self, program: str, command: list[str], method: str) -> None:
        if self._which(program) is None:
            return
        try:
            self._child = self._popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
        except OSError:
            return
        self.method = method


# --- configuración -------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class BotLocalConfig:
    """``<carpeta de datos>/bot_local.json``. Sin archivo = todo como antes (el modo está apagado)."""

    home: Path
    activo: bool = False  # «este ordenador es el bot»: al abrir la app se arrancan IB Gateway y el motor
    mantener_despierto: bool = True
    gateway_automatico: bool = True  # con el modo activo, también arranca IB Gateway (si IBC está configurado)
    panel_equipo: bool = False  # el servidor de la app también escucha en la IP de Tailscale (para los compañeros)
    extra: dict[str, Any] = field(default_factory=dict)

    FIELDS = ("activo", "mantener_despierto", "gateway_automatico", "panel_equipo")

    @property
    def path(self) -> Path:
        return self.home / "bot_local.json"

    @classmethod
    def load(cls, home: Path) -> BotLocalConfig:
        cfg = cls(home)
        try:
            raw = json.loads(cfg.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cfg
        if isinstance(raw, dict):
            for name in cls.FIELDS:
                if isinstance(raw.get(name), bool):
                    setattr(cfg, name, raw[name])
        return cfg

    def as_dict(self) -> dict[str, bool]:
        return {name: bool(getattr(self, name)) for name in self.FIELDS}

    def update(self, patch: Mapping[str, Any]) -> None:
        for name, value in patch.items():
            if name not in self.FIELDS:
                continue
            if not isinstance(value, bool):
                raise ValueError(f"«{name}» debe ser sí o no.")
            setattr(self, name, value)
        # De una vez: si se corta a medias, al abrir la app el bot no arrancaría solo (archivo ilegible = apagado).
        write_text(self.path, json.dumps(self.as_dict(), indent=2))


# --- el servicio ---------------------------------------------------------------------------------------------------

IbkrAddress = Callable[[Path], tuple[str, int]]
PortOpen = Callable[[str, int], bool]


def _default_ibkr_address(home: Path) -> tuple[str, int]:
    from tools.arrancar import ibkr_address

    return ibkr_address(home)


def _default_port_open(host: str, port: int) -> bool:
    from tools.arrancar import port_open

    return port_open(host, port)


class BotLocalService:
    """El motor vigilado + mantener despierto + configuración. IB Gateway lo lleva ``gateway_local``."""

    def __init__(
        self,
        home: Path,
        *,
        popen: Popen = default_popen,
        terminate: Callable[[Any], None] = terminate_tree,
        keep_awake: KeepAwake | None = None,
        ibkr_address: IbkrAddress = _default_ibkr_address,
        port_open: PortOpen = _default_port_open,
        command: Callable[[], Sequence[str]] = engine_command,
        relaunch_after: float = RELAUNCH_SECONDS,
        poll: float = 0.5,
        wait_poll: float = 10.0,
    ) -> None:
        self.home = home
        self.config = BotLocalConfig.load(home)
        self.keep_awake = keep_awake or KeepAwake()
        self._address = ibkr_address
        self._port_open = port_open
        self.motor_log = home / "engine_state" / "motor.log"
        self.motor = Supervisor(
            SupervisorSpec(
                name="El motor",
                command=command,
                cwd=home,
                log=self.motor_log,
                wait_for=self._gateway_ready,
                relaunch_after=relaunch_after,
                poll=poll,
                wait_poll=wait_poll,
            ),
            popen=popen,
            terminate=terminate,
        )

    # --- IBKR -----------------------------------------------------------------------------------------------------

    def _gateway_ready(self) -> str | None:
        """Motivo de espera: el motor solo se lanza con IB Gateway/TWS paper respondiendo (y nunca en real)."""
        host, port = self._address(self.home)
        if port in REAL_MONEY_PORTS:
            return (
                f"El puerto {port} de tu .env es de dinero real: el motor de la app solo opera en paper. "
                "Cámbialo a 4002 (IB Gateway paper) o 7497 (TWS paper)."
            )
        if not self._port_open(host, port):
            return f"Esperando a IB Gateway / TWS paper en {host}:{port}…"
        return None

    def real_port_problem(self) -> str | None:
        _, port = self._address(self.home)
        return self._gateway_ready() if port in REAL_MONEY_PORTS else None

    # --- motor ----------------------------------------------------------------------------------------------------

    def start_motor(self) -> dict[str, Any]:
        problem = self.real_port_problem()
        if problem:
            raise ValueError(problem)
        self.motor.start()
        if self.config.mantener_despierto:
            self.keep_awake.enable()
        return self.motor_status()

    def stop_motor(self) -> dict[str, Any]:
        self.motor.stop()
        self.keep_awake.disable()
        return self.motor_status()

    def restart_motor(self) -> dict[str, Any]:
        self.stop_motor()
        return self.start_motor()

    def motor_status(self) -> dict[str, Any]:
        data = self.motor.status()
        data["registro"] = str(self.motor_log)
        data["mantener_despierto"] = self.keep_awake.info()
        return data

    def motor_log_lines(self, lines: int = 200) -> list[str]:
        return tail_file(self.motor_log, max(1, min(lines, 1000)))

    # --- ciclo de vida --------------------------------------------------------------------------------------------

    def autostart(self) -> bool:
        """Al abrir la app: si el modo «este ordenador es el bot» está activo, arranca el motor. ``True`` si lo hizo."""
        if not self.config.activo or self.real_port_problem():
            return False
        self.start_motor()
        return True

    def shutdown(self) -> None:
        """Al cerrar la app: nada queda huérfano."""
        self.motor.stop(timeout=10)
        self.keep_awake.disable()

    def set_config(self, patch: Mapping[str, Any]) -> dict[str, bool]:
        self.config.update(patch)
        if "mantener_despierto" in patch and self.motor.running:
            if self.config.mantener_despierto:
                self.keep_awake.enable()
            else:
                self.keep_awake.disable()
        return self.config.as_dict()
