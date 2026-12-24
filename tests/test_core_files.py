"""``core.files``: guardar y leer archivos sin que un corte de luz ni Windows los estropeen."""

from __future__ import annotations

import importlib
import io
import json
import os
import stat
import sys
import threading
from pathlib import Path

import pytest

from core import files
from core.files import (
    append_lines,
    publish,
    read_lines,
    read_text,
    remove_file,
    temporary_for,
    write_bytes,
    write_text,
)


def denied(*_args: object, **_kw: object) -> None:
    raise PermissionError(13, "Acceso denegado")


def test_write_retries_when_windows_denies_the_replace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """22-12: «Acceso denegado» al reemplazar status.json mientras otro proceso lo tenía abierto."""
    real = os.replace
    calls: list[Path] = []
    waits: list[float] = []

    def flaky(src: Path, dst: Path) -> None:
        calls.append(dst)
        if len(calls) < 3:
            denied()
        real(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    target = tmp_path / "carpeta" / "status.json"
    write_text(target, '{"ok": "sí"}', sleep=waits.append)
    assert json.loads(target.read_text(encoding="utf-8")) == {"ok": "sí"}
    assert len(calls) == 3 and waits == [0.2, 0.4]


def test_write_gives_up_after_the_retries_and_leaves_no_litter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "estado.json"
    target.write_text("anterior", encoding="utf-8")
    monkeypatch.setattr(os, "replace", denied)
    with pytest.raises(PermissionError):
        write_text(target, "nuevo", sleep=lambda _: None)
    assert target.read_text(encoding="utf-8") == "anterior"
    assert [p.name for p in tmp_path.iterdir()] == ["estado.json"], "sin temporales olvidados"


def test_a_cut_while_writing_keeps_the_previous_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Si el proceso muere a mitad de escribir, el archivo bueno no se ha tocado."""
    target = tmp_path / "estado.json"
    write_text(target, "anterior")

    def full_disk(self: Path, data: bytes) -> int:
        with self.open("wb") as fh:
            fh.write(data[:2])
        raise OSError(28, "No queda espacio en el disco")

    monkeypatch.setattr(Path, "write_bytes", full_disk)
    with pytest.raises(OSError, match="espacio"):
        write_text(target, "nuevo")
    assert target.read_text(encoding="utf-8") == "anterior"
    assert [p.name for p in tmp_path.iterdir()] == ["estado.json"]


def test_the_content_reaches_the_disk_before_the_replace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Sin ``fsync`` antes, un apagón justo después del cambio de nombre deja el archivo vacío o lleno de ceros."""
    order: list[str] = []
    real_sync, real_replace = os.fsync, os.replace

    def sync(fd: int) -> None:
        order.append("fsync")
        real_sync(fd)

    def swap(src: Path, dst: Path) -> None:
        order.append("replace")
        real_replace(src, dst)

    monkeypatch.setattr(os, "fsync", sync)
    monkeypatch.setattr(os, "replace", swap)
    write_bytes(tmp_path / "a.bin", b"\x00\x01")
    assert order == ["fsync", "replace"]


def test_two_writers_do_not_share_the_temporary_file(tmp_path: Path) -> None:
    """La API y el motor (o dos peticiones a la vez) guardando lo mismo: cada uno con su temporal."""
    target = tmp_path / "live.yaml"
    names = [temporary_for(target)]
    thread = threading.Thread(target=lambda: names.append(temporary_for(target)))
    thread.start()
    thread.join()
    assert len({n.name for n in names}) == 2 and all(n.parent == tmp_path for n in names)
    errors: list[BaseException] = []

    def write(text: str) -> None:
        try:
            for _ in range(40):
                write_text(target, text * 2_000)
        except BaseException as exc:  # lo mira el hilo principal
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(c,)) for c in "ab"]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and target.read_text(encoding="utf-8") in ("a" * 2_000, "b" * 2_000)


