"""Controles antes de cada entrada nueva (20 dic, decisión de Sebastián tras perder −289,71 con 7 cortos seguidos).

Determinista (sin IA ni azar), point-in-time (solo velas con ``available_at <= now``) y solo para entradas: cerrar
siempre está permitido y nunca se tocan las posiciones abiertas. Tres controles, todos con velas diarias (con velas
intradía, la última de cada día es su cierre, igual que ``risk.vol_target``):

1. **Tendencia del activo:** un corto solo si el último cierre está por debajo de su media de ``sma_days`` días;
   un largo, solo si está por encima.
2. **Tendencia del mercado (amplitud):** de los activos del universo con historia suficiente, la parte cuyo cierre
   está por encima de su media. Con ``breadth_block`` o más (el mercado sube) no se abren cortos; con
   ``1 − breadth_block`` o menos (baja) no se abren largos. Sale del propio universo, sin depender de un índice.
3. **Tope por sentido:** como mucho ``max_same_direction`` posiciones abiertas en el mismo sentido. Ampliar una
   posición que ya existe no cuenta como nueva.

Sin historia suficiente (menos de ``min_days`` cierres) un control no se aplica, igual que ``vol_target``. Así un
activo recién llegado no queda bloqueado por falta de datos, y el director tampoco propone sin historia.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from core.config import load_config
from core.contracts import Bar, Direction, Instrument, LookAheadError, PortfolioState
from core.interfaces import BarReader

_DAY = timedelta(days=1)
_INTRADAY = timedelta(hours=20)


@dataclass(frozen=True, slots=True)
class EntryFilterParams:
    """Sección ``entry_filters`` de ``config/risk_limits``."""

    enabled: bool = True
    sma_days: int = 50  # media de cierres diarios que marca la tendencia
    min_days: int = 30  # cierres mínimos para aplicar un control
    breadth_block: float = 0.6  # parte del universo al alza desde la que no se abren cortos (y simétrico para largos)
    min_breadth_assets: int = 5  # activos con historia necesarios para medir el mercado
    max_same_direction: int = 2  # posiciones abiertas en el mismo sentido (0 = sin tope)

    def __post_init__(self) -> None:
        if not 2 <= self.min_days <= self.sma_days:
            raise ValueError("entry_filters: hace falta 2 <= min_days <= sma_days")
        if not 0.5 <= self.breadth_block <= 1:
            raise ValueError("entry_filters.breadth_block debe estar en [0,5, 1]")
        if self.min_breadth_assets < 1 or self.max_same_direction < 0:
            raise ValueError("entry_filters: min_breadth_assets >= 1 y max_same_direction >= 0")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> EntryFilterParams:
        if not data:
            return cls(enabled=False)
        enabled = data.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("entry_filters.enabled debe ser true o false")
        values: dict[str, Any] = {}
        for key, kind in (
            ("sma_days", int),
            ("min_days", int),
            ("breadth_block", float),
            ("min_breadth_assets", int),
            ("max_same_direction", int),
        ):
            if key in data:
                raw = data[key]
                if isinstance(raw, bool) or not isinstance(raw, int | float) or (kind is int and raw != int(raw)):
                    raise ValueError(f"entry_filters.{key} debe ser un número{' entero' if kind is int else ''}")
                values[key] = kind(raw)
        return cls(enabled=enabled, **values)


def load_entry_filter_params() -> EntryFilterParams:
    return EntryFilterParams.from_dict(load_config("risk_limits").get("entry_filters"))


def _daily_closes(bars: Sequence[Bar]) -> list[float]:
    closes: dict[Any, float] = {}
    for bar in bars:
        closes[bar.timestamp.date()] = bar.close  # en orden: la última vela del día se queda
    return [closes[d] for d in sorted(closes)]


class EntryFilters:
    """Dice si una entrada nueva pasa los controles; ``check`` devuelve el motivo del bloqueo o ``None``."""

    def __init__(
        self, reader: BarReader, universe: Sequence[Instrument], params: EntryFilterParams | None = None
    ) -> None:
        self.reader = reader
        self.universe = tuple(universe)
        self.params = params if params is not None else load_entry_filter_params()
        self._breadth_cache: tuple[datetime, float | None] | None = None

    def _closes(self, instrument: Instrument, now: datetime) -> list[float]:
        days = self.params.sma_days
        bars = self.reader.latest(instrument, as_of=now, count=days + 1)
        if len(bars) >= 2:
            spacing = bars[-1].timestamp - bars[-2].timestamp
            if timedelta(0) < spacing < _INTRADAY:  # velas intradía: las que cubran ``sma_days`` días
                per_day = -(-_DAY // spacing)
                bars = self.reader.latest(instrument, as_of=now, count=(days + 1) * per_day + 1)
        if any(b.available_at > now for b in bars):
            raise LookAheadError(f"el lector devolvió velas de {instrument.symbol} posteriores a {now.isoformat()}")
        return _daily_closes(bars)[-days:]

    def trend(self, instrument: Instrument, now: datetime) -> int | None:
        """+1 si el último cierre está por encima de su media, −1 si está por debajo, ``None`` sin historia."""
        closes = self._closes(instrument, now)
        if len(closes) < self.params.min_days:
            return None
        mean = sum(closes) / len(closes)
        if closes[-1] > mean:
            return 1
        if closes[-1] < mean:
            return -1
        return 0

    def breadth(self, now: datetime) -> float | None:
        """Parte del universo con el cierre por encima de su media (``None`` si hay pocos activos con historia)."""
        if self._breadth_cache is not None and self._breadth_cache[0] == now:
            return self._breadth_cache[1]
        trends = [t for t in (self.trend(i, now) for i in self.universe) if t is not None]
        value = sum(1 for t in trends if t > 0) / len(trends) if len(trends) >= self.params.min_breadth_assets else None
        self._breadth_cache = (now, value)
        return value

    def check(self, state: PortfolioState, instrument: Instrument, direction: Direction, now: datetime) -> str | None:
        p = self.params
        if not p.enabled or direction is Direction.FLAT:
            return None
        short = direction is Direction.SHORT
        side = "corto" if short else "largo"

        if p.max_same_direction > 0:
            same = [
                pos
                for pos in state.positions
                if pos.quantity != 0 and (pos.quantity < 0) == short and pos.instrument != instrument
            ]
            if len(same) >= p.max_same_direction:
                return (
                    f"ya hay {len(same)} posiciones en {side} (tope {p.max_same_direction}): "
                    "no se suma más riesgo en el mismo sentido"
                )

        trend = self.trend(instrument, now)
        if trend is not None and ((short and trend > 0) or (not short and trend < 0)):
            where = "por encima" if trend > 0 else "por debajo"
            return (
                f"{instrument.symbol} cierra {where} de su media de {p.sma_days} días: "
                f"un {side} iría contra su tendencia"
            )

        breadth = self.breadth(now)
        if breadth is not None:
            if short and breadth >= p.breadth_block - 1e-9:
                return f"el mercado sube ({breadth:.0%} del universo sobre su media): no se abren cortos"
            if not short and breadth <= 1 - p.breadth_block + 1e-9:
                return f"el mercado baja (solo {breadth:.0%} del universo sobre su media): no se abren largos"
        return None
