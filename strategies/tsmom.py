"""Estrategia ★7 — momentum de series temporales (horizonte LONG).

Mira solo el propio activo (no lo compara con otros, a diferencia de ``momentum_v1``):
- Se toma el último cierre de mes ya cerrado (la última vela de un mes que tiene detrás una vela de un mes
  posterior). Así la señal cambia como mucho una vez al mes y no guarda estado entre llamadas.
- Se miran los signos de las rentabilidades a 21, 63 y 252 velas calculadas hasta ese cierre.
- Puntuación = media de los tres signos (−1..+1): > 0 → LONG, < 0 → SHORT, 0 → FLAT.
- ``strength`` = |puntuación|. ``confidence`` = 0,5; baja a 0,25 si la volatilidad de las últimas 20 velas supera
  ``vol_ratio`` veces la de 252 (los giros bruscos tras un pánico son donde el momentum se estrella).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime

from core.contracts import Bar, Direction, Horizon, Instrument, Signal
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import stdev
from strategies.params import require_positive, require_window, resolve_params

STRATEGY_ID = "tsmom_v1"


def _sign(value: float) -> int:
    return (value > 0) - (value < 0)


class TimeSeriesMomentumStrategy(BaseStrategy):
    """Signo de las rentabilidades a 1, 3 y 12 meses medidas en el último cierre de mes."""

    def __init__(self, params: Mapping[str, float] | None = None) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "lookback_short", "lookback_mid", "lookback_long", "vol_short", "vol_long")
        require_positive(p, "vol_ratio")
        if not p["lookback_short"] < p["lookback_mid"] < p["lookback_long"]:
            raise ValueError("lookback_short < lookback_mid < lookback_long")
        if p["vol_short"] >= p["vol_long"]:
            raise ValueError("vol_short debe ser menor que vol_long")
        self.lookbacks = (int(p["lookback_short"]), int(p["lookback_mid"]), int(p["lookback_long"]))
        self.vol_short = int(p["vol_short"])
        self.vol_long = int(p["vol_long"])
        self.vol_ratio = p["vol_ratio"]
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="momentum",
                horizon=Horizon.LONG,
                description="Momentum de series temporales: signos de rentabilidad a 1, 3 y 12 meses",
                params=p,
                min_history=max(self.lookbacks[-1], self.vol_long) + 1,
            )
        )

    @staticmethod
    def _last_month_end(bars: Sequence[Bar]) -> int | None:
        """Índice de la última vela que cierra un mes (hay una vela posterior de otro mes), o None."""
        for i in range(len(bars) - 2, -1, -1):
            a, b = bars[i].timestamp, bars[i + 1].timestamp
            if (a.year, a.month) != (b.year, b.month):
                return i
        return None

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        idx = self._last_month_end(bars)
        if idx is None or idx < self.lookbacks[-1]:
            return self._flat(instrument, now, "aún no hay un cierre de mes con 12 meses de historia detrás")

        closes = [b.close for b in bars]
        returns = [closes[idx] / closes[idx - n] - 1 for n in self.lookbacks]
        score = sum(_sign(r) for r in returns) / len(returns)
        detail = "/".join(f"{r:+.1%}" for r in returns)
        month_end = bars[idx].timestamp.date().isoformat()
        if score == 0:
            return self._flat(instrument, now, f"signos contrarios (rent. {detail} al cierre de {month_end})")

        daily = [closes[i] / closes[i - 1] - 1 for i in range(1, len(closes))]
        vol_s, vol_l = stdev(daily, self.vol_short), stdev(daily, self.vol_long)
        shaky = vol_s > self.vol_ratio * vol_l
        confidence = 0.25 if shaky else 0.5
        word = "alcista" if score > 0 else "bajista"
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=Direction.LONG if score > 0 else Direction.SHORT,
            strength=abs(score),
            confidence=confidence,
            horizon=self.metadata.horizon,
            reason=(
                f"momentum {word}: puntuación {score:+.2f} (rent. {self.lookbacks[0]}/{self.lookbacks[1]}/"
                f"{self.lookbacks[2]} velas {detail} al cierre de {month_end})"
                + ("; volatilidad reciente muy alta, confianza baja" if shaky else "")
            ),
        )
