"""Estrategia ★9 — pánico y rebote con el VIX (horizonte SHORT). Ficha 9 de ``docs/investigacion/I4``.

Idea: cuando el miedo es extremo (VIX muy alto y subiendo rápido) la bolsa suele haber caído de más y rebota en los
días siguientes. Se compra el índice unos días. Solo vota LONG o FLAT (nunca SHORT).

Lógica (parámetros PROVISIONALES en ``config/strategies.example.yaml``):

- Solo vota en los índices del ``universe``; en cualquier otro instrumento → FLAT.
- El VIX (``^VIX``, el mismo ``Instrument`` que usa ``events/fear.py``) se lee con el ``BarReader`` y ``as_of=now``:
  point-in-time, sin tocar las velas del índice. Si el lector devuelve velas futuras → ``LookAheadError``.
- **Percentil** del VIX en un día = fracción de los últimos ``rank_window`` cierres (incluido ese) que son menores o
  iguales que el de ese día (1,0 = el VIX más alto de la ventana).
- **Entrada:** percentil >= ``enter_pct`` y VIX >= ``spike_ratio`` × la media de las ``spike_window`` velas anteriores
  (subida rápida, como ``urgency`` en ``events/fear.py``).
- **Mantener:** sin guardar estado (misma entrada → mismo voto): se recorren hacia atrás las últimas ``hold_bars``
  velas del VIX; hay posición si en alguna hubo entrada y desde entonces el percentil no ha bajado de ``exit_pct``.
  Una entrada nueva renueva el plazo. Pasadas ``hold_bars`` velas desde la última entrada → FLAT (salida por tiempo).
- ``strength`` = 0,5 + 0,5 × clip((percentil de hoy − ``enter_pct``) / (``full_pct`` − ``enter_pct``), 0..1).
- ``confidence`` = 0,5; baja a 0,25 si el índice lleva más de ``bear_bars`` velas seguidas por debajo de su media de
  ``trend_ma`` (mercado bajista prolongado: "comprar el pánico" sale peor). Si el índice no tiene historia para
  medirlo se queda en 0,5.
- Abstención (FLAT) si el VIX tiene menos de ``rank_window`` velas o su última vela tiene más de
  ``max_staleness_days`` días.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from statistics import fmean

from core.contracts import Bar, Direction, Horizon, Instrument, LookAheadError, Signal
from core.interfaces import BarReader
from events.fear import VIX
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01, sma
from strategies.params import require_positive, require_window, resolve_params

STRATEGY_ID = "panic_rebound_v1"


class PanicReboundStrategy(BaseStrategy):
    """Compra el índice tras un pico de miedo (VIX en percentil alto y subiendo rápido) durante unos días."""

    def __init__(
        self,
        reader: BarReader,
        universe: Sequence[Instrument],
        vix: Instrument = VIX,
        params: Mapping[str, float] | None = None,
    ) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "rank_window", "spike_window", "hold_bars", "trend_ma", "bear_bars")
        require_positive(p, "spike_ratio", "max_staleness_days")
        if not 0 < p["exit_pct"] <= p["enter_pct"] < p["full_pct"] <= 1:
            raise ValueError("hace falta 0 < exit_pct <= enter_pct < full_pct <= 1")
        if p["rank_window"] <= p["spike_window"]:
            raise ValueError("rank_window debe ser mayor que spike_window")
        self.reader = reader
        self.universe = tuple(dict.fromkeys(universe))
        self.vix = vix
        self.rank_window = int(p["rank_window"])
        self.spike_window = int(p["spike_window"])
        self.hold_bars = int(p["hold_bars"])
        self.trend_ma = int(p["trend_ma"])
        self.bear_bars = int(p["bear_bars"])
        self.enter_pct = p["enter_pct"]
        self.exit_pct = p["exit_pct"]
        self.full_pct = p["full_pct"]
        self.spike_ratio = p["spike_ratio"]
        self.max_staleness = timedelta(days=p["max_staleness_days"])
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="eventos",
                horizon=Horizon.SHORT,
                description="Pánico y rebote: LONG en el índice tras un pico de miedo del VIX",
                params=p,
                min_history=1,  # las velas del índice no importan para entrar; el VIX se comprueba aparte
            )
        )

    # --- VIX -------------------------------------------------------------------------------------------------

    def _percentile(self, closes: Sequence[float], j: int) -> float:
        window = closes[j - self.rank_window + 1 : j + 1]
        return sum(1 for c in window if c <= closes[j]) / self.rank_window

    def _spike(self, closes: Sequence[float], j: int) -> float:
        """VIX del día j dividido por la media de las ``spike_window`` velas anteriores."""
        return closes[j] / fmean(closes[j - self.spike_window : j])

    def _find_entry(self, closes: Sequence[float]) -> int | None:
        """Antigüedad (en velas) de la entrada que sigue vigente hoy, o ``None`` si no hay posición."""
        last = len(closes) - 1
        for age in range(self.hold_bars):
            j = last - age
            if j < self.rank_window - 1:
                return None
            if self._percentile(closes, j) < self.exit_pct:
                return None  # el miedo se apagó: una entrada anterior ya no vale
            if self._percentile(closes, j) >= self.enter_pct and self._spike(closes, j) >= self.spike_ratio:
                return age
        return None

    # --- índice ----------------------------------------------------------------------------------------------

    def _in_prolonged_bear(self, closes: Sequence[float]) -> bool:
        """El índice cierra bajo su media de ``trend_ma`` velas en las últimas ``bear_bars`` + 1 velas seguidas."""
        if len(closes) < self.trend_ma + self.bear_bars:
            return False  # sin historia para medirlo: no se rebaja la confianza
        return all(
            closes[len(closes) - 1 - i] < sma(closes[: len(closes) - i], self.trend_ma)
            for i in range(self.bear_bars + 1)
        )

    # --- voto ------------------------------------------------------------------------------------------------

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        if instrument not in self.universe:
            return self._flat(instrument, now, f"{instrument.symbol} no está en el universo de pánico y rebote")

        count = self.rank_window + self.hold_bars - 1  # permite reconstruir el percentil de las últimas hold_bars velas
        vbars = self.reader.latest(self.vix, as_of=now, count=count)
        if any(b.available_at > now for b in vbars):
            raise LookAheadError(f"{self.strategy_id}: el lector devolvió velas futuras de {self.vix.symbol}")
        if len(vbars) < self.rank_window:
            return self._flat(instrument, now, f"VIX con pocas velas ({len(vbars)}/{self.rank_window}): abstención")
        if now - vbars[-1].timestamp > self.max_staleness:
            return self._flat(
                instrument, now, f"último cierre del VIX demasiado antiguo ({vbars[-1].timestamp:%Y-%m-%d})"
            )

        closes = [b.close for b in vbars]
        age = self._find_entry(closes)
        pct = self._percentile(closes, len(closes) - 1)
        vix_note = f"VIX {closes[-1]:.1f}, percentil {pct:.0%} de {self.rank_window} velas"
        if age is None:
            return self._flat(instrument, now, f"sin pánico vigente: {vix_note}")

        bear = self._in_prolonged_bear([b.close for b in bars])
        confidence = 0.25 if bear else 0.5
        strength = 0.5 + 0.5 * clip01((pct - self.enter_pct) / (self.full_pct - self.enter_pct))
        regime = (
            f"índice bajo su MA{self.trend_ma} más de {self.bear_bars} velas: confianza baja"
            if bear
            else "régimen normal"
        )
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=Direction.LONG,
            strength=strength,
            confidence=confidence,
            horizon=self.metadata.horizon,
            reason=f"rebote tras pánico: {vix_note}; entrada hace {age} velas (máx. {self.hold_bars}); {regime}",
        )
