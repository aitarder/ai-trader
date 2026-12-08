"""Carga común de configuración: ``config/<nombre>.yaml`` si existe; si no, ``config/<nombre>.example.yaml``.

Todos los módulos usan esta función para no tener un cargador distinto cada uno.

Un número no finito (``.nan``, ``.inf`` o ``-.inf`` en YAML) se rechaza aquí, en cualquier archivo y a cualquier
profundidad: casi ningún validador lo detecta (``nan <= 0`` es falso) y un NaN en un límite o un coste se propaga
en silencio (equity NaN → drawdown 0 → el kill-switch no salta nunca).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import yaml

from core.paths import project_root

CONFIG_DIR = project_root() / "config"  # S22: AI_TRADER_HOME si está definida


def load_config(name: str, config_dir: Path = CONFIG_DIR) -> dict[str, Any]:
    """Devuelve el YAML como diccionario. Lanza ``FileNotFoundError`` si no existe ninguno de los dos."""
    for candidate in (config_dir / f"{name}.yaml", config_dir / f"{name}.example.yaml"):
        if candidate.exists():
            data = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
            if not isinstance(data, dict):
                raise ValueError(f"{candidate} debe ser un diccionario YAML")
            _reject_non_finite(data, candidate.name)
            return data
    raise FileNotFoundError(f"no existe config/{name}.yaml ni config/{name}.example.yaml")


def _reject_non_finite(value: Any, where: str) -> None:
    """Lanza ``ValueError`` si hay algún número NaN o infinito dentro de ``value``."""
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{where}: {value} no es un número válido (NaN o infinito)")
    if isinstance(value, dict):
        for key, item in value.items():
            _reject_non_finite(item, f"{where}.{key}")
    elif isinstance(value, list):
        for i, item in enumerate(value):
            _reject_non_finite(item, f"{where}[{i}]")
