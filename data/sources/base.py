"""Interfaz común de las fuentes de datos."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from core.contracts import Instrument
from data.models import RawBar


class DataSource(Protocol):
    """Una fuente devuelve velas crudas con ``timestamp`` = cierre de la vela en UTC.

    Puede devolver velas sin terminar o defectuosas: la limpieza (``data.cleaning``) las descarta.
    """

    name: str

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> Sequence[RawBar]:
        """Velas cuyo cierre está en ``[start, end]``."""
        ...
