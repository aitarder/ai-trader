"""El diario del motor tal como lo consulta la app: un solo lector para todas las pantallas y los avisos.

Todo lo que en ``product_api/`` lea un diario usa :func:`read_journal` de aquí, que recuerda lo ya leído
(``engine.journal.JournalReader``): si cada pantalla lo leyera entero, al cabo de unas semanas la app dejaría de
contestar a tiempo.
"""

from __future__ import annotations

from pathlib import Path

from engine.journal import JournalReader, MemoryJournal

_reader = JournalReader()


def read_journal(path: Path) -> MemoryJournal:
    """El diario de ``path`` al día (vacío si no existe). Es una copia: se puede ordenar o filtrar sin miedo."""
    return _reader.read(path)


__all__ = ["read_journal"]
