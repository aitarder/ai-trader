"""Contratos comunes entre módulos.

Es la frontera entre los módulos de Carlos (data, strategies, validation, events) y los de Sebastián (risk,
portfolio, backtest_and_sim, execution, engine). Todos los tipos que viajan de un módulo a otro viven aquí.

Regla: cambiar algo de este archivo (o de ``core/interfaces.py``) se avisa en el PR y lo aprueba el otro.

Diseño:
- Tipos inmutables (``frozen=True``): un dato que ya se emitió no se puede modificar después.
- Todas las fechas en UTC y con zona horaria: evita errores al mezclar mercados de distintos países.
- ``available_at`` en cada dato: es la base del backtest point-in-time (requisito confirmado 1).
"""

from __future__ import annotations

import math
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


class StopKind(StrEnum):
    """Tipo de stop de una posición (decisión #29): lo elige el director (``portfolio/``) por operación."""

    FIXED = "fixed"  # nivel fijo: precio de entrada × (1 ∓ stop_distance)
    TRAILING = (
        "trailing"  # sigue al mejor precio desde la entrada, siempre a ``stop_distance`` de él (solo sube en largos)
    )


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
    # Identificador permanente (los tickers se reutilizan; lo da ``data/universe.py``). No participa en la igualdad
    # ni en el hash: así dos ``Instrument`` iguales de siempre siguen siendo iguales y las claves de diccionario,
    # el almacén y los tests existentes no cambian.
    instrument_id: str | None = field(default=None, compare=False)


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
    strength: float  # 0..1: intensidad (0 = nada, 1 = señal extrema según los parámetros de la estrategia)
    confidence: float  # 0..1: fiabilidad según la propia estrategia (0,5 = normal; sin calibrar, lo hace portfolio/)
    horizon: Horizon
    reason: str  # explicación corta para el diario de decisiones
    # S33: nivel de PRECIO del stop que propone la estrategia (p. ej. ``key_levels_v1``), opcional. El director lo usa
    # si cae entre su stop mínimo y máximo (``portfolio/market_context``); antes se leía del texto de ``reason``.
    suggested_stop: float | None = None

    def __post_init__(self) -> None:
        _require_utc("generated_at", self.generated_at)
        _require_unit_interval("strength", self.strength)
        _require_unit_interval("confidence", self.confidence)
        if not self.reason.strip():
            raise ValueError("toda señal debe explicar su motivo")
        if self.suggested_stop is not None and not (math.isfinite(self.suggested_stop) and self.suggested_stop > 0):
            raise ValueError(f"suggested_stop debe ser un precio positivo, recibido {self.suggested_stop}")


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
    proposed_fraction: float  # fracción del capital asignado que se acepta PERDER si salta el stop (riesgo)
    stop_distance: float  # distancia al stop como fracción del precio (p. ej. 0.05 = 5 %), calculada por portfolio/
    contributing_signals: tuple[Signal, ...]
    reason: str
    # Tipo de stop (decisión #29). Opcional y con valor por defecto compatible: sin él, stop fijo como hasta ahora.
    stop_kind: StopKind = StopKind.FIXED

    def __post_init__(self) -> None:
        _require_utc("created_at", self.created_at)
        _require_unit_interval("probability", self.probability)
        _require_unit_interval("proposed_fraction", self.proposed_fraction)
        if self.direction is not Direction.FLAT and not 0 < self.stop_distance < 1:
            raise ValueError("stop_distance debe estar entre 0 y 1 para abrir posición")


