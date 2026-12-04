"""Reloj del motor y lector vigilado: la última barrera contra mirar al futuro.

El motor fija el "ahora" al empezar cada paso. Todos los módulos que leen velas (estrategias, director, simulador)
reciben el MISMO ``GuardedReader``: si alguno pide velas con ``as_of`` posterior al ahora del motor, o el lector
de abajo devolviera una vela aún no disponible, se lanza ``LookAheadError`` en vez de dar un resultado falso.
"""

from __future__ import annotations

from datetime import datetime

from core.contracts import Bar, Instrument, LookAheadError
from core.interfaces import BarReader


def require_utc(name: str, value: datetime) -> None:
    """Las fechas del motor siempre llevan zona horaria."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} debe llevar zona horaria (UTC)")


class GuardedReader:
    """Cumple ``BarReader``; envuelve a otro y no deja leer más allá del ahora del motor."""

    def __init__(self, inner: BarReader) -> None:
        self._inner = inner
        self._now: datetime | None = None

    @property
    def adjusted(self) -> bool:
        """True si el lector de abajo da precios ajustados por splits/dividendos (``data/``, bloque C3)."""
        return getattr(self._inner, "adjusted", False) is True

    @property
    def now(self) -> datetime | None:
        """Ahora fijado por el motor (None antes del primer paso)."""
        return self._now

    def set_now(self, now: datetime) -> None:
        """Lo llama el motor al empezar cada paso. El reloj nunca retrocede."""
        require_utc("now", now)
        if self._now is not None and now < self._now:
            raise ValueError(f"el reloj no puede retroceder: {now.isoformat()} < {self._now.isoformat()}")
        self._now = now

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
        """Igual que ``BarReader.latest`` pero comprobando el reloj antes y después de leer."""
        require_utc("as_of", as_of)
        if self._now is None:
            raise LookAheadError("lectura de velas antes de que el motor fije el reloj")
        if as_of > self._now:
            raise LookAheadError(f"se leen velas a {as_of.isoformat()} pero el ahora es {self._now.isoformat()}")
        bars = self._inner.latest(instrument, as_of=as_of, count=count)
        for bar in bars:
            if bar.available_at > as_of:
                raise LookAheadError(
                    f"el lector devolvió una vela de {instrument.symbol} disponible el {bar.available_at.isoformat()}"
                    f" (as_of {as_of.isoformat()})"
                )
            if bar.instrument != instrument:
                raise ValueError(f"el lector devolvió velas de {bar.instrument.symbol} al pedir {instrument.symbol}")
        return bars
