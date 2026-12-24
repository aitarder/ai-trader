"""Servidor de la app instalada (bloque S22): ``servidor-app`` dentro del instalador de Mac y Windows.

Es un punto de entrada NUEVO; ``python -m product_api`` y ``tools.arrancar`` siguen igual. Hace lo mismo que
``Arrancar``, pero pensado para ir empaquetado con PyInstaller y que lo lance la app de escritorio (Tauri):

1. Elige la carpeta de datos del usuario: ``--carpeta``, o la variable ``AI_TRADER_HOME``, o por defecto
   ``%APPDATA%\\AI Trader`` (Windows), ``~/Library/Application Support/AI Trader`` (Mac) o
   ``~/.local/share/AI Trader`` (Linux). Fija ``AI_TRADER_HOME`` a esa carpeta (``core/paths.py``) y trabaja
   dentro de ella: ``.env``, ``config/``, ``data_store``, ``engine_state`` (diario), ``runs`` y ``reports``.
2. La primera vez la crea, copia ``.env.example`` a ``.env`` (nunca lo sobrescribe) y copia los
   ``config/*.example.yaml`` (estos se refrescan en cada arranque para que lleguen los valores nuevos de cada
   versión; los ``config/<nombre>.yaml`` del usuario no se tocan nunca).
3. Si TWS o IB Gateway en paper responde, arranca el motor (``engine.live --bucle``) como ``tools.arrancar``;
   ``--motor no`` lo evita.
4. Arranca la API (``product_api.app``, sin cambios) en ``127.0.0.1`` y el puerto pedido (8765; ``0`` = uno libre).

Uso::

    servidor-app [--puerto 8765] [--carpeta RUTA] [--motor auto|no] [--vigilar-entrada]
    python -m product_api.sidecar ...          # lo mismo sin empaquetar

La API lanza backtests y validaciones con ``[sys.executable, "-m", "engine.backtest", ...]``. Empaquetado,
``sys.executable`` es este mismo ejecutable, así que ``servidor-app -m <módulo> [args]`` ejecuta ese módulo como
haría ``python -m``. ``--vigilar-entrada`` (lo pasa la app): cuando la app se cierra y se corta la entrada estándar,
el servidor para el motor y se cierra (así no quedan procesos huérfanos).
"""

from __future__ import annotations

import argparse
import io
import os
import runpy
import shutil
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import IO, Any

from core.paths import HOME_ENV, REPO_DIR

APP_NAME = "AI Trader"
DEFAULT_PORT = 8765

Serve = Callable[[int], None]
StartEngine = Callable[[Path], "subprocess.Popen[bytes] | None"]


def user_data_dir(env: Mapping[str, str] | None = None, platform: str | None = None) -> Path:
    """Carpeta de datos del usuario según el sistema (no la crea)."""
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    home = Path(env.get("USERPROFILE") or env.get("HOME") or Path.home())
    if platform.startswith("win"):
        base = env.get("APPDATA") or str(home / "AppData" / "Roaming")
        return Path(base) / APP_NAME
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME
    return Path(env.get("XDG_DATA_HOME") or home / ".local" / "share") / APP_NAME


def bundle_dir() -> Path:
    """Donde están los archivos de fábrica (``config/*.example.yaml``, ``.env.example``).

    Empaquetado con PyInstaller es la carpeta temporal del ejecutable (``sys._MEIPASS``); si no, el repositorio.
    """
    meipass = getattr(sys, "_MEIPASS", None)
    return Path(meipass) if meipass else REPO_DIR


def prepare_home(home: Path, bundle: Path) -> list[str]:
    """Crea la carpeta del usuario y copia lo de fábrica. Devuelve lo que ha creado o refrescado (para el log)."""
    done: list[str] = []
    home.mkdir(parents=True, exist_ok=True)
    (home / "config").mkdir(exist_ok=True)
    if bundle.resolve() == home.resolve():
        return done  # modo repositorio: ya está todo en su sitio
    env_example = bundle / ".env.example"
    if env_example.exists():
        shutil.copyfile(env_example, home / ".env.example")
        if not (home / ".env").exists():
            shutil.copyfile(env_example, home / ".env")
            done.append(".env")
    for example in sorted((bundle / "config").glob("*.example.yaml")):
        target = home / "config" / example.name
        if not target.exists() or target.read_bytes() != example.read_bytes():
            shutil.copyfile(example, target)
            done.append(f"config/{example.name}")
    return done