@dataclass(frozen=True, slots=True)
class RiskVerdict:
    """Respuesta determinista de ``risk/`` a una propuesta.

    Reglas fijas:
    - Cantidad = capital asignado × min(proposed_fraction, risk_per_trade) / (precio × stop_distance),
      recortada por los límites de exposición.
    - ``approved_quantity`` va SIN signo: el sentido lo da ``proposal.direction``.
    - ``Direction.FLAT`` = cerrar toda la posición de ese activo; se aprueba SIEMPRE (también con kill-switch),
      con ``approved_quantity`` = tamaño absoluto de la posición.
    - Con el kill-switch activo, o pérdida diaria / drawdown en el límite, se bloquea toda entrada nueva.
      Llegar al drawdown máximo ACTIVA el kill-switch, que sigue activo hasta que una persona lo desactive.
      Manda ``risk.kill_switch.KillSwitch``; ``PortfolioState.kill_switch_active`` es su copia (la rellena el motor).
      Se bloquea si cualquiera de los dos está activo.
    - SHORT se bloquea mientras ``allow_short`` sea false. Abrir en contra de una posición abierta se bloquea
      (primero hay que cerrarla con FLAT). FLAT sin posición se bloquea con motivo "nada que cerrar".
    - La cantidad se redondea HACIA ABAJO al paso de cantidad del activo y, si no llega a su mínimo, queda en 0
      → BLOCK. Paso y mínimo por clase de activo y por símbolo en la sección ``quantity`` de la config de riesgo
      (``risk.quantity``); por defecto, unidades enteras en acciones, ETF, índices y futuros (IBKR no acepta
      fracciones de acción por API) y 8 decimales en cripto y forex.
    - REDUCE = algún límite (exposición o ``risk_per_trade``) recorta la cantidad; se compara con la cantidad
      pedida YA redondeada, así que el redondeo por sí solo no es REDUCE.
    - "En el límite" = ``valor >= límite - 1e-9`` (tolerancia de coma flotante).
    - Determinista = misma propuesta + mismo estado (incluido el del kill-switch) → mismo veredicto.
      ``KillSwitch`` tiene ``to_dict``/``from_dict`` para que el motor (S5) lo guarde entre reinicios.
    - En un FLAT, ``checks`` solo informa; nunca bloquea salvo "nothing_to_close".
    - Un estado con NaN o infinito (cash, equity, pico, inicio de día o una posición) bloquea toda entrada nueva
      con su motivo (sin clave propia en ``checks``); los FLAT se siguen aprobando.
    - Exposición: el activo propio se valora a ``price``; las demás posiciones a su ``last_price``.
      ``max_gross_exposure`` va de 0 a 2: hasta 1 sin apalancamiento; por encima usa el margen de la cuenta (2 es
      el tope Reg T de IBKR). Además una entrada nunca deja Σ|posiciones| + costes por encima de L × equity, con
      L = max(1, ``max_gross_exposure``); con L = 1: valor nuevo + costes <= cash − 2 × valor de los cortos. Tras
      pérdidas la equity es menor que el capital asignado y los topes por sí solos dejarían operar a crédito. Ese
      recorte marca ``gross_exposure`` (es REDUCE solo si cambia la cantidad ya redondeada, como los demás). El
      riesgo por operación (``risk_per_trade``) y el tope por activo no cambian con el margen.
    - Claves fijas de ``checks``: kill_switch, daily_loss, drawdown, exposure_per_asset, gross_exposure,
      short_not_allowed, opposite_position, nothing_to_close.
    """

    proposal: TradeProposal
    decision: RiskDecision
    approved_quantity: float  # 0 si se bloquea
    reasons: tuple[str, ...]
    estimated_costs: float  # comisiones + spread + slippage esperados, en la moneda del activo
    checks: dict[str, bool] = field(default_factory=dict)  # nombre del límite -> True si se ha EXCEDIDO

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
    last_price: float  # último precio conocido en ``PortfolioState.as_of`` (para exposición y equity)


@dataclass(frozen=True, slots=True)
class PortfolioState:
    """Foto de la cuenta en un instante. La usan ``portfolio/``, ``risk/`` y la app.

    Todo se calcula sobre ``allocated_capital`` (el capital asignado por el usuario), nunca sobre el saldo total.
    Este valor manda sobre el de ``config/`` (el de config solo es el valor inicial del simulador).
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
        if not (math.isfinite(self.allocated_capital) and self.allocated_capital > 0):
            raise ValueError(f"allocated_capital debe ser positivo y finito, recibido {self.allocated_capital}")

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
