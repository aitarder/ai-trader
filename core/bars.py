"""Ayudas sobre listas de velas que comparten varios módulos."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import timedelta

from core.contracts import Bar


def usual_spacing(bars: Sequence[Bar]) -> timedelta:
    """Duración habitual de las velas: la separación más repetida (a igualdad, la mayor); 0 con menos de dos velas.

    Ni la de las dos últimas ni la mínima sirven para saber el marco. Entre el cierre de un día y la primera vela del
    siguiente hay 18 h (66 h si es lunes): mirando solo esas dos, a primera hora una acción de 30 min parecía tener
    velas diarias. Y en velas de 1 h la última de la sesión de EE. UU. dura 30 min."""
    counts = Counter(b.timestamp - a.timestamp for a, b in zip(bars, bars[1:], strict=False))
    counts = Counter({gap: n for gap, n in counts.items() if gap > timedelta(0)})
    return max(counts, key=lambda gap: (counts[gap], gap), default=timedelta(0))