def run_module(argv: Sequence[str]) -> int:
    """``-m <módulo> [args]``: ejecuta el módulo como ``python -m`` (lo usa la API al lanzar backtests)."""
    if len(argv) < 2:
        print("uso: servidor-app -m <módulo> [argumentos]", file=sys.stderr)
        return 2
    module = argv[1]
    sys.argv = [module, *argv[2:]]
    for stream in (sys.stdout, sys.stderr):
        # Hacia un archivo o hacia la app, Python retiene lo escrito hasta juntar 8 KB: una validación de horas no
        # enseñaba ningún progreso hasta acabar (y empaquetado, PyInstaller no atiende a PYTHONUNBUFFERED).
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(line_buffering=True)
    try:
        runpy.run_module(module, run_name="__main__", alter_sys=True)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        if isinstance(code, int):
            return code
        print(code, file=sys.stderr)
        return 1
    return 0


def free_port(preferred: int) -> int:
    """``preferred`` tal cual; si es 0, un puerto libre de 127.0.0.1 que elige el sistema."""
    if preferred:
        return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


CLOSE_GRACE_SECONDS = 20.0  # tiempo máximo para parar motor e IB Gateway al cerrar la app
_active_hub: Any = None  # S39: el gestor del bot de esta app (para pararlo al cerrar)


def shutdown_hub() -> None:
    """Para el motor, IB Gateway y el panel del equipo si los lanzó esta app (nada queda huérfano)."""
    hub = _active_hub
    if hub is not None:
        try:
            hub.shutdown()
        except Exception as exc:  # al cerrar no debe fallar nada
            print(f"Al cerrar: {exc}", flush=True)


def start_team_panel(app: Any, hub: Any, port: int) -> None:
    """S39: con ``panel_equipo`` activo, escucha también en la IP de Tailscale (solo si hay tokens de equipo)."""
    from product_api import equipo, tailscale_app
    from product_api.app import ApiSettings

    if not hub.service.config.panel_equipo:
        return
    ip = tailscale_app.estado(port=port).get("mi_ip")
    settings = ApiSettings.load()
    why = equipo.check_exposed_host(str(ip), users=settings.team_users, api_token=settings.token) if ip else None
    allowed = why is None
    if not allowed and settings.team_dir is not None:
        allowed = equipo.TeamStore(settings.team_dir, static_users=settings.team_users).has_stored_users()
    hub.start_team_listener(app, port=port, ip=ip, allowed=allowed, why_not=why)


def _default_serve(port: int) -> None:
    global _active_hub
    import uvicorn  # type: ignore[import-not-found,unused-ignore]

    from product_api import limpieza
    from product_api.app import create_app
    from product_api.red import event_loop

    app = create_app()
    hub = app.state.bot_local
    _active_hub = hub
    app.state.notifier.start()  # avisos al móvil (ntfy): el bucle no hace nada mientras no haya tema
    limpieza.start()  # carpetas temporales de servidores y motores que se cerraron a la fuerza
    try:
        hub.autostart()  # S39: con «este ordenador es el bot» activo, arranca IB Gateway y el motor
        hub.watch_team_listener(lambda: start_team_panel(app, hub, port))  # compañeros y móvil, por Tailscale
    except Exception as exc:  # el bot no debe impedir que abra la app
        print(f"Bot local: {exc}", flush=True)
    try:
        uvicorn.run(app, host="127.0.0.1", port=port, log_config=None, loop=event_loop())
    finally:
        shutdown_hub()


def _default_start_engine(home: Path) -> subprocess.Popen[bytes] | None:
    """Arranca ``engine.live --bucle`` si TWS/IB Gateway en paper responde (igual que ``tools.arrancar``)."""
    from tools.arrancar import ibkr_address, port_open, utf8_env

    host, port = ibkr_address(home)
    if not port_open(host, port):
        print(f"TWS / IB Gateway no responde en {host}:{port}: el motor no arranca (la app sí).", flush=True)
        return None
    log_path = home / "engine_state" / "motor.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log = log_path.open("ab")
    proc = subprocess.Popen(
        [sys.executable, "-m", "engine.live", "--bucle"],
        stdout=log,
        stderr=log,
        stdin=subprocess.DEVNULL,
        cwd=home,
        env=utf8_env(),
    )
    print(f"Motor en marcha (paper, {host}:{port}). Lo que hace: {log_path}", flush=True)
    return proc


def stop_process(proc: subprocess.Popen[Any] | None, timeout: float = 10.0) -> None:
    """Para un proceso hijo con educación y, si no responde, a la fuerza."""
    if proc is None or proc.poll() is not None:
        return
    proc.terminate()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()


