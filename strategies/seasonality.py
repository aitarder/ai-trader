"""Estrategia ★11 — estacionalidad: efecto "cambio de mes" (horizonte SHORT).

Solo el cambio de mes (McConnell y Xu): vota LONG desde el cierre del penúltimo día hábil del mes hasta el cierre
del tercer día hábil del mes siguiente (la orden se ejecuta en la apertura siguiente). Fuera de esa ventana,
abstención (FLAT), que hace de salida por tiempo. No se implementa "Sell in May".

- Solo ETF e índices de bolsa; cualquier otro tipo de activo → FLAT (sin evidencia fuera de bolsa).
- Días hábiles = lunes a viernes (aproximación: ``data/sessions.py`` aún no tiene festivos; error pequeño en meses
  con festivo al final o al principio). El calendario se conoce de antemano, así que no mira al futuro.
- La fecha es la de la última vela recibida. ``strength`` = 1, ``confidence`` = 0,5.
- COSTES: unas 12 operaciones al año por ETF (≈ 2,6 % al año sin comisión según la ficha) frente a una ganancia
  bruta histórica de ≈ 7 % al año: los costes deciden si hay ventaja.
"""

from __future__ import annotations

import calendar
from collections.abc import Mapping, Sequence
from datetime import date, datetime

from core.contracts import AssetClass, Bar, Direction, Horizon, Instrument, Signal
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.params import require_window, resolve_params

STRATEGY_ID = "seasonality_v1"
ELIGIBLE = frozenset({AssetClass.ETF, AssetClass.INDEX})


def _is_weekday(d: date) -> bool:
    return d.weekday() < 5


def business_day_position(d: date) -> tuple[int, int]:
    """(nº de día hábil desde el inicio del mes, días hábiles que quedan tras ``d`` en el mes). ``d`` es hábil."""
    last = calendar.monthrange(d.year, d.month)[1]
    before = sum(_is_weekday(date(d.year, d.month, x)) for x in range(1, d.day + 1))
    after = sum(_is_weekday(date(d.year, d.month, x)) for x in range(d.day + 1, last + 1))
    return before, after


class SeasonalityStrategy(BaseStrategy):
    """LONG en la ventana de cambio de mes; FLAT el resto del tiempo."""

    def __init__(self, params: Mapping[str, float] | None = None) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "days_before", "days_after")
        self.days_before = int(p["days_before"])  # días hábiles del final del mes con voto LONG (incluye el último)
        self.days_after = int(p["days_after"])  # días hábiles del mes siguiente con voto LONG
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="estacionalidad",
                horizon=Horizon.SHORT,
                description="Cambio de mes: LONG del penúltimo día hábil al tercero del mes siguiente",
                params=p,
                min_history=1,
            )
        )

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        if instrument.asset_class not in ELIGIBLE:
            return self._flat(
                instrument, now, f"abstención: {instrument.asset_class.value} sin evidencia de calendario"
            )
        day = bars[-1].timestamp.date()
        if not _is_weekday(day):
            return self._flat(instrument, now, f"{day.isoformat()} no es día hábil")
        since_start, left = business_day_position(day)
        if left < self.days_before:
            where = f"día hábil {left + 1} desde el final del mes (contando el último como 1)"
        elif since_start <= self.days_after:
            where = f"día hábil {since_start} del mes"
        else:
            return self._flat(instrument, now, f"fuera de la ventana de cambio de mes ({day.isoformat()})")
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=Direction.LONG,
            strength=1.0,
            confidence=0.5,
            horizon=self.metadata.horizon,
            reason=f"cambio de mes: {where}",
        )
