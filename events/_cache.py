"""Caché en memoria por bloques de fechas, común a las fuentes de ``events/`` que consultan un servicio externo.

Un backtest llama a ``events(as_of=...)`` miles de veces y los servicios gratis tienen límites (p. ej. 60
llamadas/min en Finnhub): se pide el rango por bloques de ``chunk_days`` días naturales y se reutiliza cada bloque
hasta ``refresh_days`` días de ``as_of`` después. Depende de ``as_of`` y no del reloj: en backtest es determinista;
en vivo, pasada la semana entran los datos nuevos. Un fallo del cliente (cualquier excepción) no se guarda.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, datetime, timedelta
from typing import Generic, TypeVar

T = TypeVar("T")


class ChunkCache(Generic[T]):  # noqa: UP046 - mismo estilo que el resto del repo
    def __init__(self, fetch: Callable[[date, date], Sequence[T]], *, chunk_days: int, refresh_days: int) -> None:
        if chunk_days < 1 or refresh_days < 1:
            raise ValueError("chunk_days y refresh_days deben ser al menos 1")
        self._fetch = fetch
        self._chunk = chunk_days
        self._refresh = timedelta(days=refresh_days)
        self._store: dict[int, tuple[datetime, list[T]]] = {}
        self.fetches = 0  # llamadas reales al cliente (para tests y diagnóstico)

    def get(self, start: date, end: date, as_of: datetime) -> list[T]:
        """Elementos de [start, end] (con margen: devuelve los bloques enteros que lo cubren)."""
        out: list[T] = []
        for chunk in range(start.toordinal() // self._chunk, end.toordinal() // self._chunk + 1):
            hit = self._store.get(chunk)
            if hit is None or not timedelta(0) <= as_of - hit[0] <= self._refresh:
                first = date.fromordinal(max(1, chunk * self._chunk))
                last = date.fromordinal(min(date.max.toordinal(), (chunk + 1) * self._chunk - 1))
                hit = (as_of, list(self._fetch(first, last)))
                self.fetches += 1
                self._store[chunk] = hit
            out.extend(hit[1])
        return out
