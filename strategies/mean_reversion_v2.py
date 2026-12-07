"""Estrategia ★2 v2 — reversión a la media (RSI + Bollinger) con parámetros por clase de activo (horizonte SHORT).

La lógica es exactamente la de ``mean_reversion_v1`` (se delega en ella, una instancia por clase de activo); lo único
nuevo es la subsección opcional ``by_asset_class`` de ``config/strategies.example.yaml``. Sin ella, vota igual que la
v1 (con otro ``strategy_id``).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from datetime import datetime

from core.contracts import AssetClass, Bar, Instrument, Signal
from strategies.base_strategy import BaseStrategy, StrategyMetadata
from strategies.mean_reversion import MeanReversionStrategy
from strategies.params import resolve_params_by_class

STRATEGY_ID = "mean_reversion_v2"


class MeanReversionV2Strategy(BaseStrategy):
    """Reversión a la media con parámetros por clase de activo."""

    def __init__(
        self,
        params: Mapping[str, float] | None = None,
        by_asset_class: Mapping[str, Mapping[str, float]] | None = None,
    ) -> None:
        default, per_class = resolve_params_by_class(STRATEGY_ID, params, by_asset_class)
        self._default = MeanReversionStrategy(default)
        self._by_class: dict[AssetClass, MeanReversionStrategy] = {
            c: MeanReversionStrategy(p) for c, p in per_class.items()
        }
        base = self._default.metadata
        super().__init__(
            StrategyMetadata(
                strategy_id=STRATEGY_ID,
                family=base.family,
                horizon=base.horizon,
                description=base.description + " (parámetros por clase de activo)",
                params=default,
                min_history=min(s.metadata.min_history for s in (self._default, *self._by_class.values())),
            )
        )

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        impl = self._by_class.get(instrument.asset_class, self._default)
        return dataclasses.replace(impl.on_bars(instrument, bars, now), strategy_id=self.strategy_id)
