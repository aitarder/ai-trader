"""Con qué velas (15 min, 30 min, 1 h...) se hizo cada operación, para Posiciones, Diario, «Por qué» y Estadísticas,
y qué activo del almacén corresponde a un símbolo (:func:`find_instrument`).

Manda lo que apuntó el motor en el diario (campo ``velas``). Las operaciones anteriores a ese campo (hasta el 23-12)
usan el marco que la config da al símbolo: el reparto por símbolo es fijo (decisión #47). Si el bot ya va en velas de
1 día (#56), el que tenía antes: ninguna operación sin apunte se hizo con ellas. Los backtests guardados no se deducen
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
_SPLIT_47 = ("15m", "30m", "1h")  # el reparto del escáner antes de las velas de 1 día; los fijos iban en 1 h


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


def configured_frame(*, before_daily: bool = False) -> Callable[[Instrument], str | None]:
    """Velas de cada activo según ``config/live``; sin config legible, ninguna. Con ``before_daily``, las que tenía
    antes de pasar a velas de 1 día (``yahoo:1d``)."""
    from engine.live import LiveConfig
    from engine.timeframes import DAILY_FRAME, bar_frame, frame_for_symbol, source_frame

    try:
        live = LiveConfig.from_config()
    except (OSError, ValueError, KeyError):
        return lambda _instrument: None
    fixed = {a.instrument.symbol for a in live.assets}

    def frame(instrument: Instrument) -> str | None:
        source = live.source_of(instrument)
        if before_daily and source_frame(source) == DAILY_FRAME:
            return "1h" if instrument.symbol in fixed else frame_for_symbol(instrument.symbol, _SPLIT_47)
        return bar_frame(source)

    return frame


def frame_lookup(journal: MemoryJournal, *, infer: bool = True) -> FrameAt:
    """``(activo, momento) → "15m" | "30m" | "1h" | "1d" | None``. ``infer=False``: solo lo apuntado en el diario.

    Las notas no llevan apuntadas sus velas: sin nada antes de ese valor, las de hoy si ya se había decidido algo con
    velas de 1 día y, si no, las de entonces."""
    if not infer:
        return journal.frame_at
    today, before = configured_frame(), configured_frame(before_daily=True)
    daily = [at for noted in journal.frames.values() for at, frame in noted if frame == "1d"]
    since = min(daily, default=None)

    def lookup(instrument: Instrument, at: datetime) -> str | None:
        fallback = before if since is None or at < since else today
        return journal.frame_at(instrument, at) or fallback(instrument)

    return lookup


__all__ = ["FrameAt", "configured_frame", "find_instrument", "frame_label", "frame_lookup"]
