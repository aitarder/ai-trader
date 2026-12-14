"""Límites de riesgo: lee y valida ``config/risk_limits.example.yaml`` (o ``risk_limits.yaml`` si existe).

Si un valor falta o está fuera de rango se lanza ``ValueError`` al arrancar: es mejor no operar que operar con un
límite mal escrito.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from core.config import load_config

CONFIG_NAME = "risk_limits"


def _fraction(data: Mapping[str, Any], key: str, *, allow_zero: bool = False) -> float:
    """Lee ``key`` como fracción en (0, 1] (o [0, 1] con ``allow_zero``)."""
    if key not in data:
        raise ValueError(f"falta '{key}' en la configuración de riesgo")
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"'{key}' debe ser un número, recibido {value!r}")
    low_ok = value >= 0 if allow_zero else value > 0
    if not (low_ok and value <= 1):
        raise ValueError(f"'{key}' debe estar entre 0 y 1, recibido {value}")
    return float(value)


@dataclass(frozen=True, slots=True)
class RiskLimits:
    """Límites fijos del motor de riesgo. Todas las fracciones son sobre el capital asignado."""

    allocated_capital: float  # solo valor inicial del simulador; en marcha manda PortfolioState.allocated_capital
    risk_per_trade: float  # máximo a perder por operación si salta el stop
    max_daily_loss: float  # pérdida diaria que bloquea nuevas entradas
    max_total_drawdown: float  # drawdown que activa el kill-switch
    max_exposure_per_asset: float  # valor de una posición / capital asignado
    max_gross_exposure: float  # suma de |posiciones| / capital asignado (<= 1: sin apalancamiento)
    allow_short: bool
    # Techo fijo de entradas nuevas por día (decisión #34, S35). ``None`` = sin techo (compatible).
    # El director decide cuántas hace falta (presupuesto adaptativo) pero NUNCA puede pasar de este número.
    max_trades_per_day: int | None = None
    # Decisión #39 (Sebastián): False = el kill-switch SOLO se activa a mano (app/API). Llegar a ``max_total_drawdown``
    # o un estado no finito ya no lo activan solos: se avisa en el diario/veredicto. ``True`` = comportamiento antiguo.
    kill_switch_auto: bool = True

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RiskLimits:
        """Construye y valida los límites a partir del diccionario de configuración."""
        capital = data.get("allocated_capital")
        if (
            isinstance(capital, bool)
            or not isinstance(capital, int | float)
            or not (math.isfinite(capital) and capital > 0)
        ):
            raise ValueError(f"'allocated_capital' debe ser un número positivo, recibido {capital!r}")
        allow_short = data.get("allow_short")
        if not isinstance(allow_short, bool):
            raise ValueError(f"'allow_short' debe ser true o false, recibido {allow_short!r}")
        max_trades = data.get("max_trades_per_day")
        if max_trades is not None and (
            isinstance(max_trades, bool) or not isinstance(max_trades, int) or max_trades < 1
        ):
            raise ValueError(f"'max_trades_per_day' debe ser un entero >= 1 (o faltar), recibido {max_trades!r}")
        auto = data.get("kill_switch_auto", True)
        if not isinstance(auto, bool):
            raise ValueError(f"'kill_switch_auto' debe ser true o false, recibido {auto!r}")
        return cls(
            allocated_capital=float(capital),
            risk_per_trade=_fraction(data, "risk_per_trade"),
            max_daily_loss=_fraction(data, "max_daily_loss"),
            max_total_drawdown=_fraction(data, "max_total_drawdown"),
            max_exposure_per_asset=_fraction(data, "max_exposure_per_asset"),
            max_gross_exposure=_fraction(data, "max_gross_exposure"),
            allow_short=allow_short,
            max_trades_per_day=max_trades,
            kill_switch_auto=auto,
        )


def load_risk_limits() -> RiskLimits:
    """Lee los límites de ``config/`` con el cargador común."""
    return RiskLimits.from_dict(load_config(CONFIG_NAME))
