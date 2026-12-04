"""Contratos comunes entre módulos.

Este archivo es la frontera entre el Equipo A (risk, validation, portfolio, simulación, ejecución) y el
Equipo B (data, strategies, events, engine_ai). Todos los tipos que viajan de un módulo a otro viven aquí.

Regla: cambiar algo de este archivo requiere la aprobación de los dos en el Pull Request.

Diseño:
- Tipos inmutables (``frozen=True``): un dato que ya se emitió no se puede modificar después.
- Todas las fechas en UTC y con zona horaria: evita errores al mezclar mercados de distintos países.
- ``available_at`` en cada dato: es la base del backtest point-in-time (requisito confirmado 1).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class LookAheadError(RuntimeError):
    """Se lanza cuando algún código intenta leer un dato que aún no estaba disponible."""


def _require_utc(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} debe llevar zona horaria (UTC)")


def _require_unit_interval(name: str, value: float) -> None:
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"{name} debe estar entre 0 y 1, recibido {value}")


class AssetClass(StrEnum):
    """Tipo de mercado. Los índices se operan vía ETF, futuros o CFD."""

    STOCK = "stock"
    ETF = "etf"
    INDEX = "index"
    FUTURE = "future"
    CRYPTO = "crypto"
    FOREX = "forex"


class Direction(StrEnum):
    """Voto de una estrategia sobre un activo."""

    LONG = "long"
    SHORT = "short"
    FLAT = "flat"  # quedarse fuera / cerrar


class Horizon(StrEnum):
    """Horizonte temporal de una estrategia."""

    SHORT = "short"  # horas a días
    MEDIUM = "medium"  # días a semanas
    LONG = "long"  # semanas a meses


class RiskDecision(StrEnum):
    """Veredicto del motor de riesgo sobre una orden propuesta."""

    APPROVE = "approve"
    REDUCE = "reduce"
    BLOCK = "block"


@dataclass(frozen=True, slots=True)
class Instrument:
    """Activo operable."""

    symbol: str
    asset_class: AssetClass
    currency: str = "USD"
    exchange: str | None = None


@dataclass(frozen=True, slots=True)
class Bar:
    """Vela OHLCV point-in-time.

    ``timestamp`` es el cierre de la vela; ``available_at`` es cuándo pudimos conocerla de verdad
    (puede ser posterior por retrasos del proveedor). El backtest solo puede usarla si
    ``available_at <= ahora``.
    """

    instrument: Instrument
    timestamp: datetime
    available_at: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    def __post_init__(self) -> None:
        _require_utc("timestamp", self.timestamp)
        _require_utc("available_at", self.available_at)
        if self.available_at < self.timestamp:
            raise ValueError("available_at no puede ser anterior al cierre de la vela")
        if min(self.open, self.high, self.low, self.close) <= 0:
            raise ValueError("los precios deben ser positivos")
        if not (self.low <= min(self.open, self.close) and self.high >= max(self.open, self.close)):
            raise ValueError("OHLC incoherente: low/high no envuelven a open/close")
        if self.volume < 0:
            raise ValueError("el volumen no puede ser negativo")


@dataclass(frozen=True, slots=True)
class Signal:
    """Voto de una estrategia (salida de ``strategies/``, entrada de ``portfolio/``)."""

    strategy_id: str
    instrument: Instrument
    generated_at: datetime
    direction: Direction
    strength: float  # 0..1: cuánto convence la señal
    confidence: float  # 0..1: fiabilidad estimada por la propia estrategia
    horizon: Horizon
    reason: str  # explicación corta para el diario de decisiones

    def __post_init__(self) -> None:
        _require_utc("generated_at", self.generated_at)
        _require_unit_interval("strength", self.strength)
        _require_unit_interval("confidence", self.confidence)
        if not self.reason.strip():
            raise ValueError("toda señal debe explicar su motivo")


@dataclass(frozen=True, slots=True)
class MarketEvent:
    """Evento estructurado (salida de ``events/``)."""

    event_id: str
    detected_at: datetime
    category: str  # p. ej. "geopolitica", "resultados", "miedo", "ipo"
    instruments: tuple[Instrument, ...]
    impact: float  # 0..1
    expected_direction: Direction
    urgency: float  # 0..1
    confidence: float  # 0..1
    summary: str

    def __post_init__(self) -> None:
        _require_utc("detected_at", self.detected_at)
        for name in ("impact", "urgency", "confidence"):
            _require_unit_interval(name, getattr(self, name))


@dataclass(frozen=True, slots=True)
class TradeProposal:
    """Propuesta del director (``portfolio/``) que debe pasar por ``risk/``."""

    instrument: Instrument
    created_at: datetime
    direction: Direction
    probability: float  # probabilidad de éxito tras votación ML + Monte Carlo
    proposed_fraction: float  # fracción del capital asignado que se propone arriesgar
    contributing_signals: tuple[Signal, ...]
    reason: str

    def __post_init__(self) -> None:
        _require_utc("created_at", self.created_at)
        _require_unit_interval("probability", self.probability)
        _require_unit_interval("proposed_fraction", self.proposed_fraction)


@dataclass(frozen=True, slots=True)
class RiskVerdict:
    """Respuesta determinista de ``risk/`` a una propuesta."""

    proposal: TradeProposal
    decision: RiskDecision
    approved_quantity: float  # 0 si se bloquea
    reasons: tuple[str, ...]
    estimated_costs: float  # comisiones + spread + slippage esperados, en la moneda del activo
    checks: dict[str, bool] = field(default_factory=dict)  # nombre del límite -> superado sí/no

    def __post_init__(self) -> None:
        if self.approved_quantity < 0:
            raise ValueError("approved_quantity no puede ser negativa")
        if self.decision is RiskDecision.BLOCK and self.approved_quantity != 0:
            raise ValueError("una orden bloqueada no puede tener cantidad aprobada")
        if not self.reasons:
            raise ValueError("el riesgo siempre explica su veredicto")


@dataclass(frozen=True, slots=True)
class DecisionRecord:
    """Entrada del diario de decisiones: por qué entró, redujo o se quedó fuera."""

    decided_at: datetime
    verdict: RiskVerdict
    mode: str  # "backtest", "paper" o "live"
    notes: str = ""


@dataclass(frozen=True, slots=True)
class Position:
    """Posición abierta. ``quantity`` positiva = larga, negativa = corta."""

    instrument: Instrument
    quantity: float
    avg_price: float


@dataclass(frozen=True, slots=True)
class PortfolioState:
    """Foto de la cuenta en un instante. La usan ``portfolio/``, ``risk/`` y la app.

    Todo se calcula sobre ``allocated_capital`` (el capital asignado por el usuario), nunca sobre el saldo total.
    """

    as_of: datetime
    allocated_capital: float
    cash: float
    equity: float  # cash + valor de mercado de las posiciones
    peak_equity: float  # máximo histórico de equity (para el drawdown)
    day_start_equity: float  # equity al empezar el día (para la pérdida diaria)
    positions: tuple[Position, ...] = ()
    kill_switch_active: bool = False

    def __post_init__(self) -> None:
        _require_utc("as_of", self.as_of)
        if self.allocated_capital <= 0:
            raise ValueError("allocated_capital debe ser positivo")

    @property
    def drawdown(self) -> float:
        """Caída desde el máximo, entre 0 y 1."""
        return 0.0 if self.peak_equity <= 0 else max(0.0, 1 - self.equity / self.peak_equity)

    @property
    def daily_loss(self) -> float:
        """Pérdida del día como fracción del capital asignado (0 si va ganando)."""
        return max(0.0, (self.day_start_equity - self.equity) / self.allocated_capital)


@dataclass(frozen=True, slots=True)
class Fill:
    """Ejecución real o simulada de una orden aprobada por ``risk/``."""

    instrument: Instrument
    filled_at: datetime
    quantity: float  # positiva = compra, negativa = venta
    price: float
    costs: float  # comisión + spread + slippage pagados

    def __post_init__(self) -> None:
        _require_utc("filled_at", self.filled_at)
        if self.price <= 0 or self.costs < 0:
            raise ValueError("precio positivo y costes no negativos")
