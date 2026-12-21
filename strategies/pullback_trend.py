"""Retroceso a favor de la tendencia (RSI corto + media larga), horizonte SHORT.

Idea: en un valor que va al alza, una caída exagerada de pocas velas suele recuperarse. Es lo contrario de
``mean_reversion_v1``, que se queda FLAT cuando hay tendencia fuerte: aquí la tendencia es la condición. Gana sobre
todo los días en que las de tendencia y ruptura pierden (entradas en las caídas), así que diversifica la votación.

- Tendencia: cierre por encima de la media de ``trend_window`` velas → solo LONG; por debajo → solo SHORT
  (si ``allow_short`` = 1; con 0 vota FLAT).
- Disparo: RSI de ``rsi_period`` velas <= ``entry_rsi`` (largos) o >= 100 - ``entry_rsi`` (cortos) en alguna de
  las últimas ``hold_bars`` velas (sin estado: mismo ``now`` → mismo voto).
- Se mantiene mientras el cierre no haya recuperado la media corta de ``exit_ma`` velas; al recuperarla, FLAT
  (salida). Si la tendencia se rompe (el cierre cruza la media larga), FLAT.
- ``strength`` = clip((entry_rsi - RSI mínimo del disparo) / entry_rsi, 0, 1), con un suelo de 0,3.
- ``confidence`` = 0,5. ``suggested_stop`` = cierre ∓ ``stop_atr`` x ATR(14).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from core.contracts import Bar, Direction, Horizon, Instrument, Signal
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01, rsi, sma
from strategies.params import require_positive, require_window, resolve_params

STRATEGY_ID = "pullback_trend_v1"
ATR_PERIOD = 14
MIN_STRENGTH = 0.3


def atr(bars: Sequence[Bar], period: int = ATR_PERIOD) -> float:
    """ATR simple de las últimas ``period`` velas (necesita ``period + 1``)."""
    trs = [
        max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close))
        for prev, cur in zip(bars[-period - 1 : -1], bars[-period:], strict=True)
    ]
    return sum(trs) / period


class PullbackTrendStrategy(BaseStrategy):
    """Compra caídas cortas en tendencia alcista (y vende rebotes en bajista si se permiten cortos)."""

    def __init__(self, params: Mapping[str, float] | None = None) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "trend_window", "rsi_period", "exit_ma", "hold_bars")
        require_positive(p, "entry_rsi", "stop_atr")
        if p["entry_rsi"] >= 50:
            raise ValueError("entry_rsi debe estar entre 0 y 50")
        if p["allow_short"] not in (0.0, 1.0):
            raise ValueError("allow_short debe ser 0 o 1")
        self.trend_window = int(p["trend_window"])
        self.rsi_period = int(p["rsi_period"])
        self.exit_ma = int(p["exit_ma"])
        self.hold_bars = int(p["hold_bars"])
        self.entry_rsi = p["entry_rsi"]
        self.stop_atr = p["stop_atr"]
        self.allow_short = p["allow_short"] == 1.0
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="reversion",
                horizon=Horizon.SHORT,
                description="Retroceso a favor de la tendencia: RSI corto extremo del lado de la media larga",
                params=p,
                min_history=max(self.trend_window, self.rsi_period + self.hold_bars, ATR_PERIOD) + 1,
            )
        )

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        closes = [b.close for b in bars]
        close = closes[-1]
        trend = sma(closes, self.trend_window)
        long = close > trend
        if not long and not self.allow_short:
            return self._flat(instrument, now, f"precio bajo la media de {self.trend_window}: sin tendencia alcista")
        exit_level = sma(closes, self.exit_ma)
        recovered = close >= exit_level if long else close <= exit_level
        if recovered:
            return self._flat(instrument, now, f"precio del lado de salida de la media de {self.exit_ma} velas")
        n = len(closes)
        extreme: float | None = None
        for k in range(n - 1, n - 1 - self.hold_bars, -1):  # disparo más reciente en las últimas hold_bars velas
            value = rsi(closes[: k + 1], self.rsi_period)
            hit = value <= self.entry_rsi if long else value >= 100 - self.entry_rsi
            if hit:
                extreme = value if extreme is None else (min(extreme, value) if long else max(extreme, value))
        if extreme is None:
            side = "sobreventa" if long else "sobrecompra"
            return self._flat(instrument, now, f"tendencia sin {side} reciente (RSI {self.rsi_period})")
        depth = (self.entry_rsi - extreme) if long else (extreme - (100 - self.entry_rsi))
        strength = max(MIN_STRENGTH, clip01(depth / self.entry_rsi))
        stop_gap = self.stop_atr * atr(bars)
        stop = close - stop_gap if long else close + stop_gap
        trend_word = "alcista" if long else "bajista"
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=Direction.LONG if long else Direction.SHORT,
            strength=strength,
            confidence=0.5,
            horizon=self.metadata.horizon,
            reason=f"retroceso en tendencia {trend_word}: RSI({self.rsi_period}) {extreme:.0f} y precio "
            f"{'sobre' if long else 'bajo'} la media de {self.trend_window}",
            suggested_stop=stop if stop > 0 else None,
        )
