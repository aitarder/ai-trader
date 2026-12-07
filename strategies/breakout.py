"""Estrategia ★4/5 — ruptura de rango con volumen (horizonte SHORT), con compresión de volatilidad opcional.

Modo base (``squeeze_mode`` = 0, ficha 4):
- Rango = máximo/mínimo de las ``range_window`` velas ANTERIORES a la vela evaluada (nunca incluye la propia).
- Consolidación: ancho del rango <= ``max_range_atr`` x ATR (ATR de las velas anteriores). Sin ella no hay señal.
- Ruptura: cierre fuera del rango con volumen relativo >= ``min_rel_volume`` (volumen / media de las anteriores).
- La estrategia busca la ruptura más reciente en las últimas ``hold_bars`` velas (sin estado: mismo ``now`` →
  mismo voto). Mantiene el voto mientras el cierre siga más allá del nivel roto; si vuelve más allá de la mitad del
  rango, ruptura fallida: voto contrario con ``strength`` 0,5 (sirve para cerrar); entre el nivel y la mitad, FLAT.
- ``strength`` = 0,5 + 0,5 x clip((vol. relativo - min) / (full - min), 0, 1); ``confidence`` = 0,5.

Modo compresión (``squeeze_mode`` = 1, ficha 5): añade un segundo disparador. Ancho de Bollinger = 4σ/media a
``bb_window``; hay compresión si está en el ``squeeze_pct`` % más bajo de las ``squeeze_lookback`` velas previas
(solo pasado). Si en las ``arm_bars`` velas siguientes el cierre sale de la banda de 2σ, ruptura en esa dirección;
se mantiene mientras el cierre siga a ese lado de la media y hasta ``hold_bars``; al otro lado → FLAT.
``strength`` = clip(ancho actual / ancho en la compresión - 1, 0, 1). Es una variante: cuéntala en ``trial_registry``.

Forex no tiene volumen fiable → FLAT. Frecuencia baja (3-8 señales/activo/año): los costes pesan (ver ficha 4).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from core.contracts import AssetClass, Bar, Direction, Horizon, Instrument, Signal
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01, stdev
from strategies.params import require_positive, require_window, resolve_params

STRATEGY_ID = "breakout_v1"
ATR_EXTRA = 15  # velas extra para poder calcular el ATR (ficha 4: range_window + 15)


@dataclass(frozen=True, slots=True)
class _Event:
    """Una ruptura detectada en una vela concreta."""

    direction: Direction  # LONG o SHORT
    hold_level: float  # mientras el cierre siga más allá de este nivel, se mantiene
    mid_level: float | None  # mitad del rango (ruptura fallida si el cierre la cruza); None en compresión
    strength: float
    note: str


def _atr(bars: Sequence[Bar], period: int) -> float:
    """ATR simple: media de los rangos verdaderos de las últimas ``period`` velas."""
    trs = [
        max(cur.high - cur.low, abs(cur.high - prev.close), abs(cur.low - prev.close))
        for prev, cur in zip(bars[-period - 1 : -1], bars[-period:], strict=True)
    ]
    return sum(trs) / period


class BreakoutStrategy(BaseStrategy):
    """Ruptura de rango confirmada por volumen; compresión de volatilidad como disparador opcional."""

    def __init__(self, params: Mapping[str, float] | None = None) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "range_window", "atr_period", "hold_bars", "bb_window", "squeeze_lookback", "arm_bars")
        require_positive(p, "max_range_atr", "min_rel_volume", "squeeze_pct")
        if p["full_rel_volume"] <= p["min_rel_volume"]:
            raise ValueError("full_rel_volume debe ser mayor que min_rel_volume")
        if p["squeeze_mode"] not in (0.0, 1.0):
            raise ValueError("squeeze_mode debe ser 0 o 1")
        if p["squeeze_pct"] >= 100:
            raise ValueError("squeeze_pct debe estar entre 0 y 100")
        self.range_window = int(p["range_window"])
        self.atr_period = int(p["atr_period"])
        self.hold_bars = int(p["hold_bars"])
        self.max_range_atr = p["max_range_atr"]
        self.min_rel_volume = p["min_rel_volume"]
        self.full_rel_volume = p["full_rel_volume"]
        self.squeeze_mode = p["squeeze_mode"] == 1.0
        self.squeeze_pct = p["squeeze_pct"]
        self.squeeze_lookback = int(p["squeeze_lookback"])
        self.bb_window = int(p["bb_window"])
        self.arm_bars = int(p["arm_bars"])
        min_history = self.range_window + ATR_EXTRA
        if self.squeeze_mode:
            min_history = max(min_history, self.squeeze_lookback + self.bb_window)
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="ruptura",
                horizon=Horizon.SHORT,
                description="Ruptura de rango con consolidación y volumen (compresión de volatilidad opcional)",
                params=p,
                min_history=min_history,
            )
        )

    # --- detección de rupturas en una vela k (solo usa bars[: k + 1]) -------------------------------------------

    def _range_event(self, bars: Sequence[Bar], k: int) -> _Event | None:
        if k < max(self.range_window, self.atr_period + 1):
            return None
        prior = bars[:k]
        window = prior[-self.range_window :]
        high, low = max(b.high for b in window), min(b.low for b in window)
        atr = _atr(prior, self.atr_period)
        if atr <= 0 or (high - low) > self.max_range_atr * atr:
            return None  # sin consolidación
        mean_volume = sum(b.volume for b in window) / len(window)
        if mean_volume <= 0:
            return None
        rel_volume = bars[k].volume / mean_volume
        if rel_volume < self.min_rel_volume:
            return None
        close = bars[k].close
        if close > high:
            direction, level = Direction.LONG, high
        elif close < low:
            direction, level = Direction.SHORT, low
        else:
            return None
        span = clip01((rel_volume - self.min_rel_volume) / (self.full_rel_volume - self.min_rel_volume))
        return _Event(
            direction, level, (high + low) / 2, 0.5 + 0.5 * span, f"ruptura de rango con volumen x{rel_volume:.1f}"
        )

    def _width(self, closes: Sequence[float], j: int) -> float | None:
        """Ancho de Bollinger en la vela j (4σ / media de ``bb_window`` cierres)."""
        if j < self.bb_window - 1:
            return None
        tail = closes[j - self.bb_window + 1 : j + 1]
        mean = sum(tail) / self.bb_window
        return 4 * stdev(tail, self.bb_window) / mean if mean else None

    def _squeeze_event(self, bars: Sequence[Bar], k: int) -> _Event | None:
        closes = [b.close for b in bars[: k + 1]]
        mean_k = sum(closes[-self.bb_window :]) / self.bb_window if k >= self.bb_window - 1 else None
        if mean_k is None:
            return None
        sigma = stdev(closes, self.bb_window)
        width_now = self._width(closes, k)
        if width_now is None:
            return None
        close = closes[-1]
        if close > mean_k + 2 * sigma:
            direction = Direction.LONG
        elif close < mean_k - 2 * sigma:
            direction = Direction.SHORT
        else:
            return None
        for j in range(k - 1, max(k - 1 - self.arm_bars, -1), -1):  # compresión en las arm_bars velas previas
            start = j - self.squeeze_lookback + 1
            width_j = self._width(closes, j)
            if width_j is None or start < self.bb_window - 1:
                continue
            history = [w for i in range(start, j + 1) if (w := self._width(closes, i)) is not None]
            if sum(w <= width_j for w in history) / len(history) <= self.squeeze_pct / 100 and width_j > 0:
                strength = clip01(width_now / width_j - 1)
                return _Event(direction, mean_k, None, strength, "ruptura de compresión de volatilidad")
        return None

    def _event(self, bars: Sequence[Bar], k: int) -> _Event | None:
        event = self._range_event(bars, k)
        if event is None and self.squeeze_mode:
            event = self._squeeze_event(bars, k)
        return event

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        if instrument.asset_class is AssetClass.FOREX:
            return self._flat(instrument, now, "abstención: forex sin volumen fiable")
        n = len(bars)
        found: tuple[int, _Event] | None = None
        for k in range(n - 1, max(n - 2 - self.hold_bars, -1), -1):  # ruptura más reciente, hasta hold_bars atrás
            event = self._event(bars, k)
            if event is not None:
                found = (k, event)
                break
        if found is None:
            return self._flat(instrument, now, "sin ruptura reciente (rango, consolidación o volumen no cumplen)")

        k, event = found
        close = bars[-1].close
        long = event.direction is Direction.LONG
        held = close > event.hold_level if long else close < event.hold_level
        ago = n - 1 - k
        if held:
            return self._signal(
                instrument, now, event.direction, event.strength, f"{event.note} hace {ago} velas; se mantiene"
            )
        failed = event.mid_level is not None and (close < event.mid_level if long else close > event.mid_level)
        if failed:
            opposite = Direction.SHORT if long else Direction.LONG
            return self._signal(
                instrument,
                now,
                opposite,
                0.5,
                f"ruptura fallida: el cierre volvió más allá de la mitad del rango ({event.note})",
            )
        return self._flat(instrument, now, f"el cierre volvió al nivel roto ({event.note}): sin voto")

    def _signal(
        self, instrument: Instrument, now: datetime, direction: Direction, strength: float, reason: str
    ) -> Signal:
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=direction,
            strength=strength,
            confidence=0.5,
            horizon=self.metadata.horizon,
            reason=reason,
        )
