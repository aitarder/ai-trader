"""Fuente CSV local.

Formato: cabecera ``timestamp,open,high,low,close,volume``; ``timestamp`` es el CIERRE de la vela en ISO 8601
con zona horaria (p. ej. ``2024-01-02T21:00:00+00:00``). Una fecha sin zona horaria es un error: adivinarla
podría adelantar el dato varias horas.
"""

from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path

from core.contracts import Instrument
from data.models import RawBar

REQUIRED_COLUMNS = ("timestamp", "open", "high", "low", "close", "volume")


class CsvSource:
    """Lee un archivo CSV por instrumento."""

    name = "csv"

    def __init__(self, path: Path) -> None:
        self._path = path

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> list[RawBar]:
        with self._path.open(newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            missing = [c for c in REQUIRED_COLUMNS if c not in (reader.fieldnames or [])]
            if missing:
                raise ValueError(f"{self._path}: faltan columnas {missing}")
            out: list[RawBar] = []
            for line_no, row in enumerate(reader, start=2):
                ts = datetime.fromisoformat(row["timestamp"])
                if ts.tzinfo is None:
                    raise ValueError(f"{self._path}:{line_no}: timestamp sin zona horaria")
                if not start <= ts <= end:
                    continue
                out.append(
                    RawBar(
                        timestamp=ts,
                        open=float(row["open"]),
                        high=float(row["high"]),
                        low=float(row["low"]),
                        close=float(row["close"]),
                        volume=float(row["volume"]),
                    )
                )
        return out
