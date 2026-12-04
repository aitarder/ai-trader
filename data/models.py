"""Tipos internos de ``data/``.

Solo viven aquí los tipos que no salen del módulo. Lo que entregamos a otros módulos es ``core.contracts.Bar``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime


class DataSourceUnavailableError(RuntimeError):
    """La fuente de datos no se puede usar (falta la librería o el proveedor no responde)."""


@dataclass(frozen=True, slots=True)
class RawBar:
    """Vela tal como llega del proveedor, ya con ``timestamp`` = CIERRE de la vela en UTC.

    Todavía no está limpia ni tiene ``available_at``: eso lo añade ``data.cleaning``.
    Cada fuente es responsable de convertir su convención (muchas fechan la vela por su APERTURA)
    a cierre, porque usar la apertura como fecha haría que el backtest viera la vela antes de que termine.
    """

    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    def problems(self) -> list[str]:
        """Lista de defectos que impiden usar la vela (vacía si es válida)."""
        out: list[str] = []
        if self.timestamp.tzinfo is None or self.timestamp.utcoffset() is None:
            out.append("timestamp sin zona horaria")
        values = (self.open, self.high, self.low, self.close, self.volume)
        if not all(math.isfinite(v) for v in values):
            out.append("valores no finitos (NaN o infinito)")
            return out
        if min(self.open, self.high, self.low, self.close) <= 0:
            out.append("precio no positivo")
        if self.low > min(self.open, self.close) or self.high < max(self.open, self.close):
            out.append("OHLC incoherente")
        if self.volume < 0:
            out.append("volumen negativo")
        return out
