"""Limpieza de velas crudas y paso a ``Bar`` point-in-time.

Reglas (y su porqué):
- **No se reparan datos.** Una vela defectuosa se descarta y se cuenta; "arreglarla" sería inventar precios.
- **Velas sin cerrar fuera.** Si el cierre de la vela es posterior al momento de la descarga, la vela aún se
  estaba formando: guardarla metería en el histórico un precio que no fue el final.
- **Velas sin cierre definitivo fuera.** Tampoco se guarda una vela descargada antes de ``cierre + settle``
  (la ingesta usa el retraso de disponibilidad del tipo de activo): justo después del cierre el proveedor puede dar
  un valor provisional (p. ej. el VIX se fija a las 16:15 de Nueva York, la subasta de cierre de acciones tarda unos
  minutos) y, como el almacén es de solo añadir, ese valor ya no se corregiría. Se volverá a descargar más tarde.
- **Duplicados:** se queda la primera versión y se cuenta el conflicto si la segunda difiere. Quedarse con la
  última sería aceptar revisiones posteriores del proveedor como si se hubieran conocido en su momento.
- **Saltos sospechosos:** variaciones de cierre a cierre por encima del umbral se avisan (suelen ser splits o
  errores), pero no se borran: la decisión la toma una persona.
- ``available_at = cierre + retraso`` del tipo de activo (``config/data*.yaml``), nunca antes del cierre.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise

from core.contracts import Bar, Instrument
from data.models import RawBar


@dataclass(frozen=True, slots=True)
class CleaningReport:
    """Resumen de lo que hizo la limpieza (queda en el informe de ingesta)."""

    received: int
    kept: int
    dropped_invalid: int
    dropped_unclosed: int
    dropped_duplicates: int
    conflicting_duplicates: int
    suspicious_jumps: tuple[datetime, ...]
    invalid_examples: tuple[str, ...]  # hasta 5 motivos, para depurar


def clean(
    raw: Iterable[RawBar],
    *,
    retrieved_at: datetime,
    max_abs_return: float,
    settle: timedelta = timedelta(0),
) -> tuple[list[RawBar], CleaningReport]:
    """Valida, ordena y deduplica velas crudas. Devuelve las válidas y el informe.

    Una vela solo se acepta si ``timestamp + settle <= retrieved_at`` (cerrada y con cierre definitivo); si no,
    cuenta en ``dropped_unclosed``.
    """
    if retrieved_at.tzinfo is None:
        raise ValueError("retrieved_at debe llevar zona horaria")
    if settle < timedelta(0):
        raise ValueError("settle no puede ser negativo")
    if max_abs_return <= 0:
        raise ValueError("max_abs_return debe ser positivo")

    received = 0
    invalid = 0
    unclosed = 0
    examples: list[str] = []
    valid: list[RawBar] = []
    for bar in raw:
        received += 1
        problems = bar.problems()
        if problems:
            invalid += 1
            if len(examples) < 5:
                examples.append(f"{bar.timestamp.isoformat()}: {', '.join(problems)}")
            continue
        if bar.timestamp + settle > retrieved_at:
            unclosed += 1
            continue
        valid.append(RawBar(bar.timestamp.astimezone(UTC), bar.open, bar.high, bar.low, bar.close, bar.volume))

    valid.sort(key=lambda b: b.timestamp)
    deduped: list[RawBar] = []
    duplicates = 0
    conflicts = 0
    for bar in valid:
        if deduped and deduped[-1].timestamp == bar.timestamp:
            duplicates += 1
            if deduped[-1] != bar:
                conflicts += 1
            continue
        deduped.append(bar)

    jumps = tuple(
        cur.timestamp for prev, cur in pairwise(deduped) if abs(cur.close / prev.close - 1.0) > max_abs_return
    )
    report = CleaningReport(
        received=received,
        kept=len(deduped),
        dropped_invalid=invalid,
        dropped_unclosed=unclosed,
        dropped_duplicates=duplicates,
        conflicting_duplicates=conflicts,
        suspicious_jumps=jumps,
        invalid_examples=tuple(examples),
    )
    return deduped, report


def to_bars(raw: Sequence[RawBar], instrument: Instrument, availability_delay: timedelta) -> list[Bar]:
    """Convierte velas limpias en ``Bar`` con ``available_at = cierre + retraso``."""
    if availability_delay < timedelta(0):
        raise ValueError("el retraso de disponibilidad no puede ser negativo")
    return [
        Bar(
            instrument=instrument,
            timestamp=b.timestamp,
            available_at=b.timestamp + availability_delay,
            open=b.open,
            high=b.high,
            low=b.low,
            close=b.close,
            volume=b.volume,
        )
        for b in raw
    ]
