"""Carga de ``config/validation.yaml`` (o del ejemplo) con validación estricta.

Este módulo lee las secciones de C4 (``periods_per_year``, ``thresholds``, ``walk_forward``). Otras secciones (p. ej.
``advanced`` de C6) se ignoran aquí y las lee su propio código.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields
from datetime import timedelta
from pathlib import Path
from typing import Any

from core.config import CONFIG_DIR, load_config
from core.contracts import AssetClass
from validation.walk_forward import WalkForwardConfig


@dataclass(frozen=True, slots=True)
class ValidationThresholds:
    """Umbrales de aprobado (PROVISIONAL: los deciden Carlos y Sebastián)."""

    require_walk_forward: bool
    min_folds: int
    min_positive_folds: float
    min_trades: int
    min_sharpe: float
    max_drawdown: float
    min_profit_factor: float
    min_expectancy: float
    min_deflated_sharpe: float

    def __post_init__(self) -> None:
        if self.min_folds < 1 or self.min_trades < 0:
            raise ValueError("thresholds: min_folds >= 1 y min_trades >= 0")
        for name in ("min_positive_folds", "max_drawdown", "min_deflated_sharpe"):
            value = getattr(self, name)
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"thresholds.{name}: debe estar entre 0 y 1")
        for name in ("min_sharpe", "min_profit_factor", "min_expectancy"):
            if not math.isfinite(getattr(self, name)):
                raise ValueError(f"thresholds.{name}: debe ser un número finito")

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ValidationThresholds:
        """Exige todas las claves y rechaza las desconocidas (una errata no debe pasar en silencio)."""
        expected = {f.name for f in fields(cls)}
        missing, unknown = expected - raw.keys(), raw.keys() - expected
        if missing or unknown:
            raise ValueError(f"thresholds: faltan {sorted(missing)} / sobran {sorted(map(str, unknown))}")
        values: dict[str, Any] = {}
        for f in fields(cls):
            value = raw[f.name]
            if f.type == "bool":
                if not isinstance(value, bool):
                    raise ValueError(f"thresholds.{f.name}: debe ser true o false")
            elif isinstance(value, bool) or not isinstance(value, int | float):
                raise ValueError(f"thresholds.{f.name}: debe ser un número")
            elif not math.isfinite(value):
                raise ValueError(f"thresholds.{f.name}: debe ser un número finito")
            elif f.type == "int":
                if value != int(value):
                    raise ValueError(f"thresholds.{f.name}: debe ser un entero")
                value = int(value)
            else:
                value = float(value)
            values[f.name] = value
        return cls(**values)


@dataclass(frozen=True, slots=True)
class ValidationSettings:
    """Configuración de C4 ya validada."""

    periods_per_year: Mapping[AssetClass, float]
    thresholds: ValidationThresholds
    walk_forward: WalkForwardConfig

    def periods_per_year_for(self, asset_classes: Iterable[AssetClass]) -> float:
        """Periodos por año de una cartera: el MAYOR de sus activos (con cripto → 365, equity diaria)."""
        values = [self.periods_per_year[a] for a in set(asset_classes)]
        if not values:
            raise ValueError("hace falta al menos una clase de activo")
        return max(values)


def _section(raw: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = raw.get(key)
    if not isinstance(value, Mapping):
        raise ValueError(f"config de validación: falta la sección '{key}'")
    return value


def parse_validation_config(raw: Mapping[str, Any], *, default_embargo: timedelta) -> ValidationSettings:
    """Convierte el YAML en ``ValidationSettings``. ``default_embargo`` = embargo de ``config/data`` (splits)."""
    ppy_raw = _section(raw, "periods_per_year")
    ppy: dict[AssetClass, float] = {}
    for asset_class in AssetClass:
        value = ppy_raw.get(asset_class.value)
        if isinstance(value, bool) or not isinstance(value, int | float) or not 0 < value < math.inf:
            raise ValueError(f"periods_per_year.{asset_class.value}: falta o no es positivo")
        ppy[asset_class] = float(value)
    return ValidationSettings(
        periods_per_year=ppy,
        thresholds=ValidationThresholds.from_dict(_section(raw, "thresholds")),
        walk_forward=WalkForwardConfig.from_dict(_section(raw, "walk_forward"), default_embargo=default_embargo),
    )


def load_validation_settings(
    *, default_embargo: timedelta | None = None, config_dir: Path = CONFIG_DIR
) -> ValidationSettings:
    """Lee ``config/validation.yaml`` (o el ejemplo). Sin ``default_embargo`` usa el de ``config/data``."""
    if default_embargo is None:
        from data.config import load_data_config  # import tardío: solo hace falta si no se da el embargo

        default_embargo = load_data_config().split.embargo
    return parse_validation_config(load_config("validation", config_dir), default_embargo=default_embargo)
