"""Tailscale desde la app (bloque S39): ¿instalado?, ¿con sesión?, dirección del bot para los compañeros.

Se pregunta al programa oficial (``tailscale status --json``, igual que ``red.py``); la app no guarda nada de
Tailscale. Si no está instalado, da el enlace oficial y los pasos. En modo servidor muestra la dirección
``http://100.x.y.z:8765`` y, si ``panel_equipo`` está activo en ``bot_local.json``, el servidor de la app también
escucha en esa IP (:class:`TeamListener`), solo si hay tokens de equipo (``equipo.check_exposed_host``): nada se abre a
internet, solo a tu red privada.
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from product_api.instalar_app import Installer, InstallSpec

DOWNLOADS = {
    "win": "https://tailscale.com/download/windows",
    "mac": "https://tailscale.com/download/mac",
    "linux": "https://tailscale.com/download/linux",
}
STATE_TEXT = {
    "NeedsLogin": "Tailscale está instalado pero sin sesión. Ábrelo e inicia sesión con la cuenta del equipo.",
    "NeedsMachineAuth": "Este aparato espera que el administrador de tu red lo apruebe en tailscale.com.",
    "Stopped": "Tailscale está apagado. Ábrelo y pulsa «Connect» (o «Conectar»).",
    "Starting": "Tailscale está arrancando. Espera unos segundos y vuelve a comprobar.",
    "NoState": "Tailscale no ha terminado de arrancar. Espera unos segundos y vuelve a comprobar.",
}
TAILSCALE_WIN_URL = "https://pkgs.tailscale.com/stable/tailscale-setup-latest.exe"
TAILSCALE_HOSTS = frozenset({"pkgs.tailscale.com"})
TAILSCALE_LINUX_COMMAND = "curl -fsSL https://tailscale.com/install.sh | sh"
TAILSCALE_MIN_BYTES = 10_000_000


def tailscale_install_spec(platform: str) -> InstallSpec:
    """Windows: instalador oficial; Mac: abre la descarga oficial; Linux: solo muestra el comando (no se ejecuta)."""
    family = _family(platform)
    if family == "win":
        return InstallSpec(
            nombre="Tailscale",
            url=TAILSCALE_WIN_URL,
            archivo="tailscale-setup-latest.exe",
            min_bytes=TAILSCALE_MIN_BYTES,
            hosts=TAILSCALE_HOSTS,
            lanzar=lambda path: [str(path)],
            ventana=(
                "Va a salir una ventana de Windows que pregunta si permites cambios: pulsa «Sí». Después se abre "
                "el instalador de Tailscale: pulsa «Install» y espera. Al acabar, inicia sesión con la cuenta "
                "del equipo."
            ),
        )
    if family == "mac":
        return InstallSpec(
            nombre="Tailscale",
            url=DOWNLOADS["mac"],
            archivo="",
            min_bytes=0,
            hosts=frozenset({"tailscale.com"}),
            abrir_url=DOWNLOADS["mac"],
            ayuda_manual=(
                "He abierto la descarga oficial en tu navegador. Instala Tailscale desde la App Store o el "
                "instalador, ábrelo y pulsa «Comprobar otra vez»."
            ),
        )
    return InstallSpec(
        nombre="Tailscale",
        url=None,
        archivo="",
        min_bytes=0,
        hosts=frozenset(),
        comando_manual=TAILSCALE_LINUX_COMMAND,
        ayuda_manual=(
            "En Linux no ejecuto scripts por ti: abre una terminal, copia este comando oficial, pégalo y "
            "pulsa Intro. Luego vuelve y pulsa «Comprobar otra vez»."
        ),
    )


def tailscale_installer(folder: Path, platform: str | None = None) -> Installer:
    def detect() -> bool:
        from product_api import red

        return red._tailscale_cmd() is not None

    platform = sys.platform if platform is None else platform
    return Installer(tailscale_install_spec(platform), folder=folder / "descargas", detect=detect)


Run = Callable[[Sequence[str]], str]


def _family(platform: str) -> str:
    return "win" if platform.startswith("win") else "mac" if platform == "darwin" else "linux"


def _run_status(cmd: str) -> Run:  # pragma: no cover - programa real
    def run(args: Sequence[str]) -> str:
        # Con la sesión cerrada, tailscale puede salir con error pero aun así da el JSON.
        done = subprocess.run(  # noqa: S603
            [cmd, *args],
            capture_output=True,
            encoding="utf-8",  # el JSON es UTF-8: con la codificación de Windows, un nombre con «Á» lo rompía
            errors="replace",
            timeout=6,
            check=False,
            stdin=subprocess.DEVNULL,
        )
        return done.stdout

    return run


def estado(
    *,
    port: int = 8765,
    platform: str | None = None,
    find: Callable[[], str | None] | None = None,
    run: Run | None = None,
    panel_equipo: bool = False,
    escuchando: bool = False,
) -> dict[str, Any]:
    """Todo lo que la app enseña de Tailscale. Nunca falla: si algo no responde, lo explica."""
    from product_api import red  # aquí dentro: red.py importa fastapi y estas funciones se prueban sin él

    find = find or red._tailscale_cmd
    platform = sys.platform if platform is None else platform
    download = DOWNLOADS[_family(platform)]
    base: dict[str, Any] = {
        "instalado": False,
        "sesion": False,
        "estado": None,
        "mi_ip": None,
        "nombre": None,
        "direccion": None,
        "url_descarga": download,
        "panel_equipo": panel_equipo,
        "escuchando_equipo": escuchando,
        "pasos": [],
        "ayuda": None,
    }
    cmd = find() if run is None else "tailscale"
    if cmd is None:
        base["pasos"] = [
            "Pulsa «Abrir la descarga de Tailscale» e instálalo.",
            "Ábrelo e inicia sesión con la MISMA cuenta en este ordenador, en el de tus compañeros y en el móvil.",
            "Vuelve aquí y pulsa «Comprobar otra vez».",
        ]
        base["ayuda"] = "Tailscale no está instalado en este ordenador."
        return base
    base["instalado"] = True
    try:
        data = json.loads((run or _run_status(cmd))(["status", "--json"]))
    except (OSError, ValueError, subprocess.SubprocessError):
        data = None
    if not isinstance(data, dict):
        base["ayuda"] = "Tailscale está instalado pero no responde. Ábrelo y vuelve a comprobar."
        return base
    state = str(data.get("BackendState") or "")
    base["estado"] = state
    my_ip, _ = red.parse_status(data)
    me = data.get("Self")
    if isinstance(me, dict) and me.get("DNSName"):
        base["nombre"] = str(me["DNSName"]).rstrip(".")
    if state == "Running" and my_ip:
        base.update(sesion=True, mi_ip=my_ip, direccion=f"http://{my_ip}:{port}")
        base["ayuda"] = (
            "Tus compañeros usan esta dirección en «Servidor del equipo». Genera una invitación para darles acceso."
        )
    else:
        base["ayuda"] = STATE_TEXT.get(state, "Tailscale no tiene sesión iniciada.")
    return base


LOST_AFTER = 2  # comprobaciones seguidas sin respuesta para dar por perdida la dirección


def accepts_connections(host: str, port: int, timeout: float = 2.0) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


class TeamListener:
    """Segundo servidor (mismo ``app``) en la IP de Tailscale, para los compañeros. Un hilo, parable."""

    def __init__(
        self,
        server_factory: Callable[[Any, str, int], Any] | None = None,
        probe: Callable[[str, int], bool] = accepts_connections,
    ) -> None:
        self._factory = server_factory or self._uvicorn
        self._probe = probe
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self._bound: tuple[str, int] | None = None
        self._misses = 0
        self.address: str | None = None
        self.problem: str | None = None

    @staticmethod
    def _uvicorn(app: Any, host: str, port: int) -> Any:
        import uvicorn  # type: ignore[import-not-found,unused-ignore]

        from product_api.red import event_loop

        config = uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False, loop=event_loop())
        return uvicorn.Server(config)

    @property
    def listening(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def lost(self) -> bool:
        """``True`` si ya no contesta nadie en la dirección: la suelta para que se vuelva a abrir.

        El hilo puede seguir vivo con el puerto cerrado (al hibernar) o con una dirección que ya no es la de este
        ordenador (otra cuenta de Tailscale): la app decía «escuchando» y el móvil no entraba."""
        if self._bound is None:
            return False
        if self._probe(*self._bound):
            self._misses, self.problem = 0, None
            return False
        self._misses += 1
        if self._misses < LOST_AFTER:
            return False
        self.stop()
        return True

    def start(self, app: Any, *, ip: str | None, port: int, allowed: bool, why_not: str | None = None) -> bool:
        """``True`` si ha empezado a escuchar. ``allowed`` = hay tokens (``check_exposed_host`` o equipo en la app)."""
        if self.listening:
            return True
        if not ip:
            self.problem = "Tailscale no tiene dirección todavía."
            return False
        if not allowed:
            self.problem = why_not or "Sin usuarios de equipo no abro la API a la red: crea el equipo primero."
            return False
        closed_itself = self._thread is not None  # el intento anterior no ha podido abrir el puerto
        server = self._factory(app, ip, port)
        self._server = server
        self._thread = threading.Thread(target=server.run, name="panel-equipo", daemon=True)
        self._thread.start()
        self.address, self._bound, self._misses = f"http://{ip}:{port}", (ip, port), 0
        self.problem = (
            f"No se puede abrir {ip}:{port}: puede que otro programa ya use ese puerto. Lo sigo intentando."
            if closed_itself
            else None
        )
        return True

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(5)
        self._thread = None
        self.address, self._bound = None, None
