"""Con qué velas (15 min, 30 min, 1 h...) se hizo cada operación, para Posiciones, Diario, «Por qué» y Estadísticas.

Manda lo que apuntó el motor en el diario (campo ``velas``). Las operaciones anteriores a ese campo usan el marco que
la config actual da al símbolo: el reparto por símbolo es fijo (decisión #47). Los backtests guardados no se deducen
(usan otras velas que el bot en vivo): sin apunte, ``None``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from core.contracts import Instrument
from engine.journal import MemoryJournal

FrameAt = Callable[[Instrument, datetime], str | None]

_LABELS = {"15m": "15 min", "30m": "30 min", "1h": "1 h", "1d": "1 día"}


def frame_label(frame: object) -> str | None:
    """``15m`` → ``15 min``; un marco sin nombre propio sale tal cual y sin marco, ``None``."""
    return _LABELS.get(str(frame), str(frame)) if frame else None


def configured_frame() -> Callable[[Instrument], str | None]:
    """Velas de cada activo según ``config/live``; sin config legible, ninguna."""
    from engine.live import LiveConfig
    from engine.timeframes import bar_frame

    try:
        live = LiveConfig.from_config()
    except (OSError, ValueError, KeyError):
        return lambda _instrument: None
    return lambda instrument: bar_frame(live.source_of(instrument))


def frame_lookup(journal: MemoryJournal, *, infer: bool = True) -> FrameAt:
    """``(activo, momento) → "15m" | "30m" | "1h" | "1d" | None``. ``infer=False``: solo lo apuntado en el diario."""
    fallback = configured_frame() if infer else (lambda _instrument: None)
    return lambda instrument, at: journal.frame_at(instrument, at) or fallback(instrument)


__all__ = ["FrameAt", "configured_frame", "frame_label", "frame_lookup"]
