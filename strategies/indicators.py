"""Indicadores técnicos en Python puro.

Todos reciben una serie en orden ASCENDENTE (la última = la más reciente) y calculan el valor en la última vela
usando solo datos hasta ella, así que no pueden mirar al futuro.
"""

from __future__ import annotations

import math
from collections.abc import Sequence


def _tail(values: Sequence[float], window: int) -> Sequence[float]:
    if window < 1 or len(values) < window:
        raise ValueError(f"hacen falta {window} valores y hay {len(values)}")
    return values[-window:]


def sma(values: Sequence[float], window: int) -> float:
    """Media simple de las últimas ``window`` observaciones."""
    tail = _tail(values, window)
    return sum(tail) / window


def stdev(values: Sequence[float], window: int) -> float:
    """Desviación típica poblacional (la que usa Bollinger) de las últimas ``window`` observaciones."""
    tail = _tail(values, window)
    mean = sum(tail) / window
    return math.sqrt(sum((v - mean) ** 2 for v in tail) / window)


def rsi(values: Sequence[float], period: int) -> float:
    """RSI de Wilder (0..100) con suavizado exponencial desde el inicio de la serie. Necesita ``period + 1`` valores.

    Sin pérdidas → 100; sin ganancias → 0; serie plana → 50.
    """
    if period < 1 or len(values) < period + 1:
        raise ValueError(f"RSI({period}) necesita {period + 1} valores y hay {len(values)}")
    changes = [b - a for a, b in zip(values[:-1], values[1:], strict=True)]
    avg_gain = sum(max(c, 0.0) for c in changes[:period]) / period
    avg_loss = sum(max(-c, 0.0) for c in changes[:period]) / period
    for c in changes[period:]:
        avg_gain = (avg_gain * (period - 1) + max(c, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-c, 0.0)) / period
    if avg_loss == 0:
        return 50.0 if avg_gain == 0 else 100.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def bollinger_z(values: Sequence[float], window: int) -> float:
    """Distancia del último valor a su media, en desviaciones típicas (0 si la serie es plana)."""
    sd = stdev(values, window)
    return 0.0 if sd == 0 else (values[-1] - sma(values, window)) / sd


def donchian(highs: Sequence[float], lows: Sequence[float], window: int) -> tuple[float, float]:
    """Máximo y mínimo de las últimas ``window`` velas (incluida la actual)."""
    return max(_tail(highs, window)), min(_tail(lows, window))


def efficiency_ratio(values: Sequence[float], window: int) -> float:
    """Eficiencia de Kaufman en las últimas ``window`` variaciones: |cambio neto| / Σ|cambios|, entre 0 y 1.

    Cerca de 1 = tendencia limpia; cerca de 0 = mercado lateral. Serie plana → 0.
    """
    tail = _tail(values, window + 1)
    path = sum(abs(b - a) for a, b in zip(tail[:-1], tail[1:], strict=True))
    return 0.0 if path == 0 else abs(tail[-1] - tail[0]) / path


def clip01(value: float) -> float:
    return min(1.0, max(0.0, value))
