"""Lectura y validación de ``config/portfolio.example.yaml`` (o ``config/portfolio.yaml`` si existe)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from core.config import load_config
from core.contracts import Horizon


@dataclass(frozen=True, slots=True)
class CorrelationGroup:
    """Estrategias que votan casi lo mismo: cuentan como ``n / (1 + (n − 1)·rho)`` votos."""

    strategies: frozenset[str]
    rho: float


@dataclass(frozen=True, slots=True)
class PortfolioParams:
    """Parámetros del director. Ver comentarios del YAML para el significado de cada uno."""

    min_probability: float
    full_probability: float
    base_risk: float
    exit_threshold: float
    max_bar_age_days: float
    correlation_groups: tuple[CorrelationGroup, ...]
    mc_seed: int
    mc_paths: int
    mc_lookback: int
    mc_min_returns: int
    mc_horizons: Mapping[Horizon, int] = field(default_factory=dict)
    atr_period: int = 14
    atr_multiple: float = 2.0
    stop_min: float = 0.005
    stop_max: float = 0.30
    max_exposure: float = (
        1.0  # tope del nominal por activo (fracción del capital): el de risk/ (max_exposure_per_asset)
    )
    max_risk_per_trade: float = 1.0  # tope del riesgo por operación de risk/ (risk_per_trade), para estimar costes

    def __post_init__(self) -> None:
        if not 0.5 <= self.min_probability < self.full_probability <= 1:
            raise ValueError("hace falta 0,5 <= min_probability < full_probability <= 1")
        if not 0 < self.base_risk <= 1:
            raise ValueError("base_risk debe estar en (0, 1]")
        if not 0 <= self.exit_threshold <= 1:
            raise ValueError("exit_threshold debe estar entre 0 y 1")
        if self.max_bar_age_days <= 0:
            raise ValueError("max_bar_age_days debe ser positivo")
        seen: set[str] = set()
        for group in self.correlation_groups:
            if not 0 <= group.rho <= 1:
                raise ValueError(f"rho debe estar entre 0 y 1, recibido {group.rho}")
            if not group.strategies:
                raise ValueError("un grupo de correlación no puede estar vacío")
            repeated = seen & group.strategies
            if repeated:
                raise ValueError(f"estrategias en más de un grupo: {sorted(repeated)}")
            seen |= group.strategies
        if self.mc_paths < 1 or self.mc_lookback < 2 or not 2 <= self.mc_min_returns <= self.mc_lookback:
            raise ValueError("monte_carlo: n_paths >= 1 y 2 <= min_returns <= lookback")
        if set(self.mc_horizons) != set(Horizon) or any(v < 1 for v in self.mc_horizons.values()):
            raise ValueError("monte_carlo.horizons necesita short, medium y long como enteros >= 1")
        if self.atr_period < 1 or self.atr_multiple <= 0:
            raise ValueError("stop: atr_period >= 1 y atr_multiple > 0")
        if not 0 < self.stop_min <= self.stop_max < 1:
            raise ValueError("stop: hace falta 0 < min_distance <= max_distance < 1")
        if not 0 < self.max_exposure <= 1:
            raise ValueError("max_exposure debe estar en (0, 1]")
        if not 0 < self.max_risk_per_trade <= 1:
            raise ValueError("max_risk_per_trade debe estar en (0, 1]")


def _number(section: Mapping[str, Any], key: str, where: str) -> float:
    value = section.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"config/portfolio.{where}{key} debe ser un número")
    return float(value)


def _integer(section: Mapping[str, Any], key: str, where: str) -> int:
    value = _number(section, key, where)
    if value != int(value):
        raise ValueError(f"config/portfolio.{where}{key} debe ser un entero")
    return int(value)


def _section(data: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = data.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"config/portfolio: falta la sección {key}")
    return value


def params_from_dict(
    data: Mapping[str, Any], *, max_exposure: float = 1.0, max_risk_per_trade: float = 1.0
) -> PortfolioParams:
    """Convierte el diccionario del YAML en ``PortfolioParams`` validados.

    ``max_exposure`` = ``max_exposure_per_asset`` y ``max_risk_per_trade`` = ``risk_per_trade`` de
    ``config/risk_limits``: con ellos se estima el coste sobre el nominal que ``risk/`` aprobaría de verdad (si no,
    con comisión mínima, el coste porcentual sale demasiado bajo).
    """
    groups: list[CorrelationGroup] = []
    for raw in data.get("correlation_groups") or []:
        if not isinstance(raw, dict) or not isinstance(raw.get("strategies"), list):
            raise ValueError("config/portfolio.correlation_groups: cada grupo necesita strategies (lista) y rho")
        groups.append(CorrelationGroup(frozenset(str(s) for s in raw["strategies"]), _number(raw, "rho", "grupo.")))
    mc = _section(data, "monte_carlo")
    horizons = _section(mc, "horizons")
    stop = _section(data, "stop")
    return PortfolioParams(
        min_probability=_number(data, "min_probability", ""),
        full_probability=_number(data, "full_probability", ""),
        base_risk=_number(data, "base_risk", ""),
        exit_threshold=_number(data, "exit_threshold", ""),
        max_bar_age_days=_number(data, "max_bar_age_days", ""),
        correlation_groups=tuple(groups),
        mc_seed=_integer(mc, "seed", "monte_carlo."),
        mc_paths=_integer(mc, "n_paths", "monte_carlo."),
        mc_lookback=_integer(mc, "lookback", "monte_carlo."),
        mc_min_returns=_integer(mc, "min_returns", "monte_carlo."),
        mc_horizons={h: _integer(horizons, h.value, "monte_carlo.horizons.") for h in Horizon},
        atr_period=_integer(stop, "atr_period", "stop."),
        atr_multiple=_number(stop, "atr_multiple", "stop."),
        stop_min=_number(stop, "min_distance", "stop."),
        stop_max=_number(stop, "max_distance", "stop."),
        max_exposure=max_exposure,
        max_risk_per_trade=max_risk_per_trade,
    )


def _risk_number(risk: Mapping[str, Any], key: str) -> float:
    value = risk.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"config/risk_limits.{key} debe ser un número")
    return float(value)


def load_params() -> PortfolioParams:
    """Parámetros de ``config/portfolio(.example).yaml`` + los topes de exposición y de riesgo por operación de
    ``config/risk_limits``."""
    risk = load_config("risk_limits")
    return params_from_dict(
        load_config("portfolio"),
        max_exposure=_risk_number(risk, "max_exposure_per_asset"),
        max_risk_per_trade=_risk_number(risk, "risk_per_trade"),
    )
