"""Prueba el servidor empaquetado tal como lo lanza la app (se usa en el build de los instaladores).

    python tools/probar_servidor_empaquetado.py RUTA/servidor-app[.exe] [--carpeta DIR] [--puerto 8765]

Igual que la app: entrada por tubería y ``--vigilar-entrada``. Comprueba que:
1. dentro van las librerías del motor (``-m tools.comprobar_empaquetado``);
2. la API contesta, y las rutas que lanzan programas (Tailscale, IB Gateway…) responden rápido varias veces
   seguidas (en Windows se colgaban con la 0.3.3: la app decía «El motor no responde»);
3. ``/`` da la app web (la que abre el móvil por Tailscale);
4. al cerrar la tubería (la app se cierra) el servidor sale solo y no deja el puerto ocupado.
Sale con 1 y explica el fallo si algo no se cumple.
"""

from __future__ import annotations

import argparse
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROUTES = ("estado", "bot-local/estado", "bot-local/gateway", "bot-local/tailscale", "bot-local/importar", "curva")


def _get(port: int, route: str, timeout: float) -> int:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/{route}", timeout=timeout) as resp:  # noqa: S310
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def _port_busy(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.5)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("exe")
    parser.add_argument("--carpeta", default="")
    parser.add_argument("--puerto", type=int, default=8765)
    args = parser.parse_args(argv)
    exe, port = args.exe, args.puerto
    home = Path(args.carpeta or tempfile.mkdtemp(prefix="servidor-prueba-"))

    check = subprocess.run([exe, "-m", "tools.comprobar_empaquetado"], capture_output=True, text=True, timeout=600)
    print(check.stdout + check.stderr, flush=True)
    if check.returncode != 0:
        print("FALLO: al servidor empaquetado le faltan piezas (ver arriba).", flush=True)
        return 1

    log = (home.parent / "servidor-prueba.log").open("w", encoding="utf-8")
    cmd = [exe, "--carpeta", str(home), "--puerto", str(port), "--motor", "no", "--vigilar-entrada"]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT)  # noqa: S603
    problems: list[str] = []
    try:
        deadline = time.monotonic() + 240
        while True:
            try:
                _get(port, "estado", 3)
                break
            except OSError:
                if proc.poll() is not None or time.monotonic() > deadline:
                    problems.append("la API no ha llegado a contestar")
                    break
                time.sleep(2)
        if not problems:
            code = _get(port, "", 20)
            print(f"app web para el móvil: / -> {code}", flush=True)
            if code != 200:
                problems.append("dentro no va la app web (app/dist): el móvil no podría abrirla")
            for ronda in range(1, 4):
                for route in ROUTES:
                    start = time.monotonic()
                    try:
                        code = _get(port, route, 20)
                    except OSError as exc:
                        problems.append(f"ronda {ronda}: /{route} no contesta ({exc})")
                        continue
                    took = time.monotonic() - start
                    print(f"ronda {ronda}: /{route} -> {code} en {took:.1f} s", flush=True)
                    if code >= 500:
                        problems.append(f"ronda {ronda}: /{route} da error {code}")
                time.sleep(5)
    finally:
        assert proc.stdin is not None
        proc.stdin.close()  # como al cerrar la app
        try:
            proc.wait(timeout=45)
        except subprocess.TimeoutExpired:
            problems.append("al cerrar la entrada el servidor no sale solo (quedaría huérfano)")
            proc.kill()
        log.close()
    time.sleep(2)
    if _port_busy(port):
        problems.append(f"el puerto {port} sigue ocupado después de cerrar")
    print((home.parent / "servidor-prueba.log").read_text(encoding="utf-8", errors="replace")[-4000:], flush=True)
    for p in problems:
        print(f"FALLO: {p}", flush=True)
    print("El servidor empaquetado funciona como en la app." if not problems else "", flush=True)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
