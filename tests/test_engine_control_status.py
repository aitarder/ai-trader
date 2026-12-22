"""Foto de estado para la app (``engine.control.status_snapshot``): cada posición con su stop y el tipo de stop."""

from __future__ import annotations

from datetime import timedelta

import pytest

from core.contracts import Direction, StopKind
from engine.control import status_snapshot
from tests.helpers_engine import T0, make_bars, stock
from tests.test_engine_review import avail, sim_world

AAA = stock("AAA")


@pytest.mark.parametrize("kind", [StopKind.FIXED, StopKind.TRAILING])
def test_positions_carry_their_stop_kind(kind: StopKind) -> None:
    bars = make_bars(AAA, [100.0] * 8)
    engine, _, _ = sim_world(bars, {T0 + timedelta(days=3): Direction.LONG}, [AAA], stop_kind=kind)
    result = None
    for i in range(8):
        result = engine.step(avail(i))
    assert result is not None
    (position,) = status_snapshot(engine, result)["positions"]
    assert position["quantity"] > 0 and position["stop"] is not None
    assert position["stop_kind"] == kind.value
