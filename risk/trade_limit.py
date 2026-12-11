"""Techo fijo de entradas nuevas por día (decisión #34, bloque S35).

Determinista y sin IA: cuenta las entradas que ``risk/`` aprueba (o reduce) en el día UTC de ``now`` y bloquea la
siguiente cuando se llega a ``max_entries``. El director (``portfolio/``) decide y mide cuántas operaciones hacen
falta cada día (presupuesto adaptativo), pero este techo es el que manda: nunca se pasa.

- Los cierres (``Direction.FLAT``), los stops y el kill-switch NO cuentan ni se bloquean por este techo.
- El día es la fecha UTC de ``now`` (mismo criterio en backtest, paper y real).
- ``to_dict``/``from_dict``: el motor puede guardarlo entre reinicios, igual que el kill-switch; sin guardarlo, un
  reinicio a mitad de día reinicia el contador (por eso conviene guardarlo).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from typing import Any


class DailyEntryLimit:
    """Contador de entradas del día con tope fijo."""

    def __init__(self, max_entries: int) -> None:
        if isinstance(max_entries, bool) or not isinstance(max_entries, int) or max_entries < 1:
            raise ValueError(f"max_entries debe ser un entero >= 1, recibido {max_entries!r}")
        self.max_entries = max_entries
        self._day: date | None = None
        self._count = 0

    @staticmethod
    def _day_of(now: datetime) -> date:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now debe llevar zona horaria (UTC)")
        return now.astimezone(UTC).date()

    def count(self, now: datetime) -> int:
        """Entradas ya aprobadas en el día de ``now``."""
        return self._count if self._day == self._day_of(now) else 0

    def reached(self, now: datetime) -> str | None:
        """Motivo de bloqueo si el techo del día está lleno; ``None`` si aún caben entradas."""
        used = self.count(now)
        if used >= self.max_entries:
            return (
                f"tope diario de operaciones alcanzado: {used} de {self.max_entries} entradas hoy "
                f"({self._day_of(now).isoformat()} UTC); los cierres y stops siguen permitidos"
            )
        return None

    def register(self, now: datetime) -> None:
        """Anota una entrada aprobada en el día de ``now``."""
        day = self._day_of(now)
        if self._day != day:
            self._day, self._count = day, 0
        self._count += 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_entries": self.max_entries,
            "day": None if self._day is None else self._day.isoformat(),
            "count": self._count,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], max_entries: int | None = None) -> DailyEntryLimit:
        """Restaura el contador. El techo es el de la config actual (``max_entries``), no el guardado."""
        limit = cls(max_entries if max_entries is not None else int(data["max_entries"]))
        day = data.get("day")
        limit._day = None if day is None else date.fromisoformat(str(day))
        limit._count = int(data.get("count", 0))
        return limit
