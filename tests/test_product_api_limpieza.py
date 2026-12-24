"""Restos de la app en la carpeta temporal (``product_api/limpieza.py``)."""

from __future__ import annotations

import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from product_api import limpieza
from tests.helpers_bot_local import wait_until


def age(folder: Path, hours: float) -> None:
    old = time.time() - hours * 3_600
    os.utime(folder, (old, old))


def unpacked(temp: Path, name: str, *, hours: float = 5.0, ours: bool = True) -> Path:
    """Lo que deja PyInstaller al descomprimir ``servidor-app.exe`` (o el programa de otro, con ``ours=False``)."""
    folder = temp / name
    (folder / "config").mkdir(parents=True)
    (folder / "pyarrow").mkdir()
    (folder / "pyarrow" / "lib.pyd").write_bytes(b"x" * 1_000)
    (folder / "python312.dll").write_bytes(b"x" * 500)
    if ours:
        (folder / "config" / "live.example.yaml").write_text("a: 1\n", encoding="utf-8")
        (folder / "manifiesto_integridad.json").write_text("{}", encoding="utf-8")
    age(folder, hours)
    return folder


def test_only_the_old_leftovers_of_the_app_are_removed(tmp_path: Path) -> None:
    """Cada cierre a la fuerza (actualizar, relanzar el motor) dejaba cientos de MB para siempre en la Surface."""
    own = unpacked(tmp_path, "_MEI100")
    gone = [unpacked(tmp_path, "_MEI200"), unpacked(tmp_path, "_MEI201")]
    recent = unpacked(tmp_path, "_MEI300", hours=0.2)
    other_program = unpacked(tmp_path, "_MEI400", ours=False)
    unrelated = tmp_path / "mis cosas"
    unrelated.mkdir()
    count, freed = limpieza.clean(own)
    assert count == 2 and freed > 3_000
    assert not any(p.exists() for p in gone)
    assert all(p.exists() for p in (own, recent, other_program, unrelated))
    assert (own / "python312.dll").exists()


@pytest.mark.parametrize("by_open", [True, False])
def test_a_folder_in_use_is_left_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, by_open: bool) -> None:
    """Otro ``servidor-app`` vivo (el motor, una validación de horas): Windows no deja borrar su DLL y no se toca."""
    own, busy, free = (unpacked(tmp_path, f"_MEI{n}") for n in (1, 2, 3))
    (busy / "python3.dll").write_bytes(b"x")  # esta puede no estar cargada: no se toca aunque se pudiera
    age(busy, 5.0)
    before = sorted(p.relative_to(busy) for p in busy.rglob("*"))
    real_open, real_unlink = Path.open, Path.unlink

    def is_loaded(path: Path) -> bool:
        return path == busy / "python312.dll"

    def fake_open(self: Path, mode: str = "r", *args: Any, **kw: Any) -> Any:
        if by_open and is_loaded(self):
            raise PermissionError(13, "Acceso denegado")
        return real_open(self, mode, *args, **kw)

    def fake_unlink(self: Path, missing_ok: bool = False) -> None:
        if is_loaded(self):
            raise PermissionError(13, "Acceso denegado")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "open", fake_open)
    monkeypatch.setattr(Path, "unlink", fake_unlink)
    assert limpieza.clean(own)[0] == 1
    assert sorted(p.relative_to(busy) for p in busy.rglob("*")) == before and not free.exists()


def test_a_half_removed_folder_is_finished_the_next_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    own, folder = unpacked(tmp_path, "_MEI1"), unpacked(tmp_path, "_MEI2")

    def denied(*_a: object, **_k: object) -> None:
        raise PermissionError(13, "Acceso denegado")

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "rmtree", denied)
        assert limpieza.clean(own) == (0, 0)
    assert folder.exists()
    later = time.time() + limpieza.EVERY_S
    assert limpieza.clean(own, later)[0] == 1 and not folder.exists() and own.exists()


def test_it_only_runs_in_the_windows_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    own, old = unpacked(tmp_path, "_MEI1"), unpacked(tmp_path, "_MEI2")
    assert limpieza.start(None, "win32") is None, "sin empaquetar no hay nada que limpiar"
    assert limpieza.start(str(own), "darwin") is None and limpieza.start(str(own), "linux") is None
    monkeypatch.setattr(limpieza, "FIRST_PASS_S", 0.01)
    stop = threading.Event()
    thread = limpieza.start(str(own), "win32", stop=stop)
    assert thread is not None and wait_until(lambda: not old.exists())
    stop.set()
    thread.join(5)
    assert own.exists() and not thread.is_alive()
