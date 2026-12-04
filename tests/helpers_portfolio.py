"""Ayudas comunes para los tests de ``portfolio/``: señales, estados, costes falsos y parámetros."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any

from core.config import load_config
from core.contracts import Direction, Horizon, Instrument, PortfolioState, Position, Signal
from portfolio.params import PortfolioParams, params_from_dict
from tests.helpers_strategies import T0

NOW = T0 + timedelta(days=400)


def sig(
    strategy_id: str,
    instrument: Instrument,
    direction: Direction,
    strength: float = 1.0,
    confidence: float = 1.0,
    horizon: Horizon = Horizon.MEDIUM,
    at: Any = None,
) -> Signal:
    return Signal(strategy_id, instrument, at or NOW, direction, strength, confidence, horizon, "test")


def state(*positions: Position, capital: float = 10_000.0) -> PortfolioState:
    return PortfolioState(NOW, capital, capital, capital, capital, capital, positions)


def position(instrument: Instrument, quantity: float, price: float = 100.0) -> Position:
    return Position(instrument, quantity, price, price)


class FakeCosts:
    """Cumple ``CostEstimator``: coste = ``rate`` × |cantidad| × precio. Guarda las llamadas."""

    def __init__(self, rate: float = 0.001) -> None:
        self.rate = rate
        self.calls: list[tuple[Instrument, float, float]] = []

    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        self.calls.append((instrument, quantity, price))
        return self.rate * abs(quantity) * price


def params(**overrides: Any) -> PortfolioParams:
    """Parámetros de la config de ejemplo con claves de primer nivel o de ``monte_carlo``/``stop`` cambiadas."""
    data: dict[str, Any] = load_config("portfolio")
    for key, value in overrides.items():
        if key in ("monte_carlo", "stop") and isinstance(value, Mapping):
            data[key] = {**data[key], **value}
        else:
            data[key] = value
    return params_from_dict(data)