@pytest.mark.skipif(os.name == "nt", reason="permisos de Unix")
def test_a_private_file_stays_private(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text("CLAVE=1\n", encoding="utf-8")
    env.chmod(0o600)
    write_text(env, "CLAVE=2\n")
    assert stat.S_IMODE(env.stat().st_mode) == 0o600


def test_publish_moves_a_finished_temporary(tmp_path: Path) -> None:
    tmp, target = tmp_path / "x.tmp", tmp_path / "x.parquet"
    tmp.write_bytes(b"datos")
    publish(tmp, target)
    assert target.read_bytes() == b"datos" and not tmp.exists()


def test_remove_retries_and_ignores_a_missing_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "live.lock"
    tries: list[int] = []
    remove_file(target)  # no existe: nada que hacer
    target.write_text("x", encoding="utf-8")
    real = Path.unlink

    def flaky(self: Path, missing_ok: bool = False) -> None:
        tries.append(1)
        if len(tries) < files.REPLACE_RETRIES:
            denied()
        real(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", flaky)
    remove_file(target, sleep=lambda _: None)
    assert not target.exists() and len(tries) == files.REPLACE_RETRIES


def test_read_lines_only_splits_on_the_line_feed(tmp_path: Path) -> None:
    """Un titular con U+2028 (o un error con U+0085) partía la línea del diario en dos con ``splitlines``."""
    rows = ["uno\u2028sigue", "dos\u2029sigue", "tres\x85sigue\x0b\x0c\x1c", ""]
    path = tmp_path / "a.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    assert [json.loads(line) for line in read_lines(path)] == rows
    path.write_bytes(b"a\r\nb\r\n\r\nc")
    assert read_lines(path) == ["a", "b", "", "c"]
    path.write_bytes(b"")
    assert read_lines(path) == []


def test_read_lines_survives_a_character_cut_in_half(tmp_path: Path) -> None:
    path = tmp_path / "a.jsonl"
    path.write_bytes('{"a": 1}\n{"b": "ñ'.encode()[:-1])
    assert read_lines(path) == ['{"a": 1}', '{"b": "\ufffd']


def test_read_retries_while_another_program_replaces_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Quien lee suele tomar el fallo por «no hay nada guardado»: ajustes de fábrica, API sin usuarios..."""
    target = tmp_path / "usuarios.json"
    write_text(target, "sebas")
    real = Path.read_text
    waits: list[float] = []

    def busy(self: Path, encoding: str | None = None) -> str:
        if len(waits) < 2:
            denied()
        return real(self, encoding=encoding)

    monkeypatch.setattr(Path, "read_text", busy)
    assert read_text(target, sleep=waits.append) == "sebas" and waits == [0.2, 0.4]
    with pytest.raises(FileNotFoundError):  # que no exista es una respuesta, no un fallo pasajero
        read_text(tmp_path / "otro.json", sleep=waits.append)
    assert len(waits) == 2


def test_append_after_a_cut_line_does_not_lose_the_new_one(tmp_path: Path) -> None:
    path = tmp_path / "carpeta" / "ordenes.jsonl"
    append_lines(path, ["uno", "dos"])
    with path.open("ab") as fh:
        fh.write(b'{"kind": "kill_sw')  # se fue la luz escribiendo
    append_lines(path, ["tres"])
    append_lines(path, ["cuatro"])
    append_lines(path, [])
    assert read_lines(path) == ["uno", "dos", '{"kind": "kill_sw', "tres", "cuatro"]


def test_append_retries_if_the_file_is_busy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """El motor renombra el buzón de órdenes para recogerlas: en ese instante Windows no deja abrirlo."""
    path = tmp_path / "ordenes.jsonl"
    real = Path.open
    waits: list[float] = []

    def busy(self: Path, mode: str = "r") -> object:
        if not waits:
            denied()
        return real(self, mode)

    monkeypatch.setattr(Path, "open", busy)
    append_lines(path, ["parar todo"], sleep=waits.append)
    assert path.read_bytes() == b"parar todo\n" and waits == [0.2]


def test_utf8_output_no_se_cae_con_una_flecha_en_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hacia un archivo o hacia la app, Windows escribe en cp1252: «→» daba error y las tildes llegaban rotas."""
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    with pytest.raises(UnicodeEncodeError):
        print("2024-01-01 → 2025-01-01")
    files.utf8_output()
    print("2024-01-01 → 2025-01-01, caída máxima ≥ 3 %")
    assert raw.getvalue().decode("utf-8").splitlines() == ["2024-01-01 → 2025-01-01, caída máxima ≥ 3 %"]


@pytest.mark.parametrize(
    "module",
    [
        "engine.backtest",
        "engine.daily_report",
        "engine.ml_train",
        "engine.narrator",
        "engine.weekly_report",
        "engine_ai.lab",
        "tools.estudio_costes",
        "tools.estudio_noticias",
        "tools.estudio_regimen",
        "tools.estudio_salidas",
        "tools.listo_para_real",
        "tools.validar_todo",
    ],
)
def test_los_programas_que_imprimen_informes_lo_piden_al_empezar(module: str, monkeypatch: pytest.MonkeyPatch) -> None:
    class Asked(Exception):  # noqa: N818
        pass

    def ask() -> None:
        raise Asked

    program = importlib.import_module(module)
    monkeypatch.setattr(program, "utf8_output", ask)
    with pytest.raises(Asked):
        program.main(["--help"])
