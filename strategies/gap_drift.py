"""Deriva tras un salto de apertura con volumen (resultados, noticias), horizonte SHORT.

Idea: cuando una acción abre con un salto grande y mucho volumen (casi siempre por resultados o una noticia), el
precio tiende a seguir en la dirección del salto durante días si el hueco no se cierra. Es la versión solo con
precios de ``earnings_v1``: no necesita el calendario de resultados, así que funciona con cualquier acción y se puede
validar con el histórico de velas.

- Sesiones de Nueva York a partir de las velas (diarias o intradía, ``strategies/us_sessions.py``).
- Salto: apertura de la sesión frente al último cierre de la anterior >= ``min_gap`` (en valor absoluto).
- Volumen: volumen de la PRIMERA vela de la sesión del salto >= ``min_rel_volume`` x la media de las primeras velas
  de las ``volume_days`` sesiones anteriores (con velas diarias, la primera vela es el día entero).
- Se busca el salto más reciente en las últimas ``hold_days`` sesiones (incluida la de hoy; sin estado).
- Se mantiene mientras el hueco siga abierto: cierre actual por encima del cierre previo al salto (largos) o por
  debajo (cortos); si se cierra, FLAT. Saltos a la baja solo votan SHORT si ``allow_short`` = 1.
- ``strength`` = 0,5 + 0,5 x clip((|salto| - min_gap) / ``gap_span``, 0, 1). ``confidence`` = 0,5.
- ``suggested_stop`` = cierre previo al salto (si se cierra el hueco, la idea deja de valer).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from statistics import fmean

from core.contracts import AssetClass, Bar, Direction, Horizon, Instrument, Signal
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01
from strategies.params import require_positive, require_window, resolve_params
from strategies.us_sessions import sessions

STRATEGY_ID = "gap_drift_v1"


class GapDriftStrategy(BaseStrategy):
    """Sigue los saltos de apertura con volumen mientras el hueco no se cierre."""

    def __init__(self, params: Mapping[str, float] | None = None) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "volume_days", "hold_days")
        require_positive(p, "min_gap", "gap_span", "min_rel_volume")
        if p["allow_short"] not in (0.0, 1.0):
            raise ValueError("allow_short debe ser 0 o 1")
        self.volume_days = int(p["volume_days"])
        self.hold_days = int(p["hold_days"])
        self.min_gap = p["min_gap"]
        self.gap_span = p["gap_span"]
        self.min_rel_volume = p["min_rel_volume"]
        self.allow_short = p["allow_short"] == 1.0
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="eventos",
                horizon=Horizon.SHORT,
                description="Deriva tras un salto de apertura con volumen mientras el hueco siga abierto",
                params=p,
                min_history=self.volume_days + 2,
            )
        )

    def _gap_at(self, days: Sequence[tuple[date, list[Bar]]], k: int) -> tuple[float, float, float] | None:
        """``(salto, cierre previo, volumen relativo)`` de la sesión k si cumple; si no, ``None``."""
        if k < self.volume_days:
            return None
        prev_close = days[k - 1][1][-1].close
        first = days[k][1][0]
        gap = first.open / prev_close - 1
        if abs(gap) < self.min_gap:
            return None
        base = fmean(d[1][0].volume for d in days[k - self.volume_days : k])
        if base <= 0:
            return None
        rel_volume = first.volume / base
        if rel_volume < self.min_rel_volume:
            return None
        return gap, prev_close, rel_volume

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        if instrument.asset_class not in (AssetClass.STOCK, AssetClass.ETF):
            return self._flat(instrument, now, "abstención: solo acciones y ETF")
        days = sessions(bars)
        if len(days) < self.volume_days + 1:
            return self._flat(instrument, now, f"historia insuficiente ({len(days)} sesiones)")
        close = bars[-1].close
        n = len(days)
        for k in range(n - 1, max(n - 1 - self.hold_days, -1), -1):
            found = self._gap_at(days, k)
            if found is None:
                continue
            gap, prev_close, rel_volume = found
            up = gap > 0
            ago = n - 1 - k
            if up and close <= prev_close or not up and close >= prev_close:
                return self._flat(instrument, now, f"el hueco del salto del {gap:+.1%} (hace {ago} sesiones) se cerró")
            if not up and not self.allow_short:
                return self._flat(instrument, now, f"salto a la baja del {gap:.1%}: cortos desactivados")
            strength = 0.5 + 0.5 * clip01((abs(gap) - self.min_gap) / self.gap_span)
            return Signal(
                strategy_id=self.strategy_id,
                instrument=instrument,
                generated_at=now,
                direction=Direction.LONG if up else Direction.SHORT,
                strength=strength,
                confidence=0.5,
                horizon=self.metadata.horizon,
                reason=f"salto de apertura del {gap:+.1%} con volumen x{rel_volume:.1f} hace {ago} sesiones "
                "(resultados o noticia); el hueco sigue abierto",
                suggested_stop=prev_close,
            )
        return self._flat(instrument, now, f"sin salto de apertura con volumen en {self.hold_days} sesiones")
