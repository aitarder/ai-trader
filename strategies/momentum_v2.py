"""Estrategia ★3 v2 — momentum relativo con histéresis y parámetros por clase de activo (horizonte MEDIUM).

Como ``momentum_v1`` (ranking de rentabilidad ``lookback`` velas saltando las ``skip`` últimas), con dos cambios:
- **Histéresis**: se ENTRA en LONG al llegar al ``top_fraction`` mejor (en SHORT, al ``bottom_fraction`` peor), pero
  una vez dentro se SIGUE votando hasta salir del ``hold_fraction`` (p. ej. 50 %). Evita entrar y salir del grupo por
  cruces mínimos en cada vela (coste de rotación; Novy-Marx y Velikov). ``hold_fraction`` = ``top_fraction`` equivale
  a la v1.
- **Sin estado guardado**: para saber si el activo "ya estaba dentro" se recalcula el percentil de las ``hold_memory``
  velas anteriores (con los datos que se conocían entonces: point-in-time) y se repite la regla entrar/mantener/salir
  desde la más antigua. Es reproducible: mismas velas → mismo voto. Con ``hold_memory`` = 1 es "mirar el percentil de
  la vela anterior".
- Solo se compara con activos de la **misma clase** (``Instrument.asset_class``): cripto contra cripto, acciones
  contra acciones (con ventanas por clase, mezclarlas no tiene sentido), y cuyas velas duren lo mismo (como la v1).
- ``strength``: 0,5 al borde del grupo de entrada, 1 en el extremo; en la zona de mantener baja de 0,5 hacia 0.
- Parámetros por clase con ``by_asset_class`` (ver ``config/strategies.example.yaml``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from core.bars import usual_spacing
from core.contracts import AssetClass, Bar, Direction, Horizon, Instrument, LookAheadError, Signal
from core.interfaces import BarReader
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.indicators import clip01
from strategies.momentum import SPACING_BARS
from strategies.params import Params, require_window, resolve_params_by_class

STRATEGY_ID = "momentum_v2"


@dataclass(frozen=True, slots=True)
class _Cfg:
    lookback: int
    skip: int
    top: float
    bottom: float
    hold: float
    memory: int
    min_universe: int
    full_universe: int

    @property
    def needed(self) -> int:
        return self.lookback + self.skip + 1


def _build(p: Params) -> _Cfg:
    require_window(p, "lookback", "min_universe", "full_universe")
    if p["skip"] < 0 or p["skip"] != int(p["skip"]):
        raise ValueError("skip debe ser un entero >= 0")
    if p["hold_memory"] < 0 or p["hold_memory"] != int(p["hold_memory"]):
        raise ValueError("hold_memory debe ser un entero >= 0")
    for name in ("top_fraction", "bottom_fraction"):
        if not 0 < p[name] <= 0.5:
            raise ValueError(f"{name} debe estar entre 0 (excluido) y 0,5")
    if not max(p["top_fraction"], p["bottom_fraction"]) <= p["hold_fraction"] <= 0.5:
        raise ValueError("hold_fraction debe estar entre max(top_fraction, bottom_fraction) y 0,5")
    if p["min_universe"] < 2:
        raise ValueError("min_universe debe ser al menos 2 (hay que comparar con alguien)")
    return _Cfg(
        int(p["lookback"]),
        int(p["skip"]),
        p["top_fraction"],
        p["bottom_fraction"],
        p["hold_fraction"],
        int(p["hold_memory"]),
        int(p["min_universe"]),
        int(p["full_universe"]),
    )


def _momentum(cfg: _Cfg, bars: Sequence[Bar]) -> float | None:
    if len(bars) < cfg.needed:
        return None
    return bars[-1 - cfg.skip].close / bars[-1 - cfg.skip - cfg.lookback].close - 1


class MomentumV2Strategy(BaseStrategy):
    """Momentum relativo con histéresis (entrar en el grupo cuesta más que seguir en él)."""

    def __init__(
        self,
        reader: BarReader,
        universe: Sequence[Instrument],
        params: Mapping[str, float] | None = None,
        by_asset_class: Mapping[str, Mapping[str, float]] | None = None,
    ) -> None:
        default, per_class = resolve_params_by_class(STRATEGY_ID, params, by_asset_class)
        self._default = _build(default)
        self._by_class: dict[AssetClass, _Cfg] = {c: _build(p) for c, p in per_class.items()}
        self.reader = reader
        self.universe = tuple(dict.fromkeys(universe))
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family="momentum",
                horizon=Horizon.MEDIUM,
                description="Momentum relativo con histéresis: entra en el grupo corto, sale del grupo amplio",
                params=default,
                min_history=min(c.needed for c in (self._default, *self._by_class.values())),
            )
        )

    def _percentile(
        self,
        cfg: _Cfg,
        instrument: Instrument,
        own_bars: Sequence[Bar],
        peer_bars: Mapping[Instrument, Sequence[Bar]],
        as_of: datetime,
    ) -> tuple[float, int] | None:
        """Percentil (0 = el peor, 1 = el mejor) y tamaño del universo con los datos conocidos en ``as_of``."""
        own = _momentum(cfg, own_bars)
        if own is None:
            return None
        peers = [
            m
            for bars in peer_bars.values()
            if (m := _momentum(cfg, [b for b in bars if b.available_at <= as_of])) is not None
        ]
        n = len(peers) + 1
        if n < cfg.min_universe:
            return None
        below = sum(1 for m in peers if m < own) + 0.5 * sum(1 for m in peers if m == own)
        return below / (n - 1), n

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        cfg = self._by_class.get(instrument.asset_class, self._default)
        if instrument not in self.universe:
            return self._flat(instrument, now, f"{instrument.symbol} no está en el universo de momentum")
        if len(bars) < cfg.needed:
            return self._flat(instrument, now, f"historia insuficiente ({len(bars)}/{cfg.needed})")
        memory = min(cfg.memory, len(bars) - cfg.needed)

        spacing = usual_spacing(bars[-SPACING_BARS:])
        peer_bars: dict[Instrument, list[Bar]] = {}
        for peer in self.universe:
            if peer == instrument or peer.asset_class != instrument.asset_class:
                continue
            fetched = self.reader.latest(peer, as_of=now, count=cfg.needed + memory)
            if any(b.available_at > now for b in fetched):
                raise LookAheadError(f"{self.strategy_id}: el lector devolvió velas futuras de {peer.symbol}")
            if usual_spacing(fetched[-SPACING_BARS:]) == spacing:
                peer_bars[peer] = fetched

        long = short = False
        last: tuple[float, int] | None = None
        for k in range(memory, -1, -1):  # de la vela más antigua a la actual
            sub = bars[: len(bars) - k]
            as_of = now if k == 0 else bars[-1 - k].available_at
            last = self._percentile(cfg, instrument, sub, peer_bars, as_of)
            if last is None:
                long = short = False
                continue
            pct = last[0]
            new_long = pct >= 1 - cfg.top or (long and pct >= 1 - cfg.hold and pct > 0.5)
            new_short = pct <= cfg.bottom or (short and pct <= cfg.hold and pct < 0.5)
            long, short = new_long, new_short and not new_long
        if last is None:
            return self._flat(instrument, now, f"universo con menos de {cfg.min_universe} activos con datos")
        pct, n = last
        rank_note = (
            f"retorno a {cfg.lookback} velas (sin las {cfg.skip} últimas), percentil {pct:.0%} de {n} de su clase"
        )
        if long:
            direction = Direction.LONG
            depth = (pct - (1 - cfg.top)) / cfg.top
            state = "entra" if pct >= 1 - cfg.top else f"mantiene (sale por debajo del {1 - cfg.hold:.0%})"
        elif short:
            direction = Direction.SHORT
            depth = (cfg.bottom - pct) / cfg.bottom
            state = "entra" if pct <= cfg.bottom else f"mantiene (sale por encima del {cfg.hold:.0%})"
        else:
            return self._flat(instrument, now, f"fuera de los grupos: {rank_note}")
        return Signal(
            strategy_id=self.strategy_id,
            instrument=instrument,
            generated_at=now,
            direction=direction,
            strength=clip01(0.5 + 0.5 * depth),
            confidence=0.5 * min(1.0, n / cfg.full_universe),
            horizon=self.metadata.horizon,
            reason=f"momentum relativo con histéresis, {state} {direction.value}: {rank_note}",
        )
