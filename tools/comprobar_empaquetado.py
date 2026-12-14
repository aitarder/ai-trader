"""Comprueba, DENTRO del servidor empaquetado, que van las librerías que solo se cargan al operar.

Se lanza en el build de los instaladores: ``servidor-app -m tools.comprobar_empaquetado``. Sale con 1 y dice qué
falta si algo no está (así un instalador roto no llega a publicarse; pasó con ``ib_async`` en la 0.3.2).
"""

from __future__ import annotations

import importlib
import subprocess
import sys
from zoneinfo import ZoneInfo

NEEDED = ("ib_async", "eventkit", "nest_asyncio", "yfinance", "anthropic", "keyring", "pyarrow", "uvicorn")


def main() -> int:
    missing: list[str] = []
    for name in NEEDED:
        try:
            importlib.import_module(name)
        except Exception as exc:  # cualquier fallo al importar cuenta como «no va»
            missing.append(f"{name}: {exc}")
    try:
        ZoneInfo("America/New_York")  # horario de la bolsa de Nueva York (en Windows necesita tzdata dentro)
    except Exception as exc:
        missing.append(f"zona horaria America/New_York: {exc}")
    try:
        from execution.ib_async_client import IbAsyncClient

        IbAsyncClient()
    except Exception as exc:
        missing.append(f"cliente de IBKR: {exc}")
    try:
        subprocess.run([sys.executable, "-m", "engine.live", "--help"], capture_output=True, timeout=120, check=True)
    except Exception as exc:
        missing.append(f"motor (engine.live --help): {exc}")
    for line in missing:
        print(f"FALTA {line}", flush=True)
    print("Empaquetado completo." if not missing else f"{len(missing)} problemas.", flush=True)
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
