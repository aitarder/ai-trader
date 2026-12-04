"""Lectura y validación de los parámetros de las estrategias (``config/strategies.example.yaml``)."""

from __future__ import annotations

from collections.abc import Mapping

from core.config import load_config

Params = dict[str, float]


def resolve_params(strategy_id: str, params: Mapping[str, float] | None) -> Params:
    """Devuelve los parámetros de ``strategy_id``.

    Con ``params=None`` usa los de la config. Si se pasan ``params``, sustituyen a los de la config clave a clave
    (así un test puede cambiar solo uno). Una clave que no está en la config es un error (evita erratas).
    """
    section = load_config("strategies").get(strategy_id)
    if not isinstance(section, dict):
        raise ValueError(f"config/strategies: falta la sección {strategy_id}")
    base: Params = {}
    for key, value in section.items():
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"config/strategies.{strategy_id}.{key} debe ser un número")
        base[str(key)] = float(value)
    if params:
        unknown = set(params) - set(base)
        if unknown:
            raise ValueError(f"{strategy_id}: parámetros desconocidos {sorted(unknown)}")
        base.update({k: float(v) for k, v in params.items()})
    return base


def require_window(params: Params, *names: str) -> None:
    """Comprueba que cada ventana sea un entero >= 1."""
    for name in names:
        value = params[name]
        if value < 1 or value != int(value):
            raise ValueError(f"el parámetro {name} debe ser un entero >= 1, recibido {value}")


def require_positive(params: Params, *names: str) -> None:
    for name in names:
        if params[name] <= 0:
            raise ValueError(f"el parámetro {name} debe ser positivo, recibido {params[name]}")
