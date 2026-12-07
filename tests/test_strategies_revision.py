"""Tests de la revisión de ``strategies/``: parámetros no finitos y velas desordenadas."""

from __future__ import annotations

import pytest

from strategies.mean_reversion import MeanReversionStrategy
from strategies.momentum import MomentumStrategy
from strategies.trend import TrendStrategy
from tests.helpers_strategies import FakeReader, make_bars, sideways, stock

AAA = stock("AAA")


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_parametros_no_finitos_se_rechazan(bad: float) -> None:
    """``bb_std=nan`` o ``full_gap=inf`` pasaban la validación (``nan <= 0`` es falso) y dejaban la estrategia muda."""
    with pytest.raises(ValueError, match="finito"):
        MeanReversionStrategy({"bb_std": bad})
    with pytest.raises(ValueError, match="finito"):
        TrendStrategy({"full_gap": bad})
    with pytest.raises(ValueError, match="finito"):
        MomentumStrategy(FakeReader({}), [AAA], {"lookback": bad})


def test_velas_desordenadas_o_repetidas_se_rechazan() -> None:
    """Desordenadas, la "última" vela no sería la más reciente: mejor fallar que votar con datos viejos."""
    strat = TrendStrategy({"fast_ma": 2, "slow_ma": 3, "donchian_window": 2})
    bars = make_bars(AAA, sideways(10))
    now = bars[-1].available_at
    assert strat.on_bars(AAA, bars, now).strategy_id == "trend_v1"
    with pytest.raises(ValueError, match="ordenadas"):
        strat.on_bars(AAA, [*bars[:-2], bars[-1], bars[-2]], now)
    with pytest.raises(ValueError, match="ordenadas"):
        strat.on_bars(AAA, [*bars, bars[-1]], now)
