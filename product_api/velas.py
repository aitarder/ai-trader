"""Con qué velas (15 min, 30 min, 1 h...) se hizo cada operación, para Posiciones, Diario, «Por qué» y Estadísticas,
y qué activo del almacén corresponde a un símbolo (:func:`find_instrument`).

Manda lo que apuntó el motor en el diario (campo ``velas``). Las operaciones anteriores a ese campo usan el marco que
la config actual da al símbolo: el reparto por símbolo es fijo (decisión #47). Los backtests guardados no se deducen
(usan otras velas que el bot en vivo): sin apunte, ``None``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from core.contracts import Instrument
from data.store import StorageBackend
from engine.journal import MemoryJournal

FrameAt = Callable[[Instrument, datetime], str | None]

_LABELS = {"15m": "15 min", "30m": "30 min", "1h": "1 h", "1d": "1 día"}


def frame_label(frame: object) -> str | None:
    """``15m`` → ``15 min``; un marco sin nombre propio sale tal cual y sin marco, ``None``."""
    return _LABELS.get(str(frame), str(frame)) if frame else None


def find_instrument(store: StorageBackend, symbol: str) -> Instrument | None:
    """El activo de ese símbolo. Si hay varios (p. ej. guardado antes sin bolsa y ahora con ella), el de velas más
    recientes: con el primero, el gráfico y su análisis podían quedarse en el que ya no se actualiza."""
    found = [i for i in store.instruments() if i.symbol.upper() == symbol.upper()]
    if len(found) < 2:
        return found[0] if found else None
    ends = {i: bars[-1].timestamp for i in found if (bars := store.load(i))}
    return max(ends, key=lambda i: ends[i], default=found[0])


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


__all__ = ["FrameAt", "configured_frame", "find_instrument", "frame_label", "frame_lookup"]
