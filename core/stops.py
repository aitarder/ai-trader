"""Cuánto se acerca al precio un stop trailing según crece la ganancia (decisión #60).

Lo usan por igual el motor (respaldo), el simulador y el broker de IBKR: una sola fórmula para los tres."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class TrailTighten:
    """La distancia al mejor precio baja en línea recta desde la inicial (con ``start_r`` de ganancia) hasta
    ``end_fraction`` de ella (con ``end_r`` o más). 1 R = la distancia inicial del stop. Nunca menos de ``min_distance``
    ni más que la inicial.

    Como solo depende de la MEJOR ganancia vista, y esa nunca baja, el stop tampoco retrocede (decisión #53)."""

    start_r: float = 1.0
    end_r: float = 3.0
    end_fraction: float = 0.5
    min_distance: float = 0.005

    def __post_init__(self) -> None:
        values = (self.start_r, self.end_r, self.end_fraction, self.min_distance)
        if not all(math.isfinite(v) for v in values):
            raise ValueError("tighten: los valores deben ser números finitos")
        if not (0 <= self.start_r < self.end_r and 0 < self.end_fraction <= 1 and 0 < self.min_distance < 1):
            raise ValueError("tighten: 0 <= start_r < end_r, end_fraction en (0, 1] y min_distance en (0, 1)")

    def distance(self, initial: float, best_ratio: float | None, *, long: bool) -> float:
        """Distancia al mejor precio. ``best_ratio``: mejor precio visto / precio medio (``None`` = aún ninguno)."""
        if best_ratio is None or not initial > 0:
            return initial
        gain_r = (best_ratio - 1 if long else 1 - best_ratio) / initial
        done = min(1.0, max(0.0, (gain_r - self.start_r) / (self.end_r - self.start_r)))
        return min(initial, max(self.min_distance, initial * (1 - (1 - self.end_fraction) * done)))

    def to_dict(self) -> dict[str, float]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> TrailTighten | None:
        """Lo guardado en disco (``None`` en estados de antes de la decisión #60)."""
        return None if not data else cls(**{k: float(v) for k, v in data.items()})


__all__ = ["TrailTighten"]
