"""Modelo de costes: comisión + impuesto de compra + medio spread + slippage. **Única fuente de costes** del sistema.

Lo usan ``risk/`` (``RiskVerdict.estimated_costs``), ``portfolio/`` y el simulador a través de la interfaz
``core.interfaces.CostEstimator``. Los valores salen de la sección ``costs`` de ``config/risk_limits.example.yaml``.

Signo de ``quantity``: **positiva = compra, negativa = venta** (solo importa para el impuesto de compra). Un llamador
que no sepa el lado pasa la cantidad en positivo y se cobra el impuesto (lado prudente).

Fórmula para ``q`` unidades a ``price`` (``notional = |q| × price``):
    comisión = max(commission_min, commission_per_unit × |q| + commission_rate × notional)
    si commission_max_rate > 0: comisión = min(comisión, commission_max_rate × notional)   (tope de IBKR: 1 % del
    valor en acciones de EE. UU. y cripto; importa con órdenes pequeñas, donde el mínimo sería más del 1 %).
    commission_max_rate 0 o ausente = sin tope.
    impuesto = buy_tax_rate × notional solo si q > 0 (compra)
    spread + slippage = notional × (half_spread + slippage)
Con cantidad 0 no hay operación y el coste es 0.

Parámetros: primero los de la clase de activo (``costs.stock``, ``costs.etf``…); si el ``exchange`` del instrumento
tiene entrada en ``costs.exchanges``, sus claves sustituyen a las de la clase. Si la entrada de la bolsa define
``commission_per_unit`` o ``commission_rate``, **toda la comisión** sale de ella (las claves de comisión que no
ponga valen 0 / sin tope), para no mezclar una comisión por acción de EE. UU. con un porcentaje europeo.
Una entrada de bolsa puede llevar ``by_asset_class: {etf: {buy_tax_rate: 0}}``: sobrescrituras por clase de activo
que se aplican encima de las de la bolsa (p. ej. los ETF europeos no pagan impuesto de compra). Sin la subsección,
todo igual.
Acciones, ETF e índices en una moneda distinta de USD **sin** entrada de su bolsa dan ``ValueError`` (no se usan en
silencio los costes de EE. UU., que son más baratos).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from core.config import load_config
from core.contracts import AssetClass, Instrument
from risk.limits import CONFIG_NAME

_RATE_KEYS = (
    "commission_per_unit",
    "commission_rate",
    "commission_min",
    "commission_max_rate",
    "half_spread",
    "slippage",
    "buy_tax_rate",
)
_KNOWN_KEYS = set(_RATE_KEYS)
EXCHANGES_KEY = "exchanges"
BY_CLASS_KEY = "by_asset_class"
# Clases cuyas comisiones por defecto son las de EE. UU.: fuera de USD exigen una entrada de su bolsa.
_US_DEFAULT_CLASSES = {AssetClass.STOCK, AssetClass.ETF, AssetClass.INDEX}


def _non_negative(data: Mapping[str, Any], key: str, where: str) -> float:
    value = data.get(key, 0.0)
    if isinstance(value, bool) or not isinstance(value, int | float) or not (math.isfinite(value) and value >= 0):
        raise ValueError(f"costs.{where}.{key} debe ser un número >= 0, recibido {value!r}")
    return float(value)


def _validate_keys(data: Mapping[str, Any], where: str) -> None:
    unknown = set(data) - _KNOWN_KEYS
    if unknown:
        raise ValueError(f"costs.{where}: claves desconocidas {sorted(unknown)}")
    if "commission_per_unit" in data and "commission_rate" in data:
        raise ValueError(f"costs.{where}: usa commission_per_unit O commission_rate, nunca las dos")
    for key in data:
        _non_negative(data, key, where)


@dataclass(frozen=True, slots=True)
class CostParams:
    """Costes de una clase de activo (o de una bolsa). Solo una de ``commission_per_unit`` o ``commission_rate``
    es > 0. ``commission_max_rate`` 0 = sin tope. ``buy_tax_rate`` se cobra solo en compras."""

    commission_per_unit: float = 0.0
    commission_rate: float = 0.0
    commission_min: float = 0.0
    commission_max_rate: float = 0.0  # tope de la comisión como fracción del valor (0 = sin tope)
    half_spread: float = 0.0
    slippage: float = 0.0
    buy_tax_rate: float = 0.0

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], where: str) -> CostParams:
        """Valida una entrada de la sección ``costs``."""
        _validate_keys(data, where)
        return cls(**{key: _non_negative(data, key, where) for key in _RATE_KEYS})

    def with_override(self, data: Mapping[str, Any]) -> CostParams:
        """Copia con las claves de ``data`` (ya validadas) sustituidas; ver la regla de la comisión en el módulo."""
        base = self
        if "commission_per_unit" in data or "commission_rate" in data:
            base = replace(
                self, commission_per_unit=0.0, commission_rate=0.0, commission_min=0.0, commission_max_rate=0.0
            )
        changes: dict[str, Any] = {key: float(value) for key, value in data.items()}
        return replace(base, **changes)


class CostModel:
    """Implementa ``CostEstimator``: coste total pesimista de una operación en la moneda del activo."""

    def __init__(
        self,
        params: Mapping[AssetClass, CostParams],
        exchanges: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> None:
        self._params = dict(params)
        self._exchanges: dict[str, dict[str, Any]] = {}
        self._exchange_classes: dict[str, dict[AssetClass, dict[str, Any]]] = {}
        for name, entry in (exchanges or {}).items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError(f"costs.{EXCHANGES_KEY}: nombre de bolsa inválido {name!r}")
            where = f"{EXCHANGES_KEY}.{name}"
            if not isinstance(entry, Mapping):
                raise ValueError(f"costs.{where} debe ser un diccionario")
            plain = {k: v for k, v in entry.items() if k != BY_CLASS_KEY}
            _validate_keys(plain, where)
            key = name.strip().upper()
            if key in self._exchanges:
                raise ValueError(f"costs.{EXCHANGES_KEY}: bolsa '{name}' repetida")
            self._exchanges[key] = plain
            self._exchange_classes[key] = self._parse_by_class(entry.get(BY_CLASS_KEY), where)

    @staticmethod
    def _parse_by_class(data: Any, where: str) -> dict[AssetClass, dict[str, Any]]:
        """Valida ``by_asset_class`` de una bolsa (clave = clase de activo, valores = claves de coste)."""
        if data is None:
            return {}
        if not isinstance(data, Mapping):
            raise ValueError(f"costs.{where}.{BY_CLASS_KEY} debe ser un diccionario")
        parsed: dict[AssetClass, dict[str, Any]] = {}
        for name, entry in data.items():
            try:
                asset_class = AssetClass(name)
            except ValueError as exc:
                raise ValueError(f"costs.{where}.{BY_CLASS_KEY}: clase de activo desconocida '{name}'") from exc
            if not isinstance(entry, Mapping):
                raise ValueError(f"costs.{where}.{BY_CLASS_KEY}.{name} debe ser un diccionario")
            _validate_keys(entry, f"{where}.{BY_CLASS_KEY}.{name}")
            parsed[asset_class] = dict(entry)
        return parsed

    @classmethod
    def from_dict(cls, costs: Mapping[str, Any]) -> CostModel:
        """Construye el modelo desde la sección ``costs`` (clave = clase de activo, más ``exchanges`` opcional)."""
        params: dict[AssetClass, CostParams] = {}
        exchanges: Mapping[str, Any] = {}
        for name, entry in costs.items():
            if not isinstance(entry, Mapping):
                raise ValueError(f"costs.{name} debe ser un diccionario")
            if name == EXCHANGES_KEY:
                exchanges = entry
                continue
            try:
                asset_class = AssetClass(name)
            except ValueError as exc:
                raise ValueError(f"costs: clase de activo desconocida '{name}'") from exc
            params[asset_class] = CostParams.from_dict(entry, name)
        return cls(params, exchanges)

    @classmethod
    def from_config(cls) -> CostModel:
        """Lee la sección ``costs`` de la configuración de riesgo."""
        costs = load_config(CONFIG_NAME).get("costs")
        if not isinstance(costs, Mapping):
            raise ValueError("falta la sección 'costs' en la configuración de riesgo")
        return cls.from_dict(costs)

    def params_for(self, instrument: Instrument) -> CostParams:
        """Parámetros de la clase del activo con la sobrescritura de su bolsa, si la hay.

        Sin costes configurados para la clase no se opera (``KeyError``), aunque la bolsa tenga entrada.
        Acciones, ETF e índices fuera de USD sin entrada de su bolsa → ``ValueError``: los costes por defecto son los
        de EE. UU., más baratos que los europeos, y usarlos en silencio infravaloraría los costes.
        """
        try:
            base = self._params[instrument.asset_class]
        except KeyError as exc:
            raise KeyError(f"no hay costes configurados para '{instrument.asset_class}'") from exc
        exchange = (instrument.exchange or "").strip().upper()
        override = self._exchanges.get(exchange) if exchange else None
        if override is not None:
            params = base.with_override(override)
            by_class = self._exchange_classes.get(exchange, {}).get(instrument.asset_class)
            return params.with_override(by_class) if by_class else params
        if instrument.asset_class in _US_DEFAULT_CLASSES and instrument.currency.strip().upper() != "USD":
            raise ValueError(
                f"costes desconocidos para {instrument.symbol} ({instrument.exchange}, {instrument.currency}): "
                f"añade costs.{EXCHANGES_KEY}.{exchange or '<EXCHANGE>'} en config/risk_limits"
            )
        return base

    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        """Coste total para ``quantity`` unidades a ``price``: positiva = compra (paga impuesto), negativa = venta."""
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
        tax = p.buy_tax_rate * notional if quantity > 0 else 0.0
        return commission + tax + notional * (p.half_spread + p.slippage)
