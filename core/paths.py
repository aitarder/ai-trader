"""Carpeta de trabajo del proyecto (bloque S22).

Por defecto es la carpeta del repositorio, como siempre. Si se define la variable de entorno ``AI_TRADER_HOME``,
todo lo del usuario (``.env``, ``config/``, ``data_store``, diario, ``runs``, ``reports``) cuelga de esa carpeta.
La usa el servidor de la app instalada (``product_api/sidecar.py``), que no tiene repositorio: sus datos viven en
``%APPDATA%\\AI Trader`` (Windows) o ``~/Library/Application Support/AI Trader`` (Mac).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

HOME_ENV = "AI_TRADER_HOME"
REPO_DIR = Path(__file__).resolve().parents[1]


def project_root(env: Mapping[str, str] | None = None) -> Path:
    """``AI_TRADER_HOME`` si está definida y no vacía; si no, la carpeta del repositorio."""
    value = (os.environ if env is None else env).get(HOME_ENV, "").strip()
    return Path(value).expanduser().resolve() if value else REPO_DIR
