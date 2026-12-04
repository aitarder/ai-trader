"""Carga común de configuración: ``config/<nombre>.yaml`` si existe; si no, ``config/<nombre>.example.yaml``.

Todos los módulos usan esta función para no tener un cargador distinto cada uno.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"


def load_config(name: str, config_dir: Path = CONFIG_DIR) -> dict[str, Any]:
    """Devuelve el YAML como diccionario. Lanza ``FileNotFoundError`` si no existe ninguno de los dos."""
    for candidate in (config_dir / f"{name}.yaml", config_dir / f"{name}.example.yaml"):
        if candidate.exists():
            data = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
            if not isinstance(data, dict):
                raise ValueError(f"{candidate} debe ser un diccionario YAML")
            return data
    raise FileNotFoundError(f"no existe config/{name}.yaml ni config/{name}.example.yaml")
