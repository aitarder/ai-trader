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
    """data/ — ya implementado por ``data.store.PointInTimeReader``.

    Devuelve las ``count`` últimas velas conocidas en ``as_of``, en orden ASCENDENTE de fecha (la última = la más
    reciente). Las clases que necesiten velas de otros activos (momentum, director) reciben un ``BarReader`` en su
    constructor.
    """

    def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]: ...


class EventSource(Protocol):
    """events/ — eventos conocidos hasta ``as_of``."""

    def events(self, *, as_of: datetime) -> Sequence[MarketEvent]: ...


class Director(Protocol):
    """portfolio/ — convierte los votos en una propuesta (o ninguna) usando ML + Monte Carlo.

    Recibe un ``BarReader`` en el constructor para leer precios. Con posición abierta, propone ``Direction.FLAT``
    si la votación se vuelve en contra; si no hay nada que hacer, devuelve ``None``.
    """

    def propose(
        self,
        instrument: Instrument,
        signals: Sequence[Signal],
        events: Sequence[MarketEvent],
        state: PortfolioState,
        now: datetime,
    ) -> TradeProposal | None: ...


class RiskGate(Protocol):
    """risk/ — determinista: aprueba, reduce o bloquea. ``price`` = último cierre conocido del activo.

    Reglas completas en el docstring de ``core.contracts.RiskVerdict``.
    """

    def evaluate(self, proposal: TradeProposal, state: PortfolioState, price: float, now: datetime) -> RiskVerdict: ...


class Broker(Protocol):
    """execution/ (IBKR) y backtest_and_sim/ (simulador) implementan exactamente esto.

    ``Fill.price`` es el precio de ejecución bruto (en el simulador: apertura de la vela siguiente) y ``Fill.costs``
    todos los costes de ``risk/costs.py`` aparte (no se cuentan dos veces). El sentido sale de
    ``verdict.proposal.direction``; FLAT cierra toda la posición. ``state()`` rellena ``kill_switch_active`` con el
    valor que le pase el motor (S5).
    """

    def submit(self, verdict: RiskVerdict, now: datetime) -> Fill | None: ...

    def state(self, now: datetime) -> PortfolioState: ...


class Journal(Protocol):
    """Diario de decisiones (lo implementa la integración)."""

    def record(self, record: DecisionRecord) -> None: ...
