"""Tailscale desde la app (bloque S39): ¿instalado?, ¿con sesión?, dirección del bot para los compañeros.

Se pregunta al programa oficial (``tailscale status --json``, igual que ``red.py``); la app no guarda nada de
Tailscale. Si no está instalado, da el enlace oficial y los pasos. En modo servidor muestra la dirección
``http://100.x.y.z:8765`` y, si ``panel_equipo`` está activo en ``bot_local.json``, el servidor de la app también
escucha en esa IP (:class:`TeamListener`), solo si hay tokens de equipo (``equipo.check_exposed_host``): nada se abre a
internet, solo a tu red privada.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from collections.abc import Callable, Sequence
from typing import Any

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
Run = Callable[[Sequence[str]], str]


def _family(platform: str) -> str:
    return "win" if platform.startswith("win") else "mac" if platform == "darwin" else "linux"


def _run_status(cmd: str) -> Run:  # pragma: no cover - programa real
    def run(args: Sequence[str]) -> str:
        # Con la sesión cerrada, tailscale puede salir con error pero aun así da el JSON.
        done = subprocess.run([cmd, *args], capture_output=True, text=True, timeout=6, check=False)  # noqa: S603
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


class TeamListener:
    """Segundo servidor (mismo ``app``) en la IP de Tailscale, para los compañeros. Un hilo, parable."""

    def __init__(self, server_factory: Callable[[Any, str, int], Any] | None = None) -> None:
        self._factory = server_factory or self._uvicorn
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self.address: str | None = None
        self.problem: str | None = None

    @staticmethod
    def _uvicorn(app: Any, host: str, port: int) -> Any:  # pragma: no cover - servidor real
        import uvicorn  # type: ignore[import-not-found,unused-ignore]

        return uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False))

    @property
    def listening(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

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
        server = self._factory(app, ip, port)
        self._server = server
        self._thread = threading.Thread(target=server.run, name="panel-equipo", daemon=True)
        self._thread.start()
        self.address, self.problem = f"http://{ip}:{port}", None
        return True

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(5)
        self._thread = None
        self.address = None
