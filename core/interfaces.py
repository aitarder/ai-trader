"""Interfaces fijas entre módulos: cada bloque implementa la suya y la integración los conecta.

Si cada módulo cumple su interfaz, el motor completo encaja sin tocar nada más. Cambiar una firma de aquí
requiere avisar en el PR a la otra persona.

    data/ ──Bar──▶ strategies/ ──Signal──▶ portfolio/ ──TradeProposal──▶ risk/ ──RiskVerdict──▶ execution/ ──Fill
    events/ ──MarketEvent──▶ portfolio/ y risk/              (backtest_and_sim/ implementa el mismo Broker)
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from core.contracts import (
    Bar,
    DecisionRecord,
    Fill,
    Instrument,
    MarketEvent,
    PortfolioState,
    RiskVerdict,
    Signal,
    TradeProposal,
)


class BarReader(Protocol):
    """data/ — ya implementado por ``data.store.PointInTimeReader``."""

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]: ...


class EventSource(Protocol):
    """events/ — eventos conocidos hasta ``as_of``."""

    def events(self, *, as_of: datetime) -> Sequence[MarketEvent]: ...


class Director(Protocol):
    """portfolio/ — convierte los votos en una propuesta (o ninguna) usando ML + Monte Carlo."""

    def propose(
        self,
        instrument: Instrument,
        signals: Sequence[Signal],
        events: Sequence[MarketEvent],
        state: PortfolioState,
        now: datetime,
    ) -> TradeProposal | None: ...


class RiskGate(Protocol):
    """risk/ — determinista: aprueba, reduce o bloquea. Precio de referencia = último cierre conocido."""

    def evaluate(self, proposal: TradeProposal, state: PortfolioState, price: float, now: datetime) -> RiskVerdict: ...


class Broker(Protocol):
    """execution/ (IBKR) y backtest_and_sim/ (simulador) implementan exactamente esto."""

    def submit(self, verdict: RiskVerdict, now: datetime) -> Fill | None: ...

    def state(self, now: datetime) -> PortfolioState: ...


class Journal(Protocol):
    """Diario de decisiones (lo implementa la integración)."""

    def record(self, record: DecisionRecord) -> None: ...
