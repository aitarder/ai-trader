"""Escritura de la foto de estado (``engine.control``) cuando Windows deniega el reemplazo (``core.files``)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from core import files
from engine.control import write_status
from tests.helpers_engine import make_bars, stock
from tests.test_engine_review import avail, sim_world

AAA = stock("AAA")


def test_write_status_does_not_break_the_step_when_the_file_is_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bars = make_bars(AAA, [100.0] * 5)
    engine, _, _ = sim_world(bars, {}, [AAA])
    result = engine.step(avail(4))

    def denied(src: Path, dst: Path) -> None:
        raise PermissionError(13, "Acceso denegado")

    monkeypatch.setattr(os, "replace", denied)
    monkeypatch.setattr(files, "REPLACE_WAIT_S", 0.0)
    write_status(tmp_path / "status.json", engine, result)  # no lanza
    assert "no se pudo actualizar status.json" in capsys.readouterr().err
