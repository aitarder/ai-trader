"""Reinicios del motor de paper: candados y archivos que deja un corte de luz, y errores que se pasan solos."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import engine.live as live
from data.config import load_data_config
from data.store import BarStore
from engine.live import LockedError, pid_alive, process_lock, process_started
from engine.runner import EngineConfig
from execution.settings import IbkrSettings
from tests.helpers_execution import FakeIbkrClient, make_settings
from tests.test_engine_live import FakeSource, live_config

NOW = datetime(2026, 12, 24, 15, 0, tzinfo=UTC)


def age(path: Path, seconds: float) -> None:
    old = time.time() - seconds
    os.utime(path, (old, old))


# --- candado -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("content", [b"", b"\x00" * 60, b"\xff\xfe basura"], ids=["vacío", "ceros", "basura"])
def test_a_lock_left_empty_by_a_power_cut_is_recovered(tmp_path: Path, content: bytes) -> None:
    """Un apagón justo al crear el candado lo deja vacío o lleno de ceros: sin dueño escrito no se recuperaba nunca y
    el motor se cerraba con código 3 cada minuto, hasta borrarlo a mano."""
    lock = tmp_path / "live.lock"
    lock.write_bytes(content)
    age(lock, 3_600)
    with process_lock(lock, NOW):
        assert lock.read_text(encoding="utf-8").startswith(f"pid {os.getpid()} ")
    assert not lock.exists()


def test_a_lock_just_created_and_still_empty_is_respected(tmp_path: Path) -> None:
    """Otro motor lo acaba de crear y aún no ha escrito su nombre: no se le quita."""
    lock = tmp_path / "live.lock"
    lock.write_bytes(b"")
    with pytest.raises(LockedError, match="ya hay un motor"), process_lock(lock, NOW):
        pass
    assert lock.exists()


def test_a_lock_of_a_dead_engine_with_my_own_number_is_recovered(tmp_path: Path) -> None:
    """Tras reiniciar el equipo, el motor nuevo puede recibir el mismo número de proceso que el que murió."""
    lock = tmp_path / "live.lock"
    lock.write_text(f"pid {os.getpid()} desde 2026-12-23T20:00:00+00:00", encoding="utf-8")
    with process_lock(lock, NOW):
        with pytest.raises(LockedError), process_lock(lock, NOW):  # el de verdad de este proceso sí se respeta
            pass
        assert lock.exists()
    assert not lock.exists()


def test_a_lock_whose_number_now_belongs_to_another_program_is_recovered(tmp_path: Path) -> None:
    """La Surface se apagó de golpe a mitad de un paso y, al encenderla, otro programa tenía ese número: el motor lo
    daba por vivo y no volvía a arrancar."""
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        started = process_started(other.pid)
        if started is None:
            pytest.skip("aquí no se puede saber cuándo arrancó un proceso")
        assert abs(started - time.time()) < 30
        lock = tmp_path / "live.lock"
        lock.write_text(f"pid {other.pid} desde 2026-12-23T20:00:00+00:00", encoding="utf-8")
        age(lock, 3_600)  # el candado es de antes de que naciera ese proceso
        with process_lock(lock, NOW):
            pass
        assert not lock.exists()

        lock.write_text(f"pid {other.pid} desde 2026-12-24T15:00:00+00:00", encoding="utf-8")  # de ahora: es suyo
        with pytest.raises(LockedError), process_lock(lock, NOW):
            pass
    finally:
        other.kill()
        other.wait()
    assert process_started(999_999_999) is None or sys.platform == "win32"


def test_an_orphan_lock_taken_first_by_another_engine_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dos motores arrancan a la vez y los dos ven el candado de uno muerto: el que llega tarde no se lo quita."""
    lock = tmp_path / "live.lock"
    lock.write_text("pid 999999999 desde 2026-12-23T20:00:00+00:00", encoding="utf-8")
    winner = f"pid {os.getppid()} desde 2026-12-24T15:00:00+00:00"
    monkeypatch.setattr(live, "remove_file", lambda path: path.write_text(winner, encoding="utf-8"))
    with pytest.raises(LockedError, match="recién arrancado"), process_lock(lock, NOW):
        pass
    assert lock.read_text(encoding="utf-8") == winner


