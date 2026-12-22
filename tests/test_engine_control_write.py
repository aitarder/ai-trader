"""Escritura de la foto de estado (``engine.control``): reintentos cuando Windows deniega el reemplazo."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from engine import control
from engine.control import _atomic_write, write_status
from tests.helpers_engine import make_bars, stock
from tests.test_engine_review import avail, sim_world

AAA = stock("AAA")


def test_atomic_write_retries_when_windows_denies_the_replace(tmp_path: Path) -> None:
    """22-12: «Acceso denegado» al reemplazar status.json mientras otro proceso lo tenía abierto."""
    calls: list[int] = []

    def flaky(src: Path, dst: Path) -> None:
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError(13, "Acceso denegado")
        os.replace(src, dst)

    target = tmp_path / "status.json"
    _atomic_write(target, '{"ok": true}', replace=flaky, sleep=lambda _: None)
    assert len(calls) == 3 and json.loads(target.read_text(encoding="utf-8")) == {"ok": True}


def test_atomic_write_gives_up_after_the_retries(tmp_path: Path) -> None:
    def denied(src: Path, dst: Path) -> None:
        raise PermissionError(13, "Acceso denegado")

    with pytest.raises(PermissionError):
        _atomic_write(tmp_path / "status.json", "{}", replace=denied, sleep=lambda _: None)


def test_write_status_does_not_break_the_step_when_the_file_is_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bars = make_bars(AAA, [100.0] * 5)
    engine, _, _ = sim_world(bars, {}, [AAA])
    result = engine.step(avail(4))

    def denied(src: Path, dst: Path) -> None:
        raise PermissionError(13, "Acceso denegado")

    monkeypatch.setattr(os, "replace", denied)
    monkeypatch.setattr(control, "REPLACE_WAIT_S", 0.0)
    write_status(tmp_path / "status.json", engine, result)  # no lanza
    assert "no se pudo actualizar status.json" in capsys.readouterr().err
