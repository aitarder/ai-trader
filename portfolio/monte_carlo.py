"""Monte Carlo del director (paso 4 de S2): ¿qué probabilidad hay de ganar dinero con esta operación?

Método (bootstrap con semilla fija, reproducible):
- Se toman los retornos simples vela a vela recientes del propio activo (solo velas conocidas en ``now``).
- Cada camino remezcla ``horizon`` retornos con reemplazo y sigue el precio vela a vela desde la entrada.
- Stop: si la pérdida al cierre de una vela llega a ``stop_distance``, se sale a ESE cierre. Si el precio saltó
  más allá del stop (gap), la pérdida es la del salto, no la del stop: así los gaps no se maquillan.
- Si no salta el stop, se sale al cierre de la última vela del horizonte.
- Resultado neto = retorno de la posición − costes de ida y vuelta (fracción del nominal).
- Probabilidad de beneficio = caminos con resultado neto > 0 / caminos.

Limitaciones conocidas (v1): el bootstrap asume retornos independientes (no capta rachas de volatilidad), el stop
se mira solo al cierre de cada vela y los costes de salida se estiman al precio de entrada.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass

from core.contracts import Bar, Direction


@dataclass(frozen=True, slots=True)
class MonteCarloResult:
    """Resumen de la simulación (para la probabilidad y para explicar la decisión en el diario)."""

    probability: float  # fracción de caminos con resultado neto > 0
    mean_return: float  # resultado neto medio (fracción del nominal)
    stop_rate: float  # fracción de caminos que acaban en el stop
    n_paths: int


def simple_returns(bars: Sequence[Bar]) -> list[float]:
    """Retornos simples cierre a cierre, en el mismo orden que las velas."""
    return [b.close / a.close - 1.0 for a, b in zip(bars[:-1], bars[1:], strict=True)]


def simulate(
    returns: Sequence[float],
    *,
    direction: Direction,
    horizon: int,
    stop_distance: float,
    cost_fraction: float,
    n_paths: int,
    seed: int,
) -> MonteCarloResult:
    """Simula ``n_paths`` caminos de ``horizon`` velas para una posición LONG o SHORT.

    Misma entrada → mismo resultado (generador propio con ``seed``, no el global de ``random``).
    """
    if direction is Direction.FLAT:
        raise ValueError("Monte Carlo solo simula entradas LONG o SHORT")
    if not returns:
        raise ValueError("hacen falta retornos para simular")
    if horizon < 1 or n_paths < 1:
        raise ValueError("horizon y n_paths deben ser >= 1")
    if not 0 < stop_distance < 1 or cost_fraction < 0:
        raise ValueError("stop_distance en (0, 1) y cost_fraction >= 0")

    sign = 1.0 if direction is Direction.LONG else -1.0
    rng = random.Random(seed)
    population = list(returns)
    wins = 0
    stops = 0
    total = 0.0
    for _ in range(n_paths):
        growth = 1.0
        pnl = 0.0
        for r in rng.choices(population, k=horizon):
            growth *= 1.0 + r
            pnl = sign * (growth - 1.0)
            if pnl <= -stop_distance:
                stops += 1
                break
        net = pnl - cost_fraction
        total += net
        if net > 0:
            wins += 1
    return MonteCarloResult(wins / n_paths, total / n_paths, stops / n_paths, n_paths)