def test_a_lock_released_while_looking_at_it_waits_for_the_next_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "live.lock"
    lock.write_text(f"pid {os.getppid()} desde 2026-12-24T15:00:00+00:00", encoding="utf-8")
    real = os.open

    def released(path: Path, flags: int) -> int:
        try:
            return real(path, flags)
        except FileExistsError:
            lock.unlink()
            raise

    monkeypatch.setattr(os, "open", released)
    with pytest.raises(LockedError, match="sin datos"), process_lock(lock, NOW):
        pass
    with process_lock(lock, NOW):
        assert lock.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="en Windows se pregunta de otra forma")
def test_an_engine_of_another_user_counts_as_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(pid: int, signal: int) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "kill", denied)
    assert pid_alive(4_321) and not pid_alive(0)


def test_a_lock_that_cannot_be_deleted_does_not_spoil_the_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Un antivirus con el candado abierto hacía fallar el paso ya terminado y dejaba el motor sin arrancar."""
    lock = tmp_path / "live.lock"

    def denied(path: Path) -> None:
        raise PermissionError(13, "Acceso denegado")

    with monkeypatch.context() as patch:
        patch.setattr(live, "remove_file", denied)
        with process_lock(lock, NOW):
            pass
    assert lock.exists() and "no se pudo borrar el candado" in capsys.readouterr().err
    with process_lock(lock, NOW):  # el paso siguiente lo recupera
        pass
    assert not lock.exists()


def test_an_error_inside_the_step_is_not_hidden_by_the_lock(tmp_path: Path) -> None:
    lock = tmp_path / "live.lock"
    with pytest.raises(RuntimeError, match="paso roto"), process_lock(lock, NOW):
        raise RuntimeError("paso roto")
    assert not lock.exists()


# --- arranque ------------------------------------------------------------------------------------------------------


def start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **kw: object) -> int:
    """``live.main(--una-vez)`` sin red, con el estado y las velas en ``tmp_path``."""
    config = live_config(tmp_path, refresh_data=False, store_path=str(tmp_path / "velas"), **kw)
    monkeypatch.setattr(live.LiveConfig, "from_config", classmethod(lambda cls: config))
    monkeypatch.setattr(
        EngineConfig,
        "from_config",
        classmethod(
            lambda cls: EngineConfig(state_path=tmp_path / "state.json", journal_path=tmp_path / "journal.jsonl")
        ),
    )
    monkeypatch.setattr(live, "_load_actions", lambda *a: None)
    monkeypatch.setattr(IbkrSettings, "load", classmethod(lambda cls: make_settings(tmp_path)))
    return live.main(["--una-vez"], clock=lambda: NOW, client_factory=FakeIbkrClient)


def test_a_passing_error_at_start_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Con el código 2 la app deja el motor parado hasta que alguien pulsa Arrancar. Un archivo abierto por otro
    programa se arregla solo: código 1, y la app lo relanza al minuto."""

    def locked(*args: object, **kw: object) -> None:
        raise PermissionError(13, "Acceso denegado", "journal.jsonl")

    monkeypatch.setattr(live, "JsonlJournal", locked)
    assert start(tmp_path, monkeypatch) == 1
    assert "se reintenta" in capsys.readouterr().err


