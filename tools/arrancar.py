"""Arranca AI Trader: la API (que sirve la app) y, si TWS o IB Gateway en paper está abierto, el motor en bucle.

Uso: doble clic en ``Arrancar.command`` (Mac) o ``Arrancar.bat`` (Windows), o con el entorno activado::

    python -m tools.arrancar                 # API + app + motor (si IBKR paper responde)
    python -m tools.arrancar --sin-motor     # solo API + app (mirar, backtests, chat)

Abre http://127.0.0.1:8765 en el navegador. Ctrl+C (o cerrar la ventana) lo para todo. El motor opera solo en paper:
las guardas de ``execution/settings.py`` rechazan los puertos de cuenta real.
"""

from __future__ import annotations

import argparse
import os
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from collections.abc import Mapping
from pathlib import Path

from execution.settings import ROOT, read_dotenv

UTF8_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}


def utf8_env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Entorno para los procesos hijos con la salida en UTF-8.

    La consola de Windows usa cp1252 y un ``print`` con «→» o «≥» rompe con ``UnicodeEncodeError`` (pasó con
    ``engine.backtest`` lanzado desde la app). Con UTF-8 en el hijo, y leyendo su salida como UTF-8, no pasa."""
    return {**(os.environ if base is None else base), **UTF8_ENV}


def ibkr_address(root: Path = ROOT, env: Mapping[str, str] | None = None) -> tuple[str, int]:
    """Host y puerto de TWS/IB Gateway según ``.env`` (y el entorno, que manda)."""
    merged: dict[str, str] = read_dotenv(root / ".env")
    merged.update(os.environ if env is None else env)
    return merged.get("IBKR_HOST", "127.0.0.1") or "127.0.0.1", int(merged.get("IBKR_PORT", "7497") or 7497)


def port_open(host: str, port: int, timeout: float = 1.5) -> bool:
    """True si algo escucha en ``host:port`` (no habla con él: solo abre y cierra la conexión)."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _wait_api(url: str, seconds: float = 30) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            with urllib.request.urlopen(url + "/estado", timeout=2):
                return True
        except OSError as exc:
            if getattr(exc, "code", None) == 401:  # hay API_TOKEN: responde, que es lo que importa
                return True
            time.sleep(0.5)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.arrancar", description="Arranca la API, la app y el motor")
    parser.add_argument("--sin-motor", action="store_true", help="no arrancar el motor (solo mirar)")
    parser.add_argument("--puerto", type=int, default=8765)
    parser.add_argument("--no-abrir", action="store_true", help="no abrir el navegador")
    args = parser.parse_args(argv)

    os.chdir(ROOT)
    os.environ.update(UTF8_ENV)  # los hijos (motor, API y los backtests que lanza) escriben en UTF-8
    url = f"http://127.0.0.1:{args.puerto}"
    procs: list[subprocess.Popen[bytes]] = []

    motor_log = ROOT / "engine_state" / "motor.log"
    if not args.sin_motor:
        host, port = ibkr_address()
        if port_open(host, port):
            motor_log.parent.mkdir(parents=True, exist_ok=True)
            log = motor_log.open("ab")
            procs.append(subprocess.Popen([sys.executable, "-m", "engine.live", "--bucle"], stdout=log, stderr=log))
            print(f"Motor en marcha (paper, {host}:{port}). Lo que hace: {motor_log}")
        else:
            print(
                f"TWS / IB Gateway no responde en {host}:{port}: el motor NO arranca (la app sí).\n"
                "Ábrelo en modo paper con la API activada y vuelve a arrancar."
            )

    procs.append(subprocess.Popen([sys.executable, "-m", "product_api", "--puerto", str(args.puerto)]))
    if _wait_api(url):
        print(f"\nAI Trader abierto en {url}  (Ctrl+C para pararlo todo)")
        if not args.no_abrir:
            webbrowser.open(url)
    else:
        print("La API no ha arrancado: mira los mensajes de arriba.", file=sys.stderr)

    died = False
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(1)
        died = True
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
    if died:
        print(f"Algo se ha parado solo y se ha cerrado todo. Revisa {motor_log} y lo de arriba.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
