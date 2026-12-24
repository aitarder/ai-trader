"""Encontrar el bot del equipo por Tailscale sin escribir IPs a mano (bloque S28).

- ``GET /hola`` (sin token): «aquí hay un AI Trader». Solo dice eso y la versión: nada de cuentas, posiciones ni
  usuarios. Así otro aparato de la red privada puede reconocer el servidor antes de tener su token.
- ``GET /tailscale`` (con token): la IP de Tailscale de este aparato, si Tailscale está encendido, y los aparatos de
  la red que tienen un AI Trader escuchando (se prueba ``/hola`` en cada uno, en paralelo y con poca espera).

Todo lo que se pregunta a Tailscale sale de ``tailscale status --json`` (el programa oficial ya instalado); si no
está instalado o está apagado, se explica qué hacer y no falla nada.
"""

from __future__ import annotations

import http.client
import json
import shutil
import subprocess
import sys
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, Query

APP_ID = "ai-trader"
DEFAULT_PORT = 8765
PROBE_TIMEOUT = 1.5  # segundos por aparato
MAX_PEERS = 64


@dataclass(frozen=True, slots=True)
class Peer:
    name: str
    ip: str
    os: str
    online: bool


def event_loop(platform: str | None = None) -> str:
    """Bucle de eventos de uvicorn (``loop=``).

    En Windows, el de serie cierra el puerto para siempre si una conexión se corta justo al entrar (``WinError 64``:
    el móvil que cambia de red, el ordenador que hiberna; python/cpython#93821). El servidor sigue vivo, pero ya no
    contesta a nadie. El «selector» descarta esa conexión y sigue escuchando.
    """
    platform = sys.platform if platform is None else platform
    return "asyncio:SelectorEventLoop" if platform.startswith("win") else "auto"


def _tailscale_cmd() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    for path in (  # instalaciones normales en Mac y Windows, que no siempre están en el PATH
        "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
        r"C:\Program Files\Tailscale\tailscale.exe",
    ):
        if shutil.which(path):
            return path
    return None


def tailscale_status(run: Callable[[Sequence[str]], str] | None = None) -> dict[str, Any] | None:
    """``tailscale status --json`` como dict, o ``None`` si Tailscale no está instalado o no responde."""
    if run is None:
        cmd = _tailscale_cmd()
        if cmd is None:
            return None

        def run(args: Sequence[str]) -> str:
            return subprocess.run(  # noqa: S603 - programa fijo, sin datos del usuario
                [cmd, *args],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
                check=True,
                stdin=subprocess.DEVNULL,
            ).stdout

    try:
        data = json.loads(run(["status", "--json"]))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return data if isinstance(data, dict) else None


def _ipv4(ips: object) -> str | None:
    if not isinstance(ips, list):
        return None
    return next((ip for ip in ips if isinstance(ip, str) and ip.count(".") == 3), None)


def parse_status(data: Mapping[str, Any]) -> tuple[str | None, list[Peer]]:
    """IP propia y aparatos de la red (solo los que tienen IPv4 de Tailscale)."""
    me = data.get("Self") or {}
    my_ip = _ipv4(me.get("TailscaleIPs")) if isinstance(me, Mapping) else None
    peers: list[Peer] = []
    raw = data.get("Peer") or {}
    if isinstance(raw, Mapping):
        for item in list(raw.values())[:MAX_PEERS]:
            if not isinstance(item, Mapping):
                continue
            ip = _ipv4(item.get("TailscaleIPs"))
            if ip is None:
                continue
            name = str(item.get("HostName") or item.get("DNSName") or ip)
            peers.append(Peer(name, ip, str(item.get("OS") or ""), bool(item.get("Online"))))
    return my_ip, peers


def probe(ip: str, port: int = DEFAULT_PORT, timeout: float = PROBE_TIMEOUT) -> dict[str, Any] | None:
    """``/hola`` de ese aparato si es un AI Trader; ``None`` si no responde o es otra cosa."""
    try:
        with urllib.request.urlopen(f"http://{ip}:{port}/hola", timeout=timeout) as res:  # noqa: S310 - IP de Tailscale
            data = json.loads(res.read(4096))
    except (OSError, ValueError, http.client.HTTPException):  # otro programa en ese puerto puede no hablar HTTP
        return None
    return data if isinstance(data, dict) and data.get("app") == APP_ID else None


def discover(
    status: Mapping[str, Any] | None,
    *,
    port: int = DEFAULT_PORT,
    prober: Callable[[str, int], dict[str, Any] | None] | None = None,
) -> dict[str, Any]:
    """Respuesta de ``/tailscale``: IP propia, servidores encontrados y, si no hay, qué hacer."""
    if status is None:
        return {
            "tailscale": False,
            "mi_ip": None,
            "servidores": [],
            "ayuda": "Tailscale no está instalado o está apagado en este aparato. Instálalo desde "
            "https://tailscale.com/download, inicia sesión con la cuenta del equipo y vuelve a buscar.",
        }
    my_ip, peers = parse_status(status)
    online = [p for p in peers if p.online]
    check = prober or (lambda ip, p: probe(ip, p))
    found: list[dict[str, Any]] = []
    if online:
        with ThreadPoolExecutor(max_workers=min(16, len(online))) as pool:
            results = list(pool.map(lambda peer: (peer, check(peer.ip, port)), online))
        for peer, hello in results:
            if hello is not None:
                found.append(
                    {
                        "nombre": peer.name,
                        "ip": peer.ip,
                        "sistema": peer.os,
                        "url": f"http://{peer.ip}:{port}",
                        "version": hello.get("version"),
                    }
                )
    ayuda = None
    if not found:
        ayuda = (
            "No hay ningún AI Trader escuchando en la red. En el ordenador del motor, arranca la API con "
            f"«python -m product_api --host {my_ip or '<su IP de Tailscale>'}» (o pon el modo equipo en Ajustes)."
            if online
            else "No hay otros aparatos encendidos en tu red de Tailscale."
        )
    return {
        "tailscale": True,
        "mi_ip": my_ip,
        "aparatos": len(peers),
        "encendidos": len(online),
        "servidores": found,
        "ayuda": ayuda,
    }


def add_routes(
    app: FastAPI,
    deps: Sequence[Any],
    *,
    version: str,
    status: Callable[[], dict[str, Any] | None] = tailscale_status,
    prober: Callable[[str, int], dict[str, Any] | None] | None = None,
) -> None:
    """Registra ``/hola`` (pública, sin datos) y ``/tailscale`` (con token)."""

    @app.get("/hola")
    def hola() -> dict[str, Any]:
        return {"app": APP_ID, "version": version}

    @app.get("/tailscale", dependencies=list(deps))
    def tailscale(puerto: int = Query(default=DEFAULT_PORT, ge=1, le=65535)) -> dict[str, Any]:
        return discover(status(), port=puerto, prober=prober)
