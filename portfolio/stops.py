"""Distancia al stop (paso 7 de S2): ``atr_multiple × ATR(n) / precio``, recortada a [mínimo, máximo]."""

from __future__ import annotations

from collections.abc import Sequence

from core.contracts import Bar


def true_range(bar: Bar, prev_close: float) -> float:
    """Rango verdadero: max(high − low, |high − cierre anterior|, |low − cierre anterior|)."""
    return max(bar.high - bar.low, abs(bar.high - prev_close), abs(bar.low - prev_close))


def atr(bars: Sequence[Bar], period: int) -> float:
    """ATR simple: media de los ``period`` últimos rangos verdaderos. Necesita ``period + 1`` velas."""
    if period < 1 or len(bars) < period + 1:
        raise ValueError(f"ATR({period}) necesita {period + 1} velas y hay {len(bars)}")
    tail = bars[-(period + 1) :]
    ranges = [true_range(cur, prev.close) for prev, cur in zip(tail[:-1], tail[1:], strict=True)]
    return sum(ranges) / period


def stop_distance(bars: Sequence[Bar], *, period: int, multiple: float, minimum: float, maximum: float) -> float:
    """Distancia al stop como fracción del último cierre, entre ``minimum`` y ``maximum``."""
    raw = multiple * atr(bars, period) / bars[-1].close
    return min(maximum, max(minimum, raw))
