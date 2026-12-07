"""Plantilla base para todas las estrategias.

Cada una de las +10 estrategias hereda de ``BaseStrategy`` e implementa ``_generate``. La clase base se
encarga de lo que no puede fallar en ninguna: impedir que una estrategia vea datos del futuro y
garantizar que siempre devuelve un voto válido con su motivo.

Una estrategia NO decide tamaños ni envía órdenes: solo vota. El tamaño lo propone ``portfolio/`` y lo
aprueba ``risk/``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from core.contracts import Bar, Direction, Horizon, Instrument, LookAheadError, Signal


@dataclass(frozen=True, slots=True)
class StrategyMetadata:
    """Ficha de la estrategia (aparece en la app y en el registro de validación)."""

    strategy_id: str  # único y estable, p. ej. "trend_ma_v1"
    family: str  # tendencia, reversion, momentum, ruptura, volatilidad, relativo, eventos...
    horizon: Horizon
    description: str
    params: Mapping[str, float | int | str] = field(default_factory=dict)
    min_history: int = 1  # velas mínimas para poder votar


class BaseStrategy(ABC):
    """Interfaz común de todas las estrategias."""

    def __init__(self, metadata: StrategyMetadata) -> None:
        self.metadata = metadata

    @property
    def strategy_id(self) -> str:
        return self.metadata.strategy_id

    def on_bars(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        """Punto de entrada único: recibe el histórico hasta ``now`` y devuelve un voto.

        Comprueba que ninguna vela esté disponible después de ``now`` (point-in-time) y que vengan ordenadas por
        cierre sin repetir (desordenadas, "la última" no sería la más reciente). Si no hay
        suficiente historia, vota FLAT en lugar de inventar una señal.
        """
        future = [b for b in bars if b.available_at > now]
        if future:
            raise LookAheadError(
                f"{self.strategy_id}: {len(future)} vela(s) con available_at posterior a {now.isoformat()}"
            )
        if any(b.instrument != instrument for b in bars):
            raise ValueError(f"{self.strategy_id}: velas de otro instrumento mezcladas")
        if any(cur.timestamp <= prev.timestamp for prev, cur in zip(bars, bars[1:], strict=False)):
            raise ValueError(f"{self.strategy_id}: las velas deben venir ordenadas por cierre y sin repetir")
        if len(bars) < self.metadata.min_history:
            return self._flat(instrument, now, f"historia insuficiente ({len(bars)}/{self.metadata.min_history})")

        signal = self._generate(instrument, bars, now)
        if signal.strategy_id != self.strategy_id or signal.instrument != instrument:
            raise ValueError(f"{self.strategy_id}: la señal no corresponde a esta estrategia o instrumento")
        if signal.generated_at > now:
            raise LookAheadError(f"{self.strategy_id}: señal fechada en el futuro")
        return signal

    @abstractmethod
    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        """Lógica propia de cada estrategia. ``bars`` ya está comprobado y ordenado por ``on_bars``."""

    def _flat(self, instrument: Instrument, now: datetime, reason: str) -> Signal:
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=Direction.FLAT,
            strength=0.0,
            confidence=0.0,
            horizon=self.metadata.horizon,
            reason=reason,
        )
