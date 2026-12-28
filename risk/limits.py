"""Límites de riesgo: lee y valida ``config/risk_limits.example.yaml`` (o ``risk_limits.yaml`` si existe).

Si un valor falta o está fuera de rango se lanza ``ValueError`` al arrancar: es mejor no operar que operar con un
límite mal escrito.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from core.config import load_config

CONFIG_NAME = "risk_limits"
# Tope absoluto de ``max_gross_exposure``: el margen Reg T de IBKR deja como mucho 2 × la equity de un día para otro.
MAX_GROSS_LEVERAGE = 2.0


def _fraction(data: Mapping[str, Any], key: str, *, allow_zero: bool = False, upper: float = 1.0) -> float:
    """Lee ``key`` como fracción en (0, upper] (o [0, upper] con ``allow_zero``)."""
    if key not in data:
        raise ValueError(f"falta '{key}' en la configuración de riesgo")
    value = data[key]
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"'{key}' debe ser un número, recibido {value!r}")
    low_ok = value >= 0 if allow_zero else value > 0
    if not (low_ok and value <= upper):
        raise ValueError(f"'{key}' debe estar entre 0 y {upper:g}, recibido {value}")
    return float(value)


@dataclass(frozen=True, slots=True)
class RiskLimits:
    """Límites fijos del motor de riesgo. Todas las fracciones son sobre el capital asignado."""

    allocated_capital: float  # solo valor inicial del simulador; en marcha manda PortfolioState.allocated_capital
    risk_per_trade: float  # máximo a perder por operación si salta el stop
    max_daily_loss: float  # pérdida diaria que bloquea nuevas entradas
    max_total_drawdown: float  # drawdown que activa el kill-switch
    max_exposure_per_asset: float  # valor de una posición / capital asignado
    # Suma de |posiciones| / capital asignado. <= 1: sin apalancamiento; hasta 2 (``MAX_GROSS_LEVERAGE``) usa el margen
    # de la cuenta, y entonces Σ|posiciones| + la nueva + costes nunca pasa de ``max_gross_exposure`` × equity.
    max_gross_exposure: float
    allow_short: bool
    # Techo fijo de entradas nuevas por día (decisión #34, S35). ``None`` = sin techo (compatible).
    # El director decide cuántas hace falta (presupuesto adaptativo) pero NUNCA puede pasar de este número.
    max_trades_per_day: int | None = None
    # Decisión #39 (Sebastián): False = el kill-switch SOLO se activa a mano (app/API). Llegar a ``max_total_drawdown``
    # o un estado no finito ya no lo activan solos: se avisa en el diario/veredicto. ``True`` = comportamiento antiguo.
    kill_switch_auto: bool = True
    # Tope de exposición por clase de activo (``etf: 0.35``); la que no aparezca usa ``max_exposure_per_asset``.
    # Un ETF amplio (SPY) es mucho menos arriesgado que una acción suelta: con un 20 % fijo el tope recortaba casi
    # todas las entradas y el riesgo real quedaba muy por debajo de ``risk_per_trade`` (prueba del 14 dic).
    max_exposure_by_class: Mapping[str, float] = field(default_factory=dict)
    # Bajar el riesgo en las rachas malas sin cerrar nada: ``((0.05, 0.5), (0.075, 0.25))`` = con un drawdown >= 5 %
    # las entradas nuevas arriesgan la mitad y con >= 7,5 % un cuarto. Vacío = no se aplica.
    drawdown_scaling: tuple[tuple[float, float], ...] = ()
    # Valor mínimo de una entrada, en dinero (0 = sin mínimo): por debajo, la comisión mínima fija pesa demasiado. Con
    # poco capital manda ``min_trade_capital_fraction`` × capital, para que un mínimo pensado para 10.000 $ no deje sin
    # operar una cuenta de 200 €. Nunca sube una entrada: solo la salta.
    min_trade_value: float = 0.0
    min_trade_capital_fraction: float = 0.10

    def min_trade(self, capital: float) -> float:
        """Valor mínimo de una entrada nueva con ese capital asignado (0 = sin mínimo)."""
        return min(self.min_trade_value, self.min_trade_capital_fraction * capital)

    @property
    def leverage(self) -> float:
        """Veces la equity que pueden sumar las posiciones (1 = sin margen)."""
        return max(1.0, self.max_gross_exposure)

    def exposure_cap(self, asset_class: str) -> float:
        """Tope de exposición de una posición de esa clase (fracción del capital asignado)."""
        return self.max_exposure_by_class.get(asset_class, self.max_exposure_per_asset)

    def drawdown_scale(self, drawdown: float) -> float:
        """Multiplicador del riesgo de las entradas nuevas según el drawdown (1 = riesgo completo)."""
        scale = 1.0
        for at, mult in self.drawdown_scaling:
            if drawdown >= at - 1e-12:
                scale = min(scale, mult)
        return scale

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
        by_class_raw = data.get("max_exposure_by_class") or {}
        if not isinstance(by_class_raw, Mapping):
            raise ValueError(
                f"'max_exposure_by_class' debe ser un diccionario clase: fracción, recibido {by_class_raw!r}"
            )
        by_class = {str(k): _fraction(by_class_raw, k) for k in by_class_raw}
        steps_raw = data.get("drawdown_scaling") or []
        if not isinstance(steps_raw, list):
            raise ValueError(f"'drawdown_scaling' debe ser una lista de {{at, scale}}, recibido {steps_raw!r}")
        steps: list[tuple[float, float]] = []
        for step in steps_raw:
            if not isinstance(step, Mapping):
                raise ValueError(f"'drawdown_scaling': cada paso es {{at, scale}}, recibido {step!r}")
            steps.append((_fraction(step, "at"), _fraction(step, "scale")))
        min_value = data.get("min_trade_value", 0.0)
        if (
            isinstance(min_value, bool)
            or not isinstance(min_value, int | float)
            or not (math.isfinite(min_value) and min_value >= 0)
        ):
            raise ValueError(f"'min_trade_value' debe ser un número >= 0, recibido {min_value!r}")
        by_capital = {"min_trade_capital_fraction": 0.10, **data}
        return cls(
            allocated_capital=float(capital),
            risk_per_trade=_fraction(data, "risk_per_trade"),
            max_daily_loss=_fraction(data, "max_daily_loss"),
            max_total_drawdown=_fraction(data, "max_total_drawdown"),
            max_exposure_per_asset=_fraction(data, "max_exposure_per_asset"),
            max_gross_exposure=_fraction(data, "max_gross_exposure", upper=MAX_GROSS_LEVERAGE),
            allow_short=allow_short,
            max_trades_per_day=max_trades,
            kill_switch_auto=auto,
            max_exposure_by_class=by_class,
            drawdown_scaling=tuple(sorted(steps)),
            min_trade_value=float(min_value),
            min_trade_capital_fraction=_fraction(by_capital, "min_trade_capital_fraction"),
        )


def load_risk_limits() -> RiskLimits:
    """Lee los límites de ``config/`` con el cargador común."""
    return RiskLimits.from_dict(load_config(CONFIG_NAME))
