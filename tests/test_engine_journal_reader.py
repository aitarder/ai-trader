"""``JournalReader``: seguir un diario que crece leyendo solo lo nuevo, con el mismo resultado que leerlo entero."""

from __future__ import annotations

import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from core.contracts import Direction, Fill
from engine.journal import EquityPoint, JournalReader, JsonlJournal, MemoryJournal, Note, read_journal
from tests.test_portfolio_ml_weights import SPY, T0, decision, signal


def _write(path: Path, days: int) -> None:
    """Cada día: una decisión, una ejecución, una foto y un aviso con tildes, «�» y separadores raros."""
    j = JsonlJournal(path, frame_of=lambda i: "30m")
    for k in range(days):
        at = T0 + timedelta(days=k)
        j.record(decision(at, [signal("trend_v1", Direction.LONG, at)]))
        j.record_fill(Fill(SPY, at + timedelta(hours=1), 1.0 if k % 2 == 0 else -1.0, 100.0 + k, 0.5), "paper")
        j.record_equity(EquityPoint(at, 1_000.0 + k, 500.0, 1_000.0, 0.0, False), "paper")
        j.record_note(Note(at, f"aviso {k}: caída\u2028del mercado «�»", SPY if k % 2 else None), "paper")
    j.close()


def _count_parsed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    parsed: list[str] = []
    real = json.loads

    def counting(text: str) -> Any:
        parsed.append(text)
        return real(text)

    monkeypatch.setattr("engine.journal.json.loads", counting)
    return parsed


def test_following_a_growing_file_gives_the_same_as_reading_it_whole(tmp_path: Path) -> None:
    whole = tmp_path / "entero.jsonl"
    _write(whole, 6)
    data = whole.read_bytes()
    path = tmp_path / "journal.jsonl"
    reader = JournalReader()
    assert reader.read(path) == MemoryJournal()
    for size in [*range(0, len(data), 97), len(data) - 1, len(data)]:  # cortes a mitad de línea y de una tilde
        with path.open("ab") as fh:
            fh.write(data[path.stat().st_size : size])
        assert reader.read(path) == read_journal(path), size
    got = reader.read(path)
    assert (len(got.decisions), len(got.fills), len(got.equity), len(got.notes)) == (6, 6, 6, 6)
    assert got.frame_at(SPY, T0 + timedelta(days=3)) == "30m"


def test_only_new_lines_are_parsed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "journal.jsonl"
    _write(path, 50)
    reader = JournalReader()
    reader.read(path)
    parsed = _count_parsed(monkeypatch)
    assert len(reader.read(path).notes) == 50 and parsed == []
    JsonlJournal(path).record_note(Note(T0, "nuevo"), "paper")
    assert [n.message for n in reader.read(path).notes][-1] == "nuevo"
    assert len(parsed) == 1


def test_a_shorter_rewritten_or_new_file_is_read_from_scratch(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    _write(path, 5)
    reader = JournalReader()
    reader.read(path)
    lines = path.read_bytes().splitlines(keepends=True)
    path.write_bytes(b"".join(lines[:4]))  # más corto
    assert reader.read(path) == read_journal(path)
    _write(path, 5)
    reader.read(path)
    with path.open("r+b") as fh:  # el mismo tamaño, otra última línea
        fh.write(b"".join(reversed(path.read_bytes().splitlines(keepends=True))))
    assert reader.read(path) == read_journal(path)
    other = tmp_path / "otro.jsonl"
    _write(other, 9)
    os.replace(other, path)
    assert reader.read(path) == read_journal(path)
    path.unlink()
    assert reader.read(path) == MemoryJournal()


def test_what_it_returns_can_be_changed_without_spoiling_the_next_read(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    _write(path, 3)
    reader = JournalReader()
    first = reader.read(path)
    first.decisions.clear()
    first.fills.reverse()
    first.frames.clear()
    assert reader.read(path) == read_journal(path)


def test_a_damaged_line_in_the_middle_is_an_error_every_time_until_it_is_fixed(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    _write(path, 2)
    reader = JournalReader()
    before = reader.read(path)
    good = path.read_bytes()
    path.write_bytes(good + b"{roto\n" + good)
    for _ in range(2):
        with pytest.raises(ValueError):
            reader.read(path)
    path.write_bytes(good + b"{roto\n")  # la última, dañada: se ignora, como en read_journal
    assert reader.read(path) == before == read_journal(path)


def test_it_forgets_the_files_nobody_asks_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    reader = JournalReader(max_files=2, keep_s=600.0, clock=lambda: now[0])
    paths = [tmp_path / f"{k}.jsonl" for k in range(3)]
    for p in paths:
        _write(p, 2)
        reader.read(p)
    parsed = _count_parsed(monkeypatch)
    reader.read(paths[1])
    reader.read(paths[2])
    assert parsed == []  # los dos últimos se recuerdan
    reader.read(paths[0])
    assert len(parsed) == 8  # el primero se soltó
    now[0] = 601.0
    reader.read(paths[0])
    assert len(parsed) == 16  # y todos, si nadie pregunta en 10 minutos
