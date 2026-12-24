"""Estrategia ★3 — momentum relativo entre activos (horizonte MEDIUM).

Lógica:
- Rentabilidad de cada activo en ``lookback`` velas, saltándose las ``skip`` más recientes (momentum 12-1 clásico,
  aquí 6-1 por defecto).
- La del activo propio sale de ``bars``; la de los demás, del ``BarReader`` con ``as_of=now`` (point-in-time).
- Solo se compara con activos cuyas velas duran lo mismo: con marcos mezclados (#47), 126 velas son 5 días en 15 min y
  18 en 1 h, y tras una subida general los de 1 h salían siempre entre los mejores y los de 15 min entre los peores.
- Se ordena el universo: en el ``top_fraction`` mejor → LONG; en el ``bottom_fraction`` peor → SHORT; si no, FLAT.
- Si el activo no está en el universo, o hay menos de ``min_universe`` activos con datos suficientes → FLAT.
- ``strength`` = 0,5 en el borde del grupo y 1 en el extremo (el mejor o el peor del universo).
- ``confidence`` = 0,5 con ``full_universe`` activos o más, menos si se compara con pocos.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta

from core.bars import usual_spacing
from core.contracts import Bar, Direction, Horizon, Instrument, LookAheadError, Signal
from core.interfaces import BarReader
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01
from strategies.params import require_window, resolve_params

STRATEGY_ID = "momentum_v1"
SPACING_BARS = 40  # velas con las que se mide cuánto duran (varios días también con velas de 1 h)


class MomentumStrategy(BaseStrategy):
    """Compra los activos que más suben respecto al resto y vende los que menos."""

    def __init__(
        self, reader: BarReader, universe: Sequence[Instrument], params: Mapping[str, float] | None = None
    ) -> None:
        p = resolve_params(STRATEGY_ID, params)
        require_window(p, "lookback", "min_universe", "full_universe")
        if p["skip"] < 0 or p["skip"] != int(p["skip"]):
            raise ValueError("skip debe ser un entero >= 0")
        for name in ("top_fraction", "bottom_fraction"):
            if not 0 < p[name] < 1:
                raise ValueError(f"{name} debe estar entre 0 y 1")
        if p["top_fraction"] + p["bottom_fraction"] > 1:
            raise ValueError("top_fraction + bottom_fraction no puede pasar de 1")
        if p["min_universe"] < 2:
            raise ValueError("min_universe debe ser al menos 2 (hay que comparar con alguien)")
        self.reader = reader
        self.universe = tuple(dict.fromkeys(universe))  # sin duplicados, en orden
        self.lookback = int(p["lookback"])
        self.skip = int(p["skip"])
        self.top = p["top_fraction"]
        self.bottom = p["bottom_fraction"]
        self.min_universe = int(p["min_universe"])
        self.full_universe = int(p["full_universe"])
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="momentum",
                horizon=Horizon.MEDIUM,
                description="Momentum relativo: ranking de rentabilidades dentro del universo",
                params=p,
                min_history=self.lookback + self.skip + 1,
            )
        )

    def _momentum(self, bars: Sequence[Bar]) -> float | None:
        needed = self.lookback + self.skip + 1
        if len(bars) < needed:
            return None
        end = bars[-1 - self.skip].close
        start = bars[-1 - self.skip - self.lookback].close
        return end / start - 1

    def _peer_momentum(self, peer: Instrument, now: datetime, spacing: timedelta) -> float | None:
        """Rentabilidad de ``peer``, o ``None`` si no tiene historia o sus velas no duran ``spacing``."""
        bars = self.reader.latest(peer, as_of=now, count=self.lookback + self.skip + 1)
        if any(b.available_at > now for b in bars):
            raise LookAheadError(f"{self.strategy_id}: el lector devolvió velas futuras de {peer.symbol}")
        return self._momentum(bars) if usual_spacing(bars[-SPACING_BARS:]) == spacing else None

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        if instrument not in self.universe:
            return self._flat(instrument, now, f"{instrument.symbol} no está en el universo de momentum")
        own = self._momentum(bars)
        if own is None:  # pragma: no cover - lo impide min_history
            return self._flat(instrument, now, "historia insuficiente")

        spacing = usual_spacing(bars[-SPACING_BARS:])
        peers = [m for p in self.universe if p != instrument if (m := self._peer_momentum(p, now, spacing)) is not None]
        n = len(peers) + 1
        if n < self.min_universe:
            return self._flat(instrument, now, f"solo {n} activos con datos (mínimo {self.min_universe})")

        # Percentil del activo: 0 = el peor, 1 = el mejor (empates cuentan a medias).
        below = sum(1 for m in peers if m < own) + 0.5 * sum(1 for m in peers if m == own)
        pct = below / (n - 1)
        confidence = 0.5 * min(1.0, n / self.full_universe)
        rank_note = (
            f"retorno {own:+.1%} en {self.lookback} velas (sin las {self.skip} últimas), percentil {pct:.0%} de {n}"
        )

        if pct >= 1 - self.top:
            direction = Direction.LONG
            depth = (pct - (1 - self.top)) / self.top
            note = f"entre el {self.top:.0%} mejor del universo"
        elif pct <= self.bottom:
            direction = Direction.SHORT
            depth = (self.bottom - pct) / self.bottom
            note = f"entre el {self.bottom:.0%} peor del universo"
        else:
            return self._flat(instrument, now, f"en la zona media: {rank_note}")

        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=direction,
            strength=clip01(0.5 + 0.5 * depth),
            confidence=confidence,
            horizon=self.metadata.horizon,
            reason=f"momentum relativo {note}: {rank_note}",
        )
