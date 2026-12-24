"""Cliente IBKR falso en memoria y utilidades para los tests de ``execution/`` (sin conexión real)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from core.contracts import (
    AssetClass,
    Direction,
    Instrument,
    RiskDecision,
    RiskVerdict,
    StopKind,
    TradeProposal,
)
from execution.ibkr_broker import IbkrBroker
from execution.ibkr_client import (
    BrokerConnectionError,
    BrokerError,
    BrokerPosition,
    ContractSpec,
    ExecutionReport,
    OrderAction,
    OrderRequest,
    OrderStatus,
    OrderUpdate,
    SecType,
)
from execution.settings import IbkrSettings
from risk.quantity import QuantityRules

T0 = datetime(2026, 12, 7, 14, 30, tzinfo=UTC)
ACCOUNT = "DU1234567"
SPY = Instrument("SPY", AssetClass.ETF)
AAPL = Instrument("AAPL", AssetClass.STOCK)
BTC = Instrument("BTC/USD", AssetClass.CRYPTO)
NVDA = Instrument("NVDA", AssetClass.STOCK)
IGNORED = frozenset({NVDA.symbol})


class FakeCosts:
    """``CostEstimator`` falso: 1 + 0,1 % del nominal (reconocible en los tests)."""

    def __init__(self) -> None:
        self.calls: list[tuple[Instrument, float, float]] = []

    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        self.calls.append((instrument, quantity, price))
        return 1.0 + 0.001 * abs(quantity) * price


@dataclass
class _Order:
    request: OrderRequest
    order_id: int
    status: OrderStatus = OrderStatus.SUBMITTED
    filled: float = 0.0
    message: str = ""


@dataclass
class FakeIbkrClient:
    """Imita a TWS/Gateway: órdenes, ejecuciones (repetidas al reconectar), posiciones y precios.

    Las posiciones de IBKR se mueven solas con cada ejecución, como en la realidad; ``manual_trade`` simula a
    alguien operando a mano en TWS (sin nuestro ``orderRef``).
    """

    accounts: list[str] = field(default_factory=lambda: [ACCOUNT])
    connected: bool = False
    connect_failures: int = 0  # cuántos connect() siguientes fallan
    connect_calls: int = 0
    place_error: Exception | None = None
    drop_on_place: bool = False  # la conexión cae durante place_order (la orden SÍ llega a IBKR)
    forget_orders_on_reconnect: bool = False
    confirm_cancels: bool = True  # False = IBKR tarda en confirmar (queda PendingCancel)
    cancel_after_pumps: int = 0  # > 0: la confirma al cabo de tantas lecturas, como IBKR (unas décimas de segundo)
    cancel_requests: list[str] = field(default_factory=list)
    prices: dict[str, float] = field(default_factory=dict)
    price_sources: dict[str, str] = field(default_factory=dict)
    ticks: dict[str, float] = field(default_factory=dict)
    orders: dict[str, _Order] = field(default_factory=dict)
    execs: list[ExecutionReport] = field(default_factory=list)
    broker_positions: dict[str, BrokerPosition] = field(default_factory=dict)
    placed: list[OrderRequest] = field(default_factory=list)
    keeps_past: bool = False  # ¿da las ejecuciones de otros días si se le piden? (IB Gateway, según su versión, no)
    past: list[ExecutionReport] = field(default_factory=list)  # las de otros días
    _cancelling: dict[str, int] = field(default_factory=dict)
    _next_id: int = 100
    _exec_seq: int = 0

    # --- IbkrClient ---

    def connect(self, host: str, port: int, client_id: int, timeout: float) -> None:
        self.connect_calls += 1
        if self.connect_failures > 0:
            self.connect_failures -= 1
            raise BrokerConnectionError("TWS no responde")
        if self.forget_orders_on_reconnect:
            self.orders.clear()
        self.connected = True

    def disconnect(self) -> None:
        self.connected = False

    def is_connected(self) -> bool:
        return self.connected

    def managed_accounts(self) -> list[str]:
        self._need()
        return list(self.accounts)

    def pump(self) -> None:
        self._need()
        for ref in list(self._cancelling):
            self._cancelling[ref] -= 1
            if self._cancelling[ref] <= 0:
                del self._cancelling[ref]
                self._confirm_cancel(self.orders[ref])

    @staticmethod
    def _confirm_cancel(order: _Order) -> None:
        if not order.status.is_terminal:  # pudo ejecutarse antes de que llegara la cancelación
            order.status = OrderStatus.CANCELLED
            order.message = "cancelada por el usuario"

    def refresh(self) -> None:
        self._need()

    def request_past_executions(self, days: int) -> None:
        self._need()
        if self.keeps_past:
            self.execs, self.past = [*self.past, *self.execs], []

    def place_order(self, request: OrderRequest) -> int:
        self._need()
        if self.place_error is not None:
            err, self.place_error = self.place_error, None
            raise err
        self._next_id += 1
        self.orders[request.order_ref] = _Order(request, self._next_id)
        self.placed.append(request)
        if self.drop_on_place:
            self.drop_on_place = False
            self.connected = False
            raise ConnectionError("socket cerrado")
        return self._next_id

    def cancel_order(self, order_ref: str) -> None:
        self._need()
        order = self.orders.get(order_ref)
        if order is None or order.status.is_terminal:
            raise BrokerError(f"{order_ref} no está viva")
        self.cancel_requests.append(order_ref)
        if self.confirm_cancels and self.cancel_after_pumps > 0:
            self._cancelling[order_ref] = self.cancel_after_pumps
        elif self.confirm_cancels:
            self._confirm_cancel(order)

    def order_updates(self) -> Sequence[OrderUpdate]:
        self._need()
        return [
            OrderUpdate(ref, o.order_id, o.status, o.filled, o.request.quantity - o.filled, o.message)
            for ref, o in self.orders.items()
        ]

    def executions(self) -> Sequence[ExecutionReport]:
        self._need()
        return list(self.execs)

    def positions(self, account: str) -> Sequence[BrokerPosition]:
        self._need()
        return [p for p in self.broker_positions.values() if p.account == account]

    def market_price(self, contract: ContractSpec) -> float | None:
        self._need()
        return self.prices.get(contract.key)

    def price_source(self, contract: ContractSpec) -> str | None:
        return self.price_sources.get(contract.key)

    def min_tick(self, contract: ContractSpec) -> float:
        return self.ticks.get(contract.key, 0.01)

    # --- Control desde el test ---

    def _need(self) -> None:
        if not self.connected:
            raise BrokerConnectionError("no conectado")

    def last_ref(self) -> str:
        return self.placed[-1].order_ref

    def execute(
        self,
        ref: str,
        quantity: float | None = None,
        price: float = 100.0,
        *,
        commission: float | None = 1.0,
        at: datetime | None = None,
        exec_id: str | None = None,
        commission_currency: str = "USD",
    ) -> ExecutionReport:
        """Ejecuta (total o parcialmente) una orden viva y mueve la posición de IBKR."""
        order = self.orders[ref]
        req = order.request
        qty = req.quantity - order.filled if quantity is None else quantity
        self._exec_seq += 1
        report = ExecutionReport(
            exec_id=exec_id or f"0000e0d5.{self._exec_seq:08x}.01.01",
            order_id=order.order_id,
            order_ref=ref,
            account=req.account,
            contract=req.contract,
            side=req.action,
            shares=qty,
            price=price,
            time=at or T0 + timedelta(minutes=1),
            commission=commission,
            commission_currency=commission_currency if commission is not None else "",
            cumulative=order.filled + qty,
        )
        self.execs.append(report)
        order.filled += qty
        if order.filled >= req.quantity - 1e-12:
            order.status = OrderStatus.FILLED
        signed = qty if req.action is OrderAction.BUY else -qty
        self._move_position(req.account, req.contract, signed, price)
        return report

    def set_commission(self, exec_id: str, commission: float, currency: str = "USD") -> None:
        """Llega el informe de comisión de una ejecución ya conocida."""
        self.execs = [
            replace(e, commission=commission, commission_currency=currency) if e.exec_id == exec_id else e
            for e in self.execs
        ]

    def finish(self, ref: str, status: OrderStatus, message: str = "") -> None:
        self.orders[ref].status = status
        self.orders[ref].message = message

    def midnight(self) -> None:
        """Cambia el día: IBKR deja de repetir las ejecuciones y las órdenes terminadas del anterior."""
        self.past, self.execs = [*self.past, *self.execs], []
        self.orders = {ref: o for ref, o in self.orders.items() if not o.status.is_terminal}
        self._cancelling = {ref: n for ref, n in self._cancelling.items() if ref in self.orders}

    def manual_trade(self, contract: ContractSpec, quantity: float, price: float, account: str = ACCOUNT) -> None:
        """Alguien opera a mano en TWS: cambia la posición de IBKR sin orden nuestra."""
        self._move_position(account, contract, quantity, price)

    def _move_position(self, account: str, contract: ContractSpec, signed: float, price: float) -> None:
        old = self.broker_positions.get(contract.key)
        qty = (0.0 if old is None else old.quantity) + signed
        if abs(qty) < 1e-12:
            self.broker_positions.pop(contract.key, None)
        else:
            avg = price if old is None else old.avg_cost
            self.broker_positions[contract.key] = BrokerPosition(account, contract, qty, avg)


def surface_account(client: FakeIbkrClient | None = None) -> FakeIbkrClient:
    """La cuenta de la Surface: 1.000 NVDA que ya estaban y no son del bot (``ignore_symbols=IGNORED``)."""
    client = client or FakeIbkrClient()
    client.manual_trade(ContractSpec(SecType.STOCK, NVDA.symbol, "USD", "SMART"), 1000, 180.0)
    return client


def make_settings(tmp: Path | None = None, **overrides: object) -> IbkrSettings:
    ledger = None if tmp is None else tmp / "ledger.json"
    # Los tests de las demás piezas cuentan las órdenes que salen: sin el stop del broker (los de stop lo encienden).
    base = IbkrSettings(
        reconnect_attempts=3,
        reconnect_backoff_s=2.0,
        commission_timeout_s=60.0,
        ledger_path=ledger,
        protective_stops=False,
    )
    return replace(base, **overrides)  # type: ignore[arg-type]


def make_broker(
    client: FakeIbkrClient | None = None,
    *,
    tmp: Path | None = None,
    cash: float = 10_000.0,
    costs: FakeCosts | None = None,
    sleeps: list[float] | None = None,
    configure: bool = True,
    quantity_rules: QuantityRules | None = None,
    universe: Sequence[Instrument] = (),
    **overrides: object,
) -> tuple[IbkrBroker, FakeIbkrClient]:
    client = client or FakeIbkrClient()
    sleep_log = sleeps if sleeps is not None else []
    broker = IbkrBroker(
        client,
        costs or FakeCosts(),
        make_settings(tmp, **overrides),
        initial_cash=cash,
        sleep=sleep_log.append,
        quantity_rules=quantity_rules,
        universe=universe,
    )
    if configure:
        broker.configure(allocated_capital=10_000.0, kill_switch_active=False)
    return broker, client


def verdict(
    instrument: Instrument = SPY,
    direction: Direction = Direction.LONG,
    quantity: float = 10,
    decision: RiskDecision = RiskDecision.APPROVE,
    at: datetime = T0,
    stop_distance: float = 0.05,
    stop_kind: StopKind = StopKind.FIXED,
) -> RiskVerdict:
    proposal = TradeProposal(
        instrument=instrument,
        created_at=at,
        direction=direction,
        probability=0.6,
        proposed_fraction=0.005,
        stop_distance=stop_distance,
        contributing_signals=(),
        reason="test",
        stop_kind=stop_kind,
    )
    qty = 0.0 if decision is RiskDecision.BLOCK else quantity
    return RiskVerdict(proposal, decision, qty, ("test",), 1.0)
