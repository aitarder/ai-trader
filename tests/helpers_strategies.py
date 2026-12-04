"""Ayudas comunes para los tests de ``strategies/``: velas sintéticas y un lector falso."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

from core.contracts import AssetClass, Bar, Instrument

T0 = datetime(2025, 1, 2, 21, 0, tzinfo=UTC)


def stock(symbol: str) -> Instrument:
    return Instrument(symbol, AssetClass.STOCK, exchange="NYSE")


def make_bars(instrument: Instrument, closes: Sequence[float], start: datetime = T0) -> list[Bar]:
    """Una vela diaria por cierre; open = cierre anterior, high/low envuelven con un 0,5 % de margen."""
    bars: list[Bar] = []
    prev = closes[0]
    for i, close in enumerate(closes):
        ts = start + timedelta(days=i)
        high = max(prev, close) * 1.005
        low = min(prev, close) * 0.995
        bars.append(Bar(instrument, ts, ts, prev, high, low, close, 1_000.0))
        prev = close
    return bars


def linear(start: float, step: float, n: int) -> list[float]:
    return [start + step * i for i in range(n)]


def geometric(start: float, rate: float, n: int) -> list[float]:
    return [start * (1 + rate) ** i for i in range(n)]


def sideways(n: int, center: float = 100.0, amplitude: float = 1.0) -> list[float]:
    """Mercado lateral: sube y baja ``amplitude`` alternativamente."""
    return [center + (amplitude if i % 2 else 0.0) for i in range(n)]


class FakeReader:
    """Cumple ``core.interfaces.BarReader`` con velas en memoria y respeta ``as_of``."""

    def __init__(self, bars: Mapping[Instrument, Sequence[Bar]], *, leak_future: bool = False) -> None:
        self._bars = bars
        self._leak_future = leak_future  # para probar que la estrategia detecta un lector defectuoso

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
        bars = list(self._bars.get(instrument, ()))
        if not self._leak_future:
            bars = [b for b in bars if b.available_at <= as_of]
        return bars[-count:]
