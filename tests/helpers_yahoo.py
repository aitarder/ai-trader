"""Tablas falsas con lo poco de ``pandas`` que usa el proyecto al leer ``yfinance`` (el CI no instala ninguno)."""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import datetime


class Column:
    """Una columna: valores y la hora de cada vela en ``index``."""

    def __init__(self, index: Iterable[datetime], values: Iterable[float]) -> None:
        self.index = list(index)
        self.iloc = list(values)

    @property
    def empty(self) -> bool:
        return not self.iloc

    def dropna(self) -> Column:
        rows = [(at, value) for at, value in zip(self.index, self.iloc, strict=True) if not math.isnan(value)]
        return Column([at for at, _ in rows], [value for _, value in rows])

    def fillna(self, value: float) -> Column:
        return Column(self.index, [value if math.isnan(v) else v for v in self.iloc])

    def sum(self) -> float:
        return math.fsum(self.iloc)


class Table:
    """Las velas de un símbolo: (hora de apertura, columnas)."""

    def __init__(self, rows: Iterable[tuple[datetime, Mapping[str, float]]]) -> None:
        self.rows = list(rows)

    @property
    def empty(self) -> bool:
        return not self.rows

    def dropna(self) -> Table:
        return Table((at, row) for at, row in self.rows if not any(math.isnan(v) for v in row.values()))

    def iterrows(self) -> Iterator[tuple[datetime, Mapping[str, float]]]:
        return iter(self.rows)

    def __getitem__(self, column: str) -> Column:
        return Column([at for at, _ in self.rows], [row[column] for _, row in self.rows])


class Tables(dict[str, Table]):
    """Lo que devuelve ``yfinance.download`` con ``group_by="ticker"``: una tabla por símbolo."""

    @property
    def empty(self) -> bool:
        return not self


def minute_bars(rows: Sequence[tuple[datetime, float, float]]) -> Table:
    """Velas de 1 minuto: (hora, cierre, volumen)."""
    return Table((at, {"Close": close, "Volume": volume}) for at, close, volume in rows)
