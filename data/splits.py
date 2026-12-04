"""Separación por fechas: entrenamiento, validación y fuera de muestra (OOS).

Reglas:
- Los tramos van en orden temporal y no se solapan: nunca se mezcla aleatoriamente (eso filtraría el futuro).
- Entre tramos hay un **embargo** (hueco sin datos) para que la información de las últimas velas de un tramo
  no se cuele en el siguiente a través de indicadores o etiquetas que miran varios días.
- Una vela pertenece a un tramo si su cierre está dentro Y ya estaba disponible antes de que el tramo acabe.
- **El tramo OOS está cerrado con llave:** ``split_bars`` no lo devuelve salvo que se pida explícitamente con
  ``unlock_oos=True``. Mirar el OOS muchas veces mientras se ajusta una estrategia lo convierte en un tramo de
  entrenamiento más (sobreajuste). El walk-forward con purga vive en ``validation/`` (Equipo A).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from core.contracts import Bar


@dataclass(frozen=True, slots=True)
class DateSplit:
    """Límites de los tramos (inicio incluido, fin excluido)."""

    train_start: datetime
    train_end: datetime
    validation_end: datetime
    oos_end: datetime
    embargo: timedelta

    def __post_init__(self) -> None:
        for name in ("train_start", "train_end", "validation_end", "oos_end"):
            value: datetime = getattr(self, name)
            if value.tzinfo is None:
                raise ValueError(f"{name} debe llevar zona horaria")
        if self.embargo < timedelta(0):
            raise ValueError("el embargo no puede ser negativo")
        if not self.train_start < self.train_end:
            raise ValueError("train_start debe ser anterior a train_end")
        if not self.train_end + self.embargo < self.validation_end:
            raise ValueError("el tramo de validación queda vacío tras el embargo")
        if not self.validation_end + self.embargo < self.oos_end:
            raise ValueError("el tramo fuera de muestra queda vacío tras el embargo")

    @property
    def train(self) -> tuple[datetime, datetime]:
        return self.train_start, self.train_end

    @property
    def validation(self) -> tuple[datetime, datetime]:
        return self.train_end + self.embargo, self.validation_end

    @property
    def oos(self) -> tuple[datetime, datetime]:
        return self.validation_end + self.embargo, self.oos_end


@dataclass(frozen=True, slots=True)
class SplitBars:
    """Velas repartidas por tramo. ``oos`` es ``None`` si no se desbloqueó."""

    train: tuple[Bar, ...]
    validation: tuple[Bar, ...]
    oos: tuple[Bar, ...] | None
    embargoed: int  # velas descartadas por caer en un embargo o estar disponibles tarde


def _in_segment(bar: Bar, segment: tuple[datetime, datetime]) -> bool:
    start, end = segment
    return start <= bar.timestamp < end and bar.available_at < end


def split_bars(bars: Sequence[Bar], split: DateSplit, *, unlock_oos: bool = False) -> SplitBars:
    """Reparte velas en tramos. Las de fuera del rango total se ignoran; las de los huecos se cuentan."""
    train: list[Bar] = []
    validation: list[Bar] = []
    oos: list[Bar] = []
    embargoed = 0
    for bar in sorted(bars, key=lambda b: b.timestamp):
        if not split.train_start <= bar.timestamp < split.oos_end:
            continue
        if _in_segment(bar, split.train):
            train.append(bar)
        elif _in_segment(bar, split.validation):
            validation.append(bar)
        elif _in_segment(bar, split.oos):
            oos.append(bar)
        else:
            embargoed += 1
    return SplitBars(
        train=tuple(train),
        validation=tuple(validation),
        oos=tuple(oos) if unlock_oos else None,
        embargoed=embargoed,
    )
