"""Estrategia ★1 — seguimiento de tendencia: cruce de medias + canal Donchian (horizonte MEDIUM).

Lógica:
- Dirección = signo de (media rápida − media lenta). Si la separación es menor que ``min_gap`` → FLAT.
- ``strength`` = separación / ``full_gap`` (recortada a 0..1).
- El canal Donchian de las N velas ANTERIORES a la actual confirma o rebaja la confianza: si el cierre lo rompe a
  favor (alcanza o supera el máximo en LONG, alcanza o baja del mínimo en SHORT) la confianza sube a 0,75; con el
  cierre en la mitad contraria del canal baja a 0,25; si no, 0,5.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from core.contracts import Bar, Direction, Horizon, Instrument, Signal
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01, donchian, sma
from strategies.params import require_positive, require_window, resolve_params

STRATEGY_ID = "trend_v1"


class TrendStrategy(BaseStrategy):
    """Cruce de medias con confirmación por canal Donchian."""

    def __init__(self, params: Mapping[str, float] | None = None) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "fast_ma", "slow_ma", "donchian_window")
        require_positive(p, "full_gap")
        if p["fast_ma"] >= p["slow_ma"]:
            raise ValueError("fast_ma debe ser menor que slow_ma")
        if not 0 <= p["min_gap"] < p["full_gap"]:
            raise ValueError("min_gap debe estar entre 0 y full_gap")
        self.fast = int(p["fast_ma"])
        self.slow = int(p["slow_ma"])
        self.channel = int(p["donchian_window"])
        self.min_gap = p["min_gap"]
        self.full_gap = p["full_gap"]
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="tendencia",
                horizon=Horizon.MEDIUM,
                description="Cruce de medias móviles confirmado por canal Donchian",
                params=p,
                min_history=max(self.slow, self.channel + 1),
            )
        )

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        closes = [b.close for b in bars]
        fast = sma(closes, self.fast)
        slow = sma(closes, self.slow)
        gap = (fast - slow) / slow
        if abs(gap) < self.min_gap:
            return self._flat(instrument, now, f"medias juntas ({gap:+.2%}): sin tendencia clara")

        direction = Direction.LONG if gap > 0 else Direction.SHORT
        prior = bars[:-1]  # canal sin la vela actual: si no, su propio máximo nunca se podría romper
        high, low = donchian([b.high for b in prior], [b.low for b in prior], self.channel)
        close = closes[-1]
        position = 0.5 if high == low else clip01((close - low) / (high - low))  # 0 = suelo del canal, 1 = techo
        in_favour = position if direction is Direction.LONG else 1 - position
        breakout = (close >= high) if direction is Direction.LONG else (close <= low)

        if breakout:
            confidence, channel_note = 0.75, "ruptura del canal a favor"
        elif in_favour < 0.5:
            confidence, channel_note = 0.25, "precio en la mitad contraria del canal"
        else:
            confidence, channel_note = 0.5, "precio en la mitad a favor del canal"

        word = "alcista" if direction is Direction.LONG else "bajista"
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=direction,
            strength=clip01(abs(gap) / self.full_gap),
            confidence=confidence,
            horizon=self.metadata.horizon,
            reason=(
                f"tendencia {word}: MA{self.fast} vs MA{self.slow} {gap:+.2%}; Donchian{self.channel}: {channel_note}"
            ),
        )
