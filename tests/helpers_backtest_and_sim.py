"""Ayudas para los tests de ``backtest_and_sim/``: velas, veredictos, costes falsos y lectores espía."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

from core.contracts import (
    AssetClass,
    Bar,
    Direction,
    Instrument,
    RiskDecision,
    RiskVerdict,
    StopKind,
    TradeProposal,
)

T0 = datetime(2025, 1, 6, 21, 0, tzinfo=UTC)  # lunes, cierre de NYSE en UTC
DAY = timedelta(days=1)

AAPL = Instrument("AAPL", AssetClass.STOCK, exchange="NASDAQ")
MSFT = Instrument("MSFT", AssetClass.STOCK, exchange="NASDAQ")
BTC = Instrument("BTC-USD", AssetClass.CRYPTO)


def bar(
    instrument: Instrument,
    i: int,
    *,
    open_: float,
    close: float,
    delay: timedelta = timedelta(0),
    start: datetime = T0,
) -> Bar:
    """Vela diaria número ``i`` (cierre en ``start + i días``), disponible ``delay`` después del cierre."""
    ts = start + i * DAY
    return Bar(instrument, ts, ts + delay, open_, max(open_, close) * 1.01, min(open_, close) * 0.99, close, 1e6)


def series(instrument: Instrument, opens_closes: Sequence[tuple[float, float]]) -> list[Bar]:
    return [bar(instrument, i, open_=o, close=c) for i, (o, c) in enumerate(opens_closes)]


def at(i: int, *, start: datetime = T0) -> datetime:
    """Instante del cierre de la vela ``i``."""
    return start + i * DAY


def verdict(
    instrument: Instrument,
    direction: Direction,
    quantity: float,
    *,
    decision: RiskDecision = RiskDecision.APPROVE,
    now: datetime = T0,
    stop_distance: float = 0.05,
    stop_kind: StopKind = StopKind.FIXED,
) -> RiskVerdict:
    proposal = TradeProposal(
        instrument=instrument,
        created_at=now,
        direction=direction,
        probability=0.6,
        proposed_fraction=0.005,
        stop_distance=stop_distance,
        contributing_signals=(),
        reason="test",
        stop_kind=stop_kind,
    )
    approved = 0.0 if decision is RiskDecision.BLOCK else quantity
    return RiskVerdict(proposal, decision, approved, ("test",), estimated_costs=0.0)


class FakeCosts:
    """``CostEstimator`` falso: ``fixed`` + ``rate`` × valor. Guarda cada llamada para comprobarla."""

    def __init__(self, *, rate: float = 0.001, fixed: float = 1.0) -> None:
        self.rate = rate
        self.fixed = fixed
        self.calls: list[tuple[Instrument, float, float]] = []

    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        self.calls.append((instrument, quantity, price))
        return self.fixed + self.rate * abs(quantity) * price


class SpyReader:
    """``BarReader`` en memoria que respeta ``as_of`` y registra cada consulta.

    ``leak_future=True`` simula un lector defectuoso que devuelve velas aún no disponibles.
    """

    def __init__(self, bars: Mapping[Instrument, Sequence[Bar]], *, leak_future: bool = False) -> None:
        self._bars = {k: sorted(v, key=lambda b: b.timestamp) for k, v in bars.items()}
        self._leak_future = leak_future
        self.queries: list[tuple[Instrument, datetime, int]] = []

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
        self.queries.append((instrument, as_of, count))
        bars = list(self._bars.get(instrument, ()))
        if not self._leak_future:
            bars = [b for b in bars if b.available_at <= as_of]
        return bars[-count:]
