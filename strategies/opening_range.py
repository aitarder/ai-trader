"""Ruptura del rango de apertura (velas intradía de 15 min, 30 min o 1 h), horizonte SHORT.

Idea: el primer tramo de la sesión marca un rango; cuando el precio lo rompe con volumen, ese movimiento suele
seguir durante el día. No depende de la tendencia de días ni de la reversión, así que vota distinto a las demás.

- Solo acciones y ETF de EE. UU. con velas intradía (con velas diarias vota FLAT: no hay rango de apertura).
- Rango de apertura = máximo y mínimo de las velas de la sesión que cierran en los primeros ``range_minutes``
  (al menos la primera vela de la sesión). Hasta que el rango está completo, FLAT.
- Filtros: ancho del rango entre ``min_range_pct`` y ``max_range_pct`` del precio (muy estrecho = ruido; muy ancho =
  stop demasiado lejos); volumen del rango >= ``min_rel_volume`` x el de los rangos de las ``volume_days``
  sesiones anteriores (si hay tantas; si no, no se exige).
- Disparo: cierre por encima del máximo del rango → LONG; por debajo del mínimo → SHORT. Se mantiene mientras el
  cierre siga más allá de la mitad del rango; si vuelve a cruzarla, FLAT (ruptura fallida).
- Pasados ``flat_after_minutes`` desde la apertura, FLAT: es una operación del día (el director puede cerrarla). Los
  días que la bolsa cierra a las 13:00, tres horas antes: si no, la operación se quedaba abierta hasta otra sesión.
- ``strength`` = 0,5 + 0,5 x clip(distancia al nivel roto / ancho del rango, 0, 1). ``confidence`` = 0,5.
- ``suggested_stop`` = mitad del rango (el stop habitual de esta operación).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from statistics import fmean

from core.contracts import Bar, Direction, Horizon, Instrument, Signal
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01
from strategies.params import require_positive, require_window, resolve_params
from strategies.us_sessions import is_intraday, is_us_equity, minutes_cut, minutes_since_open, sessions

STRATEGY_ID = "opening_range_v1"


def _opening_range(day_bars: Sequence[Bar], range_minutes: float) -> tuple[list[Bar], bool]:
    """Velas del rango de apertura y si el rango ya está completo (hay alguna vela posterior)."""
    first = [b for b in day_bars if minutes_since_open(b.timestamp) <= range_minutes] or list(day_bars[:1])
    return first, len(day_bars) > len(first)


class OpeningRangeStrategy(BaseStrategy):
    """Ruptura del rango de los primeros minutos de la sesión de EE. UU."""

    def __init__(self, params: Mapping[str, float] | None = None) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "range_minutes", "flat_after_minutes", "volume_days")
        require_positive(p, "min_range_pct", "max_range_pct", "min_rel_volume")
        if p["max_range_pct"] <= p["min_range_pct"]:
            raise ValueError("max_range_pct debe ser mayor que min_range_pct")
        if p["flat_after_minutes"] <= p["range_minutes"]:
            raise ValueError("flat_after_minutes debe ser mayor que range_minutes")
        self.range_minutes = p["range_minutes"]
        self.flat_after_minutes = p["flat_after_minutes"]
        self.volume_days = int(p["volume_days"])
        self.min_range_pct = p["min_range_pct"]
        self.max_range_pct = p["max_range_pct"]
        self.min_rel_volume = p["min_rel_volume"]
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="ruptura",
                horizon=Horizon.SHORT,
                description="Ruptura del rango de apertura de la sesión con volumen (velas intradía)",
                params=p,
                min_history=2,
            )
        )

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        if not is_us_equity(instrument):
            return self._flat(instrument, now, "abstención: solo acciones y ETF de EE. UU.")
        if not is_intraday(bars):
            return self._flat(instrument, now, "abstención: necesita velas intradía (15 min, 30 min o 1 h)")
        days = sessions(bars)
        if not days:
            return self._flat(instrument, now, "sin velas de la sesión regular")
        day, today = days[-1]
        last = bars[-1]
        if today[-1] is not last:
            return self._flat(instrument, now, "la última vela no es de la sesión regular")
        elapsed = minutes_since_open(last.timestamp)
        if elapsed > self.flat_after_minutes - minutes_cut(day):
            return self._flat(instrument, now, "final de la sesión: la ruptura de apertura ya no vale")
        rng, complete = _opening_range(today, self.range_minutes)
        if not complete:
            return self._flat(instrument, now, "rango de apertura aún sin completar")
        high, low = max(b.high for b in rng), min(b.low for b in rng)
        width = high - low
        mid = (high + low) / 2
        width_pct = width / mid
        if not (self.min_range_pct <= width_pct <= self.max_range_pct):
            return self._flat(
                instrument,
                now,
                f"rango de apertura del {width_pct:.2%} fuera de [{self.min_range_pct:.2%}, {self.max_range_pct:.2%}]",
            )
        previous = [_opening_range(d, self.range_minutes)[0] for _, d in days[-1 - self.volume_days : -1]]
        rel_volume: float | None = None
        if len(previous) == self.volume_days:
            base = fmean(sum(b.volume for b in r) for r in previous)
            if base > 0:
                rel_volume = sum(b.volume for b in rng) / base
                if rel_volume < self.min_rel_volume:
                    return self._flat(instrument, now, f"rango de apertura con poco volumen (x{rel_volume:.1f})")
        broke_up = any(b.close > high for b in today[len(rng) :])
        broke_down = any(b.close < low for b in today[len(rng) :])
        close = last.close
        if close > mid and broke_up:
            direction, distance = Direction.LONG, max(close - high, 0.0)
        elif close < mid and broke_down:
            direction, distance = Direction.SHORT, max(low - close, 0.0)
        elif broke_up or broke_down:
            return self._flat(instrument, now, "ruptura fallida: el precio volvió más allá de la mitad del rango")
        else:
            return self._flat(instrument, now, "precio dentro del rango de apertura")
        strength = 0.5 + 0.5 * clip01(distance / width) if width > 0 else 0.5
        volume_note = f", volumen x{rel_volume:.1f}" if rel_volume is not None else ""
        side = "máximo" if direction is Direction.LONG else "mínimo"
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=direction,
            strength=strength,
            confidence=0.5,
            horizon=self.metadata.horizon,
            reason=f"ruptura del {side} del rango de apertura ({day.isoformat()}, ancho {width_pct:.2%}{volume_note})",
            suggested_stop=mid,
        )
