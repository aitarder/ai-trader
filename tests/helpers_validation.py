"""Ayudas comunes para los tests de ``validation/``."""

from __future__ import annotations

import random
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from core.contracts import AssetClass, Fill, Instrument

T0 = datetime(2024, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)
SPY = Instrument("SPY", AssetClass.ETF)
AAPL = Instrument("AAPL", AssetClass.STOCK)
BTC = Instrument("BTC-USD", AssetClass.CRYPTO)


def curve(values: Sequence[float], start: datetime = T0, step: timedelta = DAY) -> list[tuple[datetime, float]]:
    """Curva de equity con un punto cada ``step``."""
    return [(start + i * step, v) for i, v in enumerate(values)]


def curve_from_returns(
    returns: Sequence[float], start: datetime = T0, step: timedelta = DAY, initial: float = 10_000.0
) -> list[tuple[datetime, float]]:
    """Curva que reproduce exactamente ``returns`` partiendo de ``initial``."""
    values = [initial]
    for r in returns:
        values.append(values[-1] * (1 + r))
    return curve(values, start, step)


def gauss_returns(n: int, mean: float, std: float, seed: int = 7) -> list[float]:
    """Retornos normales reproducibles (semilla fija)."""
    rng = random.Random(seed)
    return [rng.gauss(mean, std) for _ in range(n)]


def fill(
    quantity: float,
    price: float,
    day: float = 0,
    costs: float = 0.0,
    instrument: Instrument = SPY,
    start: datetime = T0,
) -> Fill:
    """Ejecución de prueba ``day`` días después de ``start``."""
    return Fill(instrument, start + timedelta(days=day), quantity, price, costs)


def round_trip(
    entry_day: float,
    exit_day: float,
    pnl: float,
    *,
    costs: float = 0.0,
    instrument: Instrument = SPY,
    start: datetime = T0,
) -> list[Fill]:
    """Compra 10 a 100 y vende 10 al precio que da ``pnl`` bruto; ``costs`` se reparte entre las dos patas."""
    return [
        fill(10, 100.0, entry_day, costs / 2, instrument, start),
        fill(-10, 100.0 + pnl / 10, exit_day, costs / 2, instrument, start),
    ]