@pytest.mark.parametrize("error", [ValueError("config rota"), FileNotFoundError(2, "No existe", "live.yaml")])
def test_a_broken_setup_still_needs_a_person(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def broken(*args: object, **kw: object) -> None:
        raise error

    monkeypatch.setattr(live, "JsonlJournal", broken)
    assert start(tmp_path, monkeypatch) == 2


def test_the_engine_starts_with_a_broken_ml_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Un ``modelo.json`` a medias (corte de luz) impedía arrancar: ahora se vota sin ML y se avisa."""
    from portfolio.ml_weights import MLConfig

    model = tmp_path / "modelo.json"
    cfg = MLConfig(enabled=True, model_path=model)
    monkeypatch.setattr(MLConfig, "from_config", classmethod(lambda cls: cfg))
    for content in ("", "\x00" * 40, "[]", '{"versions": 3}', '{"active": 1, "versions": [{}]}'):
        model.write_text(content, encoding="utf-8")
        assert start(tmp_path, monkeypatch) == 0, content
    assert "no se pudo leer el modelo del ML" in capsys.readouterr().err


def test_the_engine_starts_with_a_broken_approvals_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from engine.strategy_roster import BUILDERS, active_ids

    path = tmp_path / "aprobadas.json"
    good = next(iter(BUILDERS))
    path.write_text(json.dumps({good: {"approved_at": "2026-12-01T00:00:00+00:00"}}), encoding="utf-8")
    assert active_ids(path, NOW, 24.0) == [good]
    for content in ("", "\x00" * 40, "[1]", json.dumps({good: {}}), json.dumps({good: {"approved_at": "ayer"}})):
        path.write_text(content, encoding="utf-8")
        assert active_ids(path, NOW, 24.0) == [], content
        assert "votan solo las estrategias base" in capsys.readouterr().err


def test_a_ledger_that_cannot_be_read_is_not_an_empty_one(tmp_path: Path) -> None:
    """``held_instruments`` decía «no hay posiciones» si el libro no se podía leer, y se quedaban sin velas ni stops."""
    path = tmp_path / "ledger.json"
    settings = replace(make_settings(tmp_path), ledger_path=path)
    assert live.held_instruments(settings) == []  # sin libro: de verdad no hay nada
    for content in ("", "[]", '{"positions": {"x": {}}}', '{"positions": 3}'):
        path.write_text(content, encoding="utf-8")
        with pytest.raises(ValueError):
            live.held_instruments(settings)


def test_one_damaged_candle_file_does_not_stop_the_engine(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Un Parquet a medias de un solo valor hacía fallar todos los pasos y también el arranque (código 2)."""
    pytest.importorskip("pyarrow")
    from data.store import ParquetBackend

    folder = tmp_path / "velas" / "stock"
    folder.mkdir(parents=True)
    (folder / "AAPL-0a1b2c3d.parquet").write_bytes(b"\x00" * 500)
    cfg = replace(load_data_config(), corporate_actions_path=tmp_path / "acciones.csv")
    live._load_actions(cfg, BarStore(ParquetBackend(tmp_path / "velas")))  # lo primero que hace al arrancar
    assert "velas dañadas" in capsys.readouterr().err
    assert [p.name for p in folder.iterdir()] == ["AAPL-0a1b2c3d.parquet.roto"]


def test_refresh_downloads_again_what_was_damaged(tmp_path: Path) -> None:
    pytest.importorskip("pyarrow")
    from data.store import ParquetBackend
    from engine.live import LiveAsset, refresh_bars
    from tests.test_engine_live import SPY, START, day

    backend = ParquetBackend(tmp_path)
    source = FakeSource()

    def refresh() -> list[str]:
        return refresh_bars(
            [LiveAsset(SPY, "falsa")],
            BarStore(ParquetBackend(tmp_path)),
            load_data_config(),
            day(300),
            refresh_days=10,
            history_start=START - timedelta(days=1),
            source_factory=lambda spec, cfg: source,
        )

    assert refresh() == []
    before = len(backend.load(SPY))
    assert before > 200
    path = next(tmp_path.glob("*/*.parquet"))
    path.write_bytes(path.read_bytes()[:300])  # corte de luz a mitad
    assert refresh() == []
    assert len(ParquetBackend(tmp_path).load(SPY)) == before, "la historia entera otra vez, no solo los últimos días"
