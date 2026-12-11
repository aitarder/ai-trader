"""Ayudas comunes para los tests de ``risk/``."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from core.contracts import AssetClass, Direction, Instrument, PortfolioState, Position, TradeProposal
from risk.limits import RiskLimits

NOW = datetime(2026, 3, 2, 15, 0, tzinfo=UTC)
SPY = Instrument("SPY", AssetClass.ETF)
AAPL = Instrument("AAPL", AssetClass.STOCK)
BTC = Instrument("BTC-USD", AssetClass.CRYPTO)


def limits(**overrides: Any) -> RiskLimits:
    """Límites de prueba iguales a los de ``config/risk_limits.example.yaml``."""
    base: dict[str, Any] = {
        "allocated_capital": 10_000,
        "risk_per_trade": 0.005,
        "max_daily_loss": 0.02,
        "max_total_drawdown": 0.10,
        "max_exposure_per_asset": 0.20,
        "max_gross_exposure": 1.0,
        "allow_short": False,
    }
    base.update(overrides)
    return RiskLimits.from_dict(base)


def proposal(
    instrument: Instrument = SPY,
    direction: Direction = Direction.LONG,
    fraction: float = 0.005,
    stop: float = 0.05,
) -> TradeProposal:
    """Propuesta de prueba."""
    return TradeProposal(instrument, NOW, direction, 0.6, fraction, stop, (), "test")


def state(
    *positions: Position,
    capital: float = 10_000,
    equity: float = 10_000,
    peak: float = 10_000,
    day_start: float = 10_000,
    kill: bool = False,
) -> PortfolioState:
    """Estado de cuenta de prueba."""
    return PortfolioState(NOW, capital, equity, equity, peak, day_start, tuple(positions), kill)


class ZeroCosts:
    """``CostEstimator`` falso: siempre 0."""

    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        return 0.0


def position_of(instrument: Instrument, quantity: float, price: float = 100.0) -> Position:
    """Posición abierta de prueba."""
    return Position(instrument, quantity, price, price)
