"""Modelo de costes: comisión + medio spread + slippage. **Única fuente de costes** del sistema.

Lo usan ``risk/`` (``RiskVerdict.estimated_costs``), ``portfolio/`` y el simulador a través de la interfaz
``core.interfaces.CostEstimator``. Los valores salen de la sección ``costs`` de ``config/risk_limits.example.yaml``.

Fórmula para ``|quantity|`` unidades a ``price``:
    comisión = max(commission_min, commission_per_unit × |q|)   (acciones, ETF, futuros)
             o max(commission_min, commission_rate × |q| × price) (cripto, forex, índices)
    y, si ``commission_max_rate`` > 0, como mucho commission_max_rate × |q| × price (IBKR Pro Fixed en
    acciones de EE. UU.: máximo 1 % del valor de la orden; importa con órdenes pequeñas, donde el mínimo de
    1 USD sería más del 1 %)
    spread + slippage = |q| × price × (half_spread + slippage)
Con cantidad 0 no hay operación y el coste es 0.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from core.config import load_config
from core.contracts import AssetClass, Instrument
from risk.limits import CONFIG_NAME

_KNOWN_KEYS = {
    "commission_per_unit",
    "commission_rate",
    "commission_min",
    "commission_max_rate",
    "half_spread",
    "slippage",
}


def _non_negative(data: Mapping[str, Any], key: str, where: str) -> float:
    value = data.get(key, 0.0)
    if isinstance(value, bool) or not isinstance(value, int | float) or not (math.isfinite(value) and value >= 0):
        raise ValueError(f"costs.{where}.{key} debe ser un número >= 0, recibido {value!r}")
    return float(value)


@dataclass(frozen=True, slots=True)
class CostParams:
    """Costes de una clase de activo. Solo una de ``commission_per_unit`` o ``commission_rate`` es > 0."""

    commission_per_unit: float = 0.0
    commission_rate: float = 0.0
    commission_min: float = 0.0
    commission_max_rate: float = 0.0  # tope de la comisión como fracción del valor (0 = sin tope)
    half_spread: float = 0.0
    slippage: float = 0.0

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], where: str) -> CostParams:
        """Valida una entrada de la sección ``costs``."""
        unknown = set(data) - _KNOWN_KEYS
        if unknown:
            raise ValueError(f"costs.{where}: claves desconocidas {sorted(unknown)}")
        if "commission_per_unit" in data and "commission_rate" in data:
            raise ValueError(f"costs.{where}: usa commission_per_unit O commission_rate, nunca las dos")
        return cls(**{key: _non_negative(data, key, where) for key in _KNOWN_KEYS})


class CostModel:
    """Implementa ``CostEstimator``: coste total pesimista de una operación en la moneda del activo."""

    def __init__(self, params: Mapping[AssetClass, CostParams]) -> None:
        self._params = dict(params)

    @classmethod
    def from_dict(cls, costs: Mapping[str, Any]) -> CostModel:
        """Construye el modelo desde la sección ``costs`` (clave = clase de activo)."""
        params: dict[AssetClass, CostParams] = {}
        for name, entry in costs.items():
            try:
                asset_class = AssetClass(name)
            except ValueError as exc:
                raise ValueError(f"costs: clase de activo desconocida '{name}'") from exc
            if not isinstance(entry, Mapping):
                raise ValueError(f"costs.{name} debe ser un diccionario")
            params[asset_class] = CostParams.from_dict(entry, name)
        return cls(params)

    @classmethod
    def from_config(cls) -> CostModel:
        """Lee la sección ``costs`` de la configuración de riesgo."""
        costs = load_config(CONFIG_NAME).get("costs")
        if not isinstance(costs, Mapping):
            raise ValueError("falta la sección 'costs' en la configuración de riesgo")
        return cls.from_dict(costs)

    def params_for(self, instrument: Instrument) -> CostParams:
        """Parámetros de la clase del activo; sin costes configurados no se opera (``KeyError``)."""
        try:
            return self._params[instrument.asset_class]
        except KeyError as exc:
            raise KeyError(f"no hay costes configurados para '{instrument.asset_class}'") from exc

    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        """Coste total (comisión + spread + slippage) para ``|quantity|`` unidades a ``price``."""
        if not (math.isfinite(price) and price > 0):
            raise ValueError(f"el precio debe ser positivo y finito, recibido {price}")
        if not math.isfinite(quantity):
            raise ValueError(f"la cantidad debe ser finita, recibido {quantity}")
        units = abs(quantity)
        if units == 0:
            return 0.0
        p = self.params_for(instrument)
        notional = units * price
        commission = max(p.commission_min, p.commission_per_unit * units + p.commission_rate * notional)
        if p.commission_max_rate > 0:
            commission = min(commission, p.commission_max_rate * notional)
        return commission + notional * (p.half_spread + p.slippage)
