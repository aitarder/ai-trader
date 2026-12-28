"""Baja volatilidad entre acciones (horizonte LONG, solo compras, solo velas de 1 día).

Idea: las acciones más tranquilas han rendido parecido a la media con menos riesgo. Medido el 25-12-2026 en 2012-2022
(las 500 más negociadas de cada mes, 28 pb ida y vuelta): +5,4 % al año ajustado al riesgo con t 2,1. NO llegó al
mínimo fijado antes de medir (t 2,4), así que solo compite con dinero simulado (``config/paper_twin``) y no vota en el
paper de IBKR salvo que pase ``tools/validar_todo``.

- Una vez al mes: todo se calcula con el último cierre de mes ya cerrado, así que el voto no cambia hasta el siguiente.
- Volatilidad = desviación típica de los últimos ``vol_window`` retornos diarios hasta ese cierre.
- El ``top_fraction`` de acciones más tranquilas del universo → LONG; el resto se abstiene (FLAT con confianza 0). Nunca
  SHORT. Se compara solo con acciones: un ETF de bonos ganaría siempre.
- Las que salen del grupo se cierran por la salida por tiempo del director (``time_exit.max_holding_bars``).
- ``strength`` = 0,5 en el borde del grupo y 1 en la más tranquila. ``confidence`` = 0,5.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

from core.bars import usual_spacing
from core.contracts import AssetClass, Bar, Direction, Horizon, Instrument, LookAheadError, Signal
from core.interfaces import BarReader
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import stdev
from strategies.momentum import SPACING_BARS
from strategies.params import require_window, resolve_params

STRATEGY_ID = "low_volatility_v1"
MONTH_BARS = 23  # sesiones que caben como mucho en un mes


def _is_daily(bars: Sequence[Bar]) -> bool:
    return usual_spacing(bars[-SPACING_BARS:]) >= timedelta(hours=23)  # un cambio de hora deja días de 23 h


def month_end(bars: Sequence[Bar]) -> datetime | None:
    """Cierre de la última vela de un mes ya acabado (hay detrás una de otro mes), o ``None``."""
    for prev, cur in zip(bars[-2::-1], bars[:0:-1], strict=True):
        if (prev.timestamp.year, prev.timestamp.month) != (cur.timestamp.year, cur.timestamp.month):
            return prev.timestamp
    return None


class LowVolatilityStrategy(BaseStrategy):
    """Compra las acciones más tranquilas del universo y revisa la lista una vez al mes."""

    def __init__(
        self, reader: BarReader, universe: Sequence[Instrument], params: Mapping[str, float] | None = None
    ) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "vol_window", "min_universe")
        if not 0 < p["top_fraction"] <= 0.5:
            raise ValueError("top_fraction debe estar entre 0 (excluido) y 0,5")
        self.vol_window = int(p["vol_window"])
        self.top_fraction = p["top_fraction"]
        self.min_universe = int(p["min_universe"])
        self.reader = reader
        self.universe = tuple(i for i in dict.fromkeys(universe) if i.asset_class is AssetClass.STOCK)
        # Volatilidad de cada acción para un mismo (now, cierre de mes): sin esto, cada voto releería todo el universo.
        self._cache_key: tuple[datetime, datetime] | None = None
        self._cache: dict[Instrument, float] = {}
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="volatilidad",
                horizon=Horizon.LONG,
                description="Compra las acciones con menos volatilidad en 12 meses; se revisa cada mes",
                params=p,
                min_history=self.vol_window + 2,
            )
        )

    def _volatility(self, bars: Sequence[Bar], end: datetime) -> float | None:
        """Volatilidad hasta el cierre ``end``. ``None`` si falta historia o la acción no cotizó ese día."""
        closes = [b.close for b in bars if b.timestamp <= end][-self.vol_window - 1 :]
        if len(closes) <= self.vol_window or not any(b.timestamp == end for b in bars) or not _is_daily(bars):
            return None
        return stdev([b / a - 1 for a, b in zip(closes, closes[1:], strict=False)], self.vol_window)

    def _universe_volatility(self, now: datetime, end: datetime) -> dict[Instrument, float]:
        if self._cache_key != (now, end):
            found: dict[Instrument, float] = {}
            for peer in self.universe:
                bars = self.reader.latest(peer, as_of=now, count=self.vol_window + MONTH_BARS + 2)
                if any(b.available_at > now for b in bars):
                    raise LookAheadError(f"{self.strategy_id}: el lector devolvió velas futuras de {peer.symbol}")
                if (vol := self._volatility(bars, end)) is not None:
                    found[peer] = vol
            self._cache_key, self._cache = (now, end), found
        return self._cache

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        if instrument not in self.universe:
            return self._flat(instrument, now, f"{instrument.symbol} no es una acción del universo")
        if not _is_daily(bars):
            return self._flat(instrument, now, "solo funciona con velas de 1 día")
        end = month_end(bars)
        own = None if end is None else self._volatility(bars, end)
        if end is None or own is None:
            return self._flat(instrument, now, f"sin {self.vol_window} sesiones de historia al cierre del último mes")
        vols = {**self._universe_volatility(now, end), instrument: own}
        n = len(vols)
        if n < self.min_universe:
            return self._flat(instrument, now, f"solo {n} acciones con datos (mínimo {self.min_universe})")

        picks = max(1, round(n * self.top_fraction))
        rank = 1 + sum(1 for peer, vol in vols.items() if (vol, peer.symbol) < (own, instrument.symbol))
        note = f"volatilidad diaria {own:.2%} al cierre de {end.date().isoformat()}, puesto {rank} de {n}"
        if rank > picks:
            return self._flat(instrument, now, f"fuera de las {picks} más tranquilas: {note}")
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=Direction.LONG,
            strength=1.0 if picks == 1 else 1.0 - 0.5 * (rank - 1) / (picks - 1),
            confidence=0.5,
            horizon=self.metadata.horizon,
            reason=f"entre las {picks} acciones más tranquilas: {note}",
        )