def private_stdin() -> IO[str]:
    """Aparta la entrada estándar (la tubería de la app) para leerla solo aquí, y deja ``NUL`` en su lugar.

    En Windows, mientras un hilo está bloqueado leyendo una tubería síncrona, crear un proceso que hereda esa
    tubería como entrada se queda colgado para siempre (``CreateProcess`` duplica el asa y espera a la lectura).
    Le pasaba al servidor de la app 0.3.3: cada consulta que lanza un programa (``tailscale status``, IB Gateway…)
    se colgaba, se acababan los hilos y la app decía «El motor no responde». Con la tubería apartada en un
    descriptor propio, no heredable, los hijos reciben ``NUL`` y nada espera.
    """
    fd = os.dup(0)  # no heredable (PEP 446)
    nul = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nul, 0)
    os.close(nul)
    if sys.platform.startswith("win"):  # pragma: no cover - solo Windows
        import ctypes
        import msvcrt

        std_input_handle = -10
        ctypes.windll.kernel32.SetStdHandle(std_input_handle, msvcrt.get_osfhandle(0))  # type: ignore[attr-defined,unused-ignore]
    return os.fdopen(fd, "r", encoding="utf-8", errors="replace")


def watch_input(stream: IO[str], on_close: Callable[[], None]) -> threading.Thread:
    """Llama a ``on_close`` cuando ``stream`` se cierra (la app que nos lanzó se ha ido)."""

    def _loop() -> None:
        try:
            while stream.readline():
                pass
        except (OSError, ValueError):
            pass
        on_close()

    thread = threading.Thread(target=_loop, name="vigilar-entrada", daemon=True)
    thread.start()
    return thread


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="servidor-app", description="Servidor local de la app de AI Trader (S22)")
    parser.add_argument("--puerto", type=int, default=DEFAULT_PORT, help="puerto de la API (0 = uno libre)")
    parser.add_argument("--carpeta", type=Path, default=None, help="carpeta de datos (por defecto, la del usuario)")
    parser.add_argument("--motor", choices=("auto", "no"), default="auto", help="auto: si IBKR paper responde")
    parser.add_argument("--vigilar-entrada", action="store_true", help="cerrarse cuando se corte la entrada")
    return parser


def resolve_home(carpeta: Path | None, env: Mapping[str, str] | None = None) -> Path:
    """``--carpeta``, si no ``AI_TRADER_HOME``, si no la carpeta de datos del usuario."""
    env = os.environ if env is None else env
    if carpeta is not None:
        return carpeta.expanduser().resolve()
    value = env.get(HOME_ENV, "").strip()
    return Path(value).expanduser().resolve() if value else user_data_dir(env)


def main(
    argv: Sequence[str] | None = None,
    *,
    serve: Serve | None = None,
    start_engine: StartEngine | None = None,
    stdin: IO[str] | None = None,
    exit_now: Callable[[int], None] = os._exit,
) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["-m"]:
        return run_module(argv)
    args = _parser().parse_args(argv)

    home = resolve_home(args.carpeta)
    # Antes de importar la API: sus módulos leen AI_TRADER_HOME al importarse (core/paths.py).
    os.environ[HOME_ENV] = str(home)
    for line in prepare_home(home, bundle_dir()):
        print(f"Creado: {home / line}", flush=True)
    os.chdir(home)

    port = free_port(args.puerto)
    # S39: con «este ordenador es el bot» activo, el motor lo lleva el gestor de la app (vigila y relanza).
    from product_api.bot_local import BotLocalConfig

    managed = BotLocalConfig.load(home).activo
    engine = (start_engine or _default_start_engine)(home) if args.motor == "auto" and not managed else None

    def _close() -> None:
        # Pase lo que pase al parar (un hijo que no responde…), el servidor se va: si no, quedaría huérfano
        # ocupando el puerto 8765 y la app siguiente no podría arrancar el suyo.
        guard = threading.Timer(CLOSE_GRACE_SECONDS, exit_now, args=(0,))
        guard.daemon = True
        guard.start()
        try:
            stop_process(engine)
            shutdown_hub()
        finally:
            exit_now(0)

    if args.vigilar_entrada:
        stream = stdin if stdin is not None else (private_stdin() if sys.stdin is not None else None)
        if stream is not None:
            watch_input(stream, _close)

    print(f"AI_TRADER_CARPETA={home}", flush=True)
    print(f"AI_TRADER_PUERTO={port}", flush=True)
    try:
        (serve or _default_serve)(port)
    finally:
        stop_process(engine)
    return 0


def _ensure_streams() -> None:
    """Empaquetado sin consola, ``sys.stdout``/``stderr`` pueden ser ``None``: los manda a un archivo."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_dir = user_data_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log = (log_dir / "servidor.log").open("a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = log
    if sys.stderr is None:
        sys.stderr = log


if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()
    _ensure_streams()
    raise SystemExit(main())
