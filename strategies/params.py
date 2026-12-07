"""Lectura y validación de los parámetros de las estrategias (``config/strategies.example.yaml``)."""

from __future__ import annotations

import math
from collections.abc import Mapping

from core.config import load_config
from core.contracts import AssetClass

Params = dict[str, float]


def resolve_params(strategy_id: str, params: Mapping[str, float] | None) -> Params:
    """Devuelve los parámetros de ``strategy_id``.

    Con ``params=None`` usa los de la config. Si se pasan ``params``, sustituyen a los de la config clave a clave
    (así un test puede cambiar solo uno). Una clave que no está en la config es un error (evita erratas).
    Un valor no finito (NaN o infinito) también es un error: ``nan <= 0`` es falso, así que pasaría las demás
    comprobaciones y dejaría la estrategia muda sin avisar (p. ej. ``bb_std=nan`` nunca ve un extremo).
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
    for key, value in base.items():
        if not math.isfinite(value):
            raise ValueError(f"{strategy_id}.{key} debe ser un número finito, recibido {value}")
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


def resolve_params_by_class(
    strategy_id: str,
    params: Mapping[str, float] | None = None,
    by_asset_class: Mapping[str, Mapping[str, float]] | None = None,
) -> tuple[Params, dict[AssetClass, Params]]:
    """Parámetros por defecto y, aparte, los de cada clase de activo con sustituciones (estrategias v2).

    La sección de la config puede traer una subsección opcional ``by_asset_class: {crypto: {lookback: 21}}``; cada
    clase sustituye SOLO las claves que nombra y hereda el resto. Orden de prioridad: ``params`` explícitos (se aplican
    a todas las clases) > ``by_asset_class`` > valores por defecto de la sección. ``by_asset_class`` pasado como
    argumento reemplaza al de la config (para tests y validación). Sin subsección, el resultado es el de siempre y el
    diccionario por clase sale vacío.
    """
    section = load_config("strategies").get(strategy_id)
    if not isinstance(section, dict):
        raise ValueError(f"config/strategies: falta la sección {strategy_id}")
    raw = dict(section)
    configured = raw.pop("by_asset_class", None)
    if by_asset_class is not None:
        configured = by_asset_class
    if configured is None:
        configured = {}
    if not isinstance(configured, Mapping):
        raise ValueError(f"{strategy_id}.by_asset_class debe ser un diccionario clase → parámetros")
    base: Params = {}
    for key, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"config/strategies.{strategy_id}.{key} debe ser un número")
        base[str(key)] = float(value)

    def merge(start: Params, extra: Mapping[str, float], label: str) -> Params:
        unknown = set(extra) - set(base)
        if unknown:
            raise ValueError(f"{label}: parámetros desconocidos {sorted(unknown)}")
        merged = dict(start)
        for key, value in extra.items():
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ValueError(f"{label}.{key} debe ser un número")
            merged[key] = float(value)
        for key, value in merged.items():
            if not math.isfinite(value):
                raise ValueError(f"{label}.{key} debe ser un número finito, recibido {value}")
        return merged

    explicit = dict(params or {})
    default = merge(base, explicit, strategy_id)
    per_class: dict[AssetClass, Params] = {}
    for name, overrides in configured.items():
        try:
            asset_class = AssetClass(str(name))
        except ValueError:
            raise ValueError(f"{strategy_id}.by_asset_class: clase de activo desconocida {name!r}") from None
        if not isinstance(overrides, Mapping):
            raise ValueError(f"{strategy_id}.by_asset_class.{name} debe ser un diccionario de parámetros")
        per_class[asset_class] = merge(
            merge(base, overrides, f"{strategy_id}.by_asset_class.{name}"), explicit, strategy_id
        )
    return default, per_class
