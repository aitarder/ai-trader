"""Estrategia ★2 — reversión a la media: RSI + bandas de Bollinger (horizonte SHORT).

Lógica:
- Si hay tendencia fuerte (eficiencia de Kaufman >= ``max_efficiency``) → FLAT: en tendencia, lo "extremo"
  suele seguir siéndolo.
- Caída extrema (RSI <= ``rsi_oversold`` Y cierre por debajo de la banda inferior) → LONG.
- Subida extrema (RSI >= ``rsi_overbought`` Y cierre por encima de la banda superior) → SHORT.
- Cualquier otro caso → FLAT.
- ``strength`` = media de lo que el RSI se pasa del umbral (escala hasta 0/100) y de lo que el precio se sale de
  la banda (escala hasta el doble de ``bb_std``).
- ``confidence`` = 0,75 en mercado plano, bajando linealmente hasta 0,25 al acercarse a ``max_efficiency``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from core.contracts import Bar, Direction, Horizon, Instrument, Signal
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import bollinger_z, clip01, efficiency_ratio, rsi
from strategies.params import require_positive, require_window, resolve_params

STRATEGY_ID = "mean_reversion_v1"


class MeanReversionStrategy(BaseStrategy):
    """Compra caídas extremas y vende subidas extremas, solo en mercado lateral."""

    def __init__(self, params: Mapping[str, float] | None = None) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "rsi_period", "bb_window", "trend_window")
        require_positive(p, "bb_std")
        if not 0 < p["rsi_oversold"] < p["rsi_overbought"] < 100:
            raise ValueError("hace falta 0 < rsi_oversold < rsi_overbought < 100")
        if not 0 < p["max_efficiency"] <= 1:
            raise ValueError("max_efficiency debe estar entre 0 y 1")
        self.rsi_period = int(p["rsi_period"])
        self.oversold = p["rsi_oversold"]
        self.overbought = p["rsi_overbought"]
        self.bb_window = int(p["bb_window"])
        self.bb_std = p["bb_std"]
        self.trend_window = int(p["trend_window"])
        self.max_efficiency = p["max_efficiency"]
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="reversion",
                horizon=Horizon.SHORT,
                description="Reversión a la media con RSI y bandas de Bollinger, filtrada por tendencia",
                params=p,
                min_history=max(self.rsi_period + 1, self.bb_window, self.trend_window + 1),
            )
        )

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        closes = [b.close for b in bars]
        er = efficiency_ratio(closes, self.trend_window)
        if er >= self.max_efficiency:
            return self._flat(instrument, now, f"tendencia fuerte (eficiencia {er:.2f}): no se opera reversión")

        r = rsi(closes, self.rsi_period)
        z = bollinger_z(closes, self.bb_window)
        if r <= self.oversold and z <= -self.bb_std:
            direction = Direction.LONG
            rsi_excess = (self.oversold - r) / self.oversold
            note = f"caída extrema: RSI {r:.1f} <= {self.oversold:g} y precio {z:+.2f}σ bajo la banda"
        elif r >= self.overbought and z >= self.bb_std:
            direction = Direction.SHORT
            rsi_excess = (r - self.overbought) / (100 - self.overbought)
            note = f"subida extrema: RSI {r:.1f} >= {self.overbought:g} y precio {z:+.2f}σ sobre la banda"
        else:
            return self._flat(instrument, now, f"sin extremo: RSI {r:.1f}, Bollinger {z:+.2f}σ")

        band_excess = (abs(z) - self.bb_std) / self.bb_std
        strength = clip01(0.5 * clip01(rsi_excess) + 0.5 * clip01(band_excess))
        confidence = 0.25 + 0.5 * (1 - er / self.max_efficiency)
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=direction,
            strength=strength,
            confidence=clip01(confidence),
            horizon=self.metadata.horizon,
            reason=f"{note}; mercado lateral (eficiencia {er:.2f})",
        )
