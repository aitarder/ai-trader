"""Instalador de AI Trader para quien descarga el proyecto (Mac, Windows o Linux).

Uso: doble clic en ``Instalar.command`` (Mac) o ``Instalar.bat`` (Windows), o ``python3 tools/instalar.py``.
Solo usa la biblioteca estándar: se ejecuta con el Python del sistema, antes de que exista nada.

Pasos (se pueden repetir sin romper nada):

1. Comprueba que el Python es 3.12 o más nuevo.
2. Crea el entorno ``.venv`` y le instala el proyecto con lo necesario para operar en paper, la API, los datos
   y el agente (``.[data,sources,ibkr,api,ai]``).
3. Crea ``.env`` a partir de ``.env.example`` si aún no existe (nunca lo sobrescribe).
4. Si hay Node.js, construye la app (``app/dist``) para que la API la sirva en http://127.0.0.1:8765. Si no lo
   hay y ya existe ``app/dist`` (paquete descargado de Releases), la usa tal cual.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import venv
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
VENV = REPO_ROOT / ".venv"
EXTRAS = ".[data,sources,ibkr,api,ai]"
MIN_PYTHON = (3, 12)


def venv_python(venv_dir: Path = VENV) -> Path:
    """Ruta del Python dentro del entorno (``Scripts`` en Windows, ``bin`` en el resto)."""
    if os.name == "nt":
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def ensure_env_file(root: Path = REPO_ROOT) -> bool:
    """Copia ``.env.example`` a ``.env`` si no existe. Devuelve True si lo ha creado."""
    env, example = root / ".env", root / ".env.example"
    if env.exists() or not example.exists():
        return False
    shutil.copyfile(example, env)
    return True


def _step(text: str) -> None:
    print(f"\n==> {text}", flush=True)


def _run(cmd: list[str], cwd: Path = REPO_ROOT) -> None:
    subprocess.run(cmd, cwd=cwd, check=True)


def main() -> int:
    if sys.version_info < MIN_PYTHON:
        print(
            f"Hace falta Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} o más nuevo (tienes {sys.version.split()[0]}).\n"
            "Descárgalo de https://www.python.org/downloads/ y vuelve a abrir el instalador.",
            file=sys.stderr,
        )
        return 1

    _step("Entorno de Python (.venv)")
    if not venv_python().exists():
        venv.EnvBuilder(with_pip=True).create(VENV)
    py = str(venv_python())
    _run([py, "-m", "pip", "install", "--upgrade", "pip", "--quiet"])

    _step("Instalando AI Trader y sus librerías (unos minutos la primera vez)")
    _run([py, "-m", "pip", "install", "-e", EXTRAS, "--quiet"])

    _step("Archivo de claves (.env)")
    if ensure_env_file():
        print("Creado .env. Ábrelo y pon tu clave de Anthropic o tu modelo local, y tu cuenta paper de IBKR.")
    else:
        print(".env ya existía: no se toca.")

    _step("App (interfaz)")
    npm = shutil.which("npm")
    dist = REPO_ROOT / "app" / "dist" / "index.html"
    if npm:
        _run([npm, "ci", "--no-audit", "--no-fund"], cwd=REPO_ROOT / "app")
        _run([npm, "run", "build"], cwd=REPO_ROOT / "app")
        print("App construida en app/dist.")
    elif dist.exists():
        print("Usando la app ya construida (app/dist).")
    else:
        print(
            "No hay Node.js ni app construida. Dos opciones:\n"
            "  - descarga el paquete con la app incluida (GitHub → Releases → ai-trader.zip), o\n"
            "  - instala Node.js LTS de https://nodejs.org y vuelve a ejecutar el instalador."
        )

    print("\nListo. Para usarlo: doble clic en Arrancar.command (Mac) o Arrancar.bat (Windows).")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        print(f"\nHa fallado: {' '.join(map(str, exc.cmd))}\nCopia lo de arriba y pásaselo a quien te ayude.")
        raise SystemExit(1) from exc
