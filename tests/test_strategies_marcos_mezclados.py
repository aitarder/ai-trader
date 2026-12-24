"""Momentum relativo con velas de distinta duración en el mismo universo (decisión #47: 15 min, 30 min y 1 h)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from core.contracts import Bar, Direction, Instrument
from strategies.base_strategy import BaseStrategy
from strategies.momentum import MomentumStrategy
from strategies.momentum_v2 import MomentumV2Strategy
from tests.helpers_risk import session_bars
from tests.helpers_strategies import FakeReader, stock

NOW = datetime(2026, 12, 23, 18, 0, tzinfo=UTC)
QUARTER, HOUR = timedelta(minutes=15), timedelta(hours=1)
SMALL = {"lookback": 20, "skip": 0, "top_fraction": 0.34, "bottom_fraction": 0.34, "min_universe": 3}


def _rising(symbol: str, step: timedelta, per_hour: float) -> tuple[Instrument, list[Bar]]:
    """Un valor que sube ``per_hour`` por hora de sesión, visto con velas de ``step``."""
    instrument = stock(symbol)
    rate = per_hour * (step / HOUR)
    return instrument, session_bars(instrument, [100 * (1 + rate) ** i for i in range(60)], step, NOW)


# Todo el mercado sube: los de 15 min y los de 1 h suben LO MISMO por hora (0,4 %, 0,2 % y 0,1 %).
WORLD = dict(
    [_rising(f"Q{i}", QUARTER, r) for i, r in enumerate((0.004, 0.002, 0.001))]
    + [_rising(f"H{i}", HOUR, r) for i, r in enumerate((0.004, 0.002, 0.001))]
)


@pytest.mark.parametrize("version", ["v1", "v2"])
def test_cada_marco_se_compara_solo_con_los_suyos(version: str) -> None:
    """20 velas de 1 h son tres sesiones y 20 de 15 min no llegan a una: mezclados, en un mercado que sube todos los
    de 1 h salían entre los mejores (largos) y todos los de 15 min entre los peores (cortos)."""
    reader = FakeReader(WORLD)
    strategy: BaseStrategy = (
        MomentumStrategy(reader, list(WORLD), SMALL)
        if version == "v1"
        else MomentumV2Strategy(reader, list(WORLD), {**SMALL, "hold_fraction": 0.4, "hold_memory": 0})
    )
    votes = {i.symbol: strategy.on_bars(i, bars, NOW).direction for i, bars in WORLD.items()}
    expected = (Direction.LONG, Direction.FLAT, Direction.SHORT)
    assert [votes[f"Q{i}"] for i in range(3)] == list(expected)
    assert [votes[f"H{i}"] for i in range(3)] == list(expected)


def test_sin_companeros_de_su_marco_no_vota() -> None:
    alone, bars = _rising("Q0", QUARTER, 0.004)
    world = {alone: bars, **{i: b for i, b in WORLD.items() if i.symbol.startswith("H")}}
    vote = MomentumStrategy(FakeReader(world), list(world), SMALL).on_bars(alone, bars, NOW)
    assert vote.direction is Direction.FLAT and "solo 1 activos con datos" in vote.reason
