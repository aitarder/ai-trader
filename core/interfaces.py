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


class CostEstimator(Protocol):
    """Costes de una operación. Lo implementa ``risk.costs.CostModel`` (S1); portfolio/ y el simulador dependen
    solo de esta interfaz (en sus tests, un objeto falso)."""

    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        """Coste total (comisión + impuestos + spread + slippage) en la moneda del activo para ``|quantity|`` unidades.

        Signo de ``quantity``: positiva = compra, negativa = venta (una venta o el cierre FLAT de un largo es
        negativa). Solo cambia el impuesto de compra, que se cobra en compras. Si el llamador no sabe el lado,
        pasa la cantidad en positivo y se cobra el impuesto (lado prudente). Siempre devuelve un coste >= 0.
        """
        ...


class Broker(Protocol):
    """execution/ (IBKR) y backtest_and_sim/ (simulador) implementan exactamente esto.

    - ``submit`` NO ejecuta: deja la orden pendiente (simulador) o la envía (IBKR) y no devuelve nada.
    - ``fills(now)`` devuelve las ejecuciones ocurridas desde la última llamada con ``filled_at <= now`` (las
      posteriores esperan a la siguiente llamada: el motor rechaza un ``Fill`` futuro). El simulador ejecuta cada orden
      pendiente en la APERTURA de la primera vela con ``timestamp`` posterior al envío y ``available_at <= now``.
    - ``Fill.price`` = precio de ejecución bruto; ``Fill.costs`` = ``CostEstimator.estimate`` aparte (no se cuentan
      dos veces). ``Fill.filled_at`` = ``timestamp`` de la vela de ejecución.
    - El sentido sale de ``verdict.proposal.direction``; FLAT cierra toda la posición. BLOCK no hace nada.
    - Una entrada cuya cantidad no cumple el paso y el mínimo del activo (``risk.quantity``, las mismas reglas que
      usa ``risk/``) lanza ``ValueError`` y no se envía: nunca se manda al broker algo que rechazaría.
    - ``configure`` lo llama el motor (S5) para fijar capital asignado y copia del kill-switch, que ``state`` devuelve.
    - "Equity de inicio de día" = equity del último ``state`` anterior al día UTC nuevo, si fue hace 4 días o menos
      (fin de semana o festivo); si no (primer ``state`` o parada larga), la del primer ``state`` del día. Así la
      pérdida de un día incluye el gap y la sesión aunque solo haya un ``state`` diario.
    """

    def submit(self, verdict: RiskVerdict, now: datetime) -> None: ...

    def fills(self, now: datetime) -> list[Fill]: ...

    def state(self, now: datetime) -> PortfolioState: ...

    def configure(self, *, allocated_capital: float, kill_switch_active: bool) -> None: ...


class Journal(Protocol):
    """Diario de decisiones (lo implementa la integración)."""

    def record(self, record: DecisionRecord) -> None: ...
