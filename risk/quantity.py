"""Paso y mínimo de cantidad por activo: cuántas unidades se pueden comprar o vender de verdad.

Cada activo tiene un **paso** (la cantidad solo puede ser múltiplo de él) y un **mínimo** (por debajo no se
opera). Se leen de la sección ``quantity`` de ``config/risk_limits.example.yaml``, por clase de activo y con
excepciones por símbolo. Lo usan ``risk/`` (redondeo del tamaño), ``portfolio/`` (costes sobre la cantidad que
risk aprobaría) y los brokers (segunda barrera: no envían una cantidad que el broker real no aceptaría).

Reglas:
- Siempre se redondea HACIA ABAJO al paso: nunca se arriesga más que el límite por redondear.
- Si la cantidad redondeada queda por debajo del mínimo → 0 (``risk/`` la bloquea).
- Sin sección ``quantity`` (o sin una clase en ella) se usan los valores por defecto de ``DEFAULT_RULES``:
  unidades enteras para acciones, ETF, índices y futuros (IBKR no acepta fracciones de acción por su API,
  error 10243) y 8 decimales para cripto y forex.
- Los múltiplos del paso se calculan en decimal para que 0,1 + 0,2 no dé 0,30000000000000004 unidades.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, Decimal
from typing import Any

from core.config import load_config
from core.contracts import AssetClass, Instrument
from risk.limits import CONFIG_NAME

# Tolerancia relativa para que 9,9999999999 (error de coma flotante) cuente como 10 pasos y no como 9.
_STEP_TOLERANCE = 1e-9
# Holgura absoluta máxima, en pasos: con millones de pasos la tolerancia relativa nunca debe valer un paso entero.
_MAX_STEP_SLACK = Decimal("1e-6")
_KNOWN_KEYS = {"step", "min", "symbols"}


@dataclass(frozen=True, slots=True)
class QuantityRule:
    """Paso y mínimo de un activo. ``min_quantity`` >= ``step`` > 0."""

    step: float
    min_quantity: float

    def __post_init__(self) -> None:
        for name, value in (("step", self.step), ("min", self.min_quantity)):
            if not (math.isfinite(value) and value > 0):
                raise ValueError(f"'{name}' debe ser un número positivo, recibido {value!r}")
        if self.min_quantity < self.step * (1 - _STEP_TOLERANCE):
            raise ValueError(f"'min' ({self.min_quantity:g}) no puede ser menor que 'step' ({self.step:g})")
        if not _is_whole(_steps(self.min_quantity, self.step)):
            raise ValueError(f"'min' ({self.min_quantity:g}) debe ser múltiplo de 'step' ({self.step:g})")

    @property
    def fractional(self) -> bool:
        """True si admite fracciones de unidad."""
        return Decimal(repr(float(self.step))) % 1 != 0

    def round_down(self, quantity: float) -> float:
        """Mayor múltiplo del paso que no supera ``quantity``; 0 si queda por debajo del mínimo.

        Tolerancia de coma flotante: 9,9999999999 cuenta como 10, pero como mucho se sube un 1e-9 relativo y
        nunca más de una millonésima de paso (así, con millones de pasos, no se cuela un paso de más).
        """
        if not (math.isfinite(quantity) and quantity > 0):
            return 0.0
        exact = _steps(quantity, self.step)
        tolerance = min(exact * Decimal(repr(_STEP_TOLERANCE)), _MAX_STEP_SLACK)
        steps = (exact + tolerance).to_integral_value(rounding=ROUND_FLOOR)
        rounded = float(steps * Decimal(repr(float(self.step))))
        return rounded if steps > 0 and rounded >= self.min_quantity * (1 - _STEP_TOLERANCE) else 0.0

    def accepts(self, quantity: float) -> bool:
        """True si ``quantity`` es un múltiplo del paso y llega al mínimo (lo que el broker aceptaría)."""
        if not (math.isfinite(quantity) and quantity > 0):
            return False
        if quantity < self.min_quantity * (1 - _STEP_TOLERANCE):
            return False
        return _is_whole(_steps(quantity, self.step))


def _steps(quantity: float, step: float) -> Decimal:
    """``quantity / step`` en decimal exacto (a partir de la representación corta de cada float).

    ``float()`` primero: así también valen los escalares de numpy (cuyo ``repr`` es ``np.float64(...)``).
    """
    return Decimal(repr(float(quantity))) / Decimal(repr(float(step)))


def _is_whole(value: Decimal) -> bool:
    """True si ``value`` está a menos de una millonésima de un entero (error de coma flotante)."""
    return abs(value - value.to_integral_value()) <= _MAX_STEP_SLACK


_WHOLE = QuantityRule(step=1.0, min_quantity=1.0)
_EIGHT_DECIMALS = QuantityRule(step=1e-8, min_quantity=1e-8)

DEFAULT_RULES: Mapping[AssetClass, QuantityRule] = {
    AssetClass.STOCK: _WHOLE,
    AssetClass.ETF: _WHOLE,
    AssetClass.INDEX: _WHOLE,
    AssetClass.FUTURE: _WHOLE,
    AssetClass.CRYPTO: _EIGHT_DECIMALS,
    AssetClass.FOREX: _EIGHT_DECIMALS,
}


def _number(data: Mapping[str, Any], key: str, where: str) -> float:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"quantity.{where}.{key} debe ser un número positivo, recibido {value!r}")
    return float(value)


def _rule(data: Any, where: str, allowed: set[str]) -> QuantityRule:
    if not isinstance(data, Mapping):
        raise ValueError(f"quantity.{where} debe ser un diccionario")
    unknown = set(data) - allowed
    if unknown:
        raise ValueError(f"quantity.{where}: claves desconocidas {sorted(unknown)}")
    step = _number(data, "step", where)
    minimum = _number(data, "min", where) if "min" in data else step
    try:
        return QuantityRule(step=step, min_quantity=minimum)
    except ValueError as exc:
        raise ValueError(f"quantity.{where}: {exc}") from exc


@dataclass(frozen=True, slots=True)
class QuantityRules:
    """Reglas de cantidad de todos los activos: por clase y con excepciones por símbolo."""

    by_class: Mapping[AssetClass, QuantityRule] = field(default_factory=lambda: dict(DEFAULT_RULES))
    by_symbol: Mapping[tuple[AssetClass, str], QuantityRule] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> QuantityRules:
        """Construye y valida las reglas desde la sección ``quantity`` (``None`` = valores por defecto)."""
        by_class: dict[AssetClass, QuantityRule] = dict(DEFAULT_RULES)
        by_symbol: dict[tuple[AssetClass, str], QuantityRule] = {}
        if data is None:
            return cls(by_class, by_symbol)
        if not isinstance(data, Mapping):
            raise ValueError("la sección 'quantity' debe ser un diccionario")
        for name, entry in data.items():
            try:
                asset_class = AssetClass(name)
            except ValueError as exc:
                raise ValueError(f"quantity: clase de activo desconocida '{name}'") from exc
            by_class[asset_class] = _rule(entry, name, _KNOWN_KEYS)
            symbols = entry.get("symbols") or {}
            if not isinstance(symbols, Mapping):
                raise ValueError(f"quantity.{name}.symbols debe ser un diccionario")
            for symbol, sym_entry in symbols.items():
                by_symbol[(asset_class, str(symbol))] = _rule(sym_entry, f"{name}.symbols.{symbol}", {"step", "min"})
        return cls(by_class, by_symbol)

    @classmethod
    def from_config(cls) -> QuantityRules:
        """Lee la sección ``quantity`` de la configuración de riesgo (si no está, valores por defecto)."""
        return cls.from_dict(load_config(CONFIG_NAME).get("quantity"))

    def rule_for(self, instrument: Instrument) -> QuantityRule:
        """Regla del activo: la de su símbolo si la hay; si no, la de su clase."""
        rule = self.by_symbol.get((instrument.asset_class, instrument.symbol))
        if rule is not None:
            return rule
        return self.rule_for_class(instrument.asset_class)

    def rule_for_class(self, asset_class: AssetClass) -> QuantityRule:
        """Regla de la clase (sin excepciones por símbolo); si falta, la de ``DEFAULT_RULES``."""
        return self.by_class.get(asset_class, DEFAULT_RULES[asset_class])

    def symbol_rules(self, asset_class: AssetClass) -> list[QuantityRule]:
        """Excepciones por símbolo de una clase."""
        return [rule for (cls, _), rule in self.by_symbol.items() if cls is asset_class]

    def round_down(self, instrument: Instrument, quantity: float) -> float:
        """Atajo de ``rule_for(instrument).round_down(quantity)``."""
        return self.rule_for(instrument).round_down(quantity)

    def accepts(self, instrument: Instrument, quantity: float) -> bool:
        """Atajo de ``rule_for(instrument).accepts(quantity)``."""
        return self.rule_for(instrument).accepts(quantity)
