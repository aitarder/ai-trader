"""Estrategia ★1 v2 — tendencia con la separación de medias normalizada por la volatilidad (horizonte MEDIUM).

Igual que ``trend_v1`` salvo que la separación entre medias no se mide como fracción fija del precio, sino en
"volatilidades": ``z = (MA rápida − MA lenta) / MA lenta / σ``, con σ = desviación típica de los retornos por vela de
las últimas ``vol_window`` velas. Así el mismo cruce pesa igual en un activo tranquilo que en uno nervioso (con el
``full_gap`` fijo de la v1, un cripto casi siempre saturaba ``strength`` y un ETF casi nunca llegaba).
- |z| < ``min_z`` → FLAT; ``strength`` = |z| / ``full_z`` (0..1). El canal Donchian fija la confianza igual que en v1.
- Los parámetros pueden cambiar por clase de activo con ``by_asset_class`` (ver ``config/strategies.example.yaml``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from core.contracts import AssetClass, Bar, Direction, Horizon, Instrument, Signal
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01, donchian, sma, stdev
from strategies.params import Params, require_positive, require_window, resolve_params_by_class

STRATEGY_ID = "trend_v2"


@dataclass(frozen=True, slots=True)
class _Cfg:
    fast: int
    slow: int
    channel: int
    vol_window: int
    min_z: float
    full_z: float

    @property
    def min_history(self) -> int:
        return max(self.slow, self.channel + 1, self.vol_window + 1)


def _build(p: Params) -> _Cfg:
    require_window(p, "fast_ma", "slow_ma", "donchian_window", "vol_window")
    require_positive(p, "full_z")
    if p["fast_ma"] >= p["slow_ma"]:
        raise ValueError("fast_ma debe ser menor que slow_ma")
    if not 0 <= p["min_z"] < p["full_z"]:
        raise ValueError("min_z debe estar entre 0 y full_z")
    return _Cfg(
        int(p["fast_ma"]), int(p["slow_ma"]), int(p["donchian_window"]), int(p["vol_window"]), p["min_z"], p["full_z"]
    )


class TrendV2Strategy(BaseStrategy):
    """Cruce de medias con separación normalizada por volatilidad y confirmación Donchian."""

    def __init__(
        self,
        params: Mapping[str, float] | None = None,
        by_asset_class: Mapping[str, Mapping[str, float]] | None = None,
    ) -> None:
        default, per_class = resolve_params_by_class(STRATEGY_ID, params, by_asset_class)
        self._default = _build(default)
        self._by_class: dict[AssetClass, _Cfg] = {c: _build(p) for c, p in per_class.items()}
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="tendencia",
                horizon=Horizon.MEDIUM,
                description="Cruce de medias normalizado por volatilidad, confirmado por canal Donchian",
                params=default,
                min_history=min(c.min_history for c in (self._default, *self._by_class.values())),
            )
        )

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        cfg = self._by_class.get(instrument.asset_class, self._default)
        if len(bars) < cfg.min_history:
            return self._flat(instrument, now, f"historia insuficiente ({len(bars)}/{cfg.min_history})")
        closes = [b.close for b in bars]
        gap = (sma(closes, cfg.fast) - sma(closes, cfg.slow)) / sma(closes, cfg.slow)
        returns = [b / a - 1 for a, b in zip(closes[-cfg.vol_window - 1 : -1], closes[-cfg.vol_window :], strict=True)]
        vol = stdev(returns, cfg.vol_window)
        z = 0.0 if gap == 0 else (math.inf if vol == 0 else abs(gap) / vol)
        if z < cfg.min_z or gap == 0:
            return self._flat(instrument, now, f"medias juntas ({gap:+.2%} = {z:.2f}σ): sin tendencia clara")

        direction = Direction.LONG if gap > 0 else Direction.SHORT
        prior = bars[:-1]
        high, low = donchian([b.high for b in prior], [b.low for b in prior], cfg.channel)
        close = closes[-1]
        position = 0.5 if high == low else clip01((close - low) / (high - low))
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
            strength=clip01(z / cfg.full_z),
            confidence=confidence,
            horizon=self.metadata.horizon,
            reason=(
                f"tendencia {word}: MA{cfg.fast} vs MA{cfg.slow} {gap:+.2%} ({z:.2f} volatilidades de {cfg.vol_window} "
                f"velas); Donchian{cfg.channel}: {channel_note}"
            ),
        )
