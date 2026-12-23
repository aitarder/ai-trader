"""Foto de estado para la app (``engine.control.status_snapshot``): cada posición con su stop y el tipo de stop."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from core.contracts import Direction, StopKind
from engine.control import status_snapshot
from engine.journal import JsonlJournal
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


def test_positions_carry_their_bar_frame(tmp_path: Path) -> None:
    engine, _, _ = sim_world(make_bars(AAA, [100.0] * 8), {T0 + timedelta(days=3): Direction.LONG}, [AAA])
    results = [engine.step(avail(i)) for i in range(8)]
    assert status_snapshot(engine, results[-1])["positions"][0]["velas"] is None  # diario sin velas
    engine.journal = JsonlJournal(tmp_path / "j.jsonl", frame_of=lambda _i: "15m")
    assert status_snapshot(engine, results[-1])["positions"][0]["velas"] == "15m"
