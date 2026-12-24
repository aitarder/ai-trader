"""Frontera con IBKR: tipos neutros y el ``Protocol`` del cliente que usa ``IbkrBroker``.

``IbkrBroker`` no importa ninguna librería de IBKR: habla con un ``IbkrClient``. En real lo implementa
``execution.ib_async_client.IbAsyncClient`` (TWS/Gateway); en los tests, un cliente falso en memoria.
Así toda la lógica delicada (duplicados, reconciliación, reconexión, comisiones) se prueba sin conexión.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from core.contracts import AssetClass, Instrument


class BrokerError(RuntimeError):
    """Error base de ``execution/``."""


class BrokerConnectionError(BrokerError):
    """No hay conexión con TWS/Gateway y no se ha podido recuperar."""


class UnsupportedInstrumentError(BrokerError):
    """El activo no se puede operar con este broker (índices, futuros, otra divisa base...)."""


class LiveTradingRefusedError(BrokerError):
    """Se intentó conectar a un puerto o una cuenta de dinero REAL: S4 solo opera en paper."""


class SecType(StrEnum):
    """Tipos de contrato de IBKR que usamos."""

    STOCK = "STK"
    CRYPTO = "CRYPTO"


@dataclass(frozen=True, slots=True)
class ContractSpec:
    """Contrato de IBKR en forma neutra. ``key`` identifica el activo para casar posiciones y ejecuciones."""

    sec_type: SecType
    symbol: str
    currency: str
    exchange: str

    @property
    def key(self) -> str:
        return f"{self.sec_type.value}:{self.symbol}:{self.currency}"


class OrderAction(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


@dataclass(frozen=True, slots=True)
class OrderRequest:
    """Orden que se envía a IBKR. ``order_ref`` es nuestro identificador único (viaja en cada ejecución)."""

    order_ref: str
    account: str
    contract: ContractSpec
    action: OrderAction
    quantity: float
    order_type: str  # "MKT", "LMT", "MOC", "LOC", "STP", "STP LMT" o "TRAIL"
    tif: str  # "DAY", "IOC", "GTC"...
    limit_price: float | None = None
    stop_price: float | None = None  # precio de disparo de "STP" y "STP LMT" (``auxPrice`` en IBKR)
    trailing_percent: float | None = None  # "TRAIL": distancia al mejor precio en % (p. ej. 5.0 = 5 %)
    trail_stop_price: float | None = None  # "TRAIL": nivel inicial del stop (``trailStopPrice``), p. ej. la entrada

    def __post_init__(self) -> None:
        if not self.quantity > 0:
            raise ValueError("la cantidad de una orden debe ser positiva")
        if self.order_type in ("LMT", "LOC", "STP LMT") and (self.limit_price is None or not self.limit_price > 0):
            raise ValueError(f"una orden {self.order_type} necesita precio límite positivo")
        if self.order_type in ("STP", "STP LMT") and (self.stop_price is None or not self.stop_price > 0):
            raise ValueError(f"una orden {self.order_type} necesita precio de stop positivo")
        if self.order_type == "TRAIL" and (self.trailing_percent is None or not 0 < self.trailing_percent < 100):
            raise ValueError("una orden TRAIL necesita un porcentaje entre 0 y 100")
        if self.trail_stop_price is not None and not self.trail_stop_price > 0:
            raise ValueError("trail_stop_price debe ser positivo")


class OrderStatus(StrEnum):
    """Estados normalizados de una orden."""

    SENDING = "sending"  # registrada en el libro, aún sin confirmación de IBKR
    SUBMITTED = "submitted"  # viva en IBKR (incluye PreSubmitted / PendingSubmit)
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"  # rechazada o inactiva
    LOST = "lost"  # no aparece en IBKR tras reconectar: se da por no enviada

    @property
    def is_terminal(self) -> bool:
        return self in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED, OrderStatus.LOST)


_IB_STATUS = {
    "PendingSubmit": OrderStatus.SUBMITTED,
    "ApiPending": OrderStatus.SUBMITTED,
    "PreSubmitted": OrderStatus.SUBMITTED,
    "Submitted": OrderStatus.SUBMITTED,
    "PendingCancel": OrderStatus.SUBMITTED,  # sigue viva hasta que IBKR confirme la cancelación
    "ApiUpdate": OrderStatus.SUBMITTED,
    "Filled": OrderStatus.FILLED,
    "Cancelled": OrderStatus.CANCELLED,
    "ApiCancelled": OrderStatus.CANCELLED,
    "Inactive": OrderStatus.REJECTED,
}


def normalize_ib_status(status: str) -> OrderStatus:
    """Traduce el estado de IBKR. Un estado desconocido se trata como vivo (lo más prudente: no reenviar)."""
    return _IB_STATUS.get(status, OrderStatus.SUBMITTED)


@dataclass(frozen=True, slots=True)
class OrderUpdate:
    """Estado de una orden según IBKR."""

    order_ref: str
    order_id: int
    status: OrderStatus
    filled: float
    remaining: float
    message: str = ""  # motivo de rechazo/cancelación si IBKR lo da


@dataclass(frozen=True, slots=True)
class ExecutionReport:
    """Una ejecución (total o parcial). ``commission`` es None hasta que llega el informe de comisión."""

    exec_id: str
    order_id: int
    order_ref: str
    account: str
    contract: ContractSpec
    side: OrderAction
    shares: float  # siempre positiva; el signo lo da ``side``
    price: float
    time: datetime
    commission: float | None = None
    commission_currency: str = ""
    cumulative: float = 0.0  # lo que llevaba ejecutado la orden, contando esta


@dataclass(frozen=True, slots=True)
class BrokerPosition:
    """Posición según IBKR. ``quantity`` con signo (negativa = corta)."""

    account: str
    contract: ContractSpec
    quantity: float
    avg_cost: float


class IbkrClient(Protocol):
    """Lo mínimo que ``IbkrBroker`` necesita de TWS/Gateway. Todas las llamadas son síncronas."""

    def connect(self, host: str, port: int, client_id: int, timeout: float) -> None:
        """Conecta y deja sincronizado el estado inicial (órdenes, posiciones, ejecuciones del día)."""
        ...

    def disconnect(self) -> None: ...

    def is_connected(self) -> bool: ...

    def managed_accounts(self) -> list[str]: ...

    def pump(self) -> None:
        """Procesa los mensajes pendientes de IBKR (estados, ejecuciones, comisiones, posiciones)."""
        ...

    def place_order(self, request: OrderRequest) -> int:
        """Envía la orden y devuelve el ``orderId`` de IBKR."""
        ...

    def cancel_order(self, order_ref: str) -> None:
        """Pide a IBKR cancelar la orden (asíncrono: la confirmación llega como ``OrderUpdate``)."""
        ...

    def order_updates(self) -> Sequence[OrderUpdate]:
        """Estado de todas las órdenes conocidas en esta sesión (abiertas y terminadas)."""
        ...

    def executions(self) -> Sequence[ExecutionReport]:
        """Todas las ejecuciones conocidas en esta sesión (puede repetir ejecuciones ya vistas)."""
        ...

    def refresh(self) -> None:
        """Vuelve a pedir a IBKR órdenes abiertas/terminadas y ejecuciones (tras reconectar). Solo da las de hoy."""
        ...

    def request_past_executions(self, days: int) -> None:
        """Pide también las ejecuciones de los últimos ``days`` días (máximo 7); si IBKR las da, salen en
        ``executions``. IB Gateway puede no darlas: su documentación solo promete las de hoy."""
        ...

    def positions(self, account: str) -> Sequence[BrokerPosition]: ...

    def market_price(self, contract: ContractSpec) -> float | None:
        """Último precio conocido (None si IBKR no lo da)."""
        ...

    def price_source(self, contract: ContractSpec) -> str | None:
        """De dónde salió el último ``market_price`` del contrato (``ibkr_vivo``, ``coinbase``...), o None."""
        ...

    def min_tick(self, contract: ContractSpec) -> float:
        """Tick mínimo de precio del contrato."""
        ...


# --- Activo propio ↔ contrato IBKR -------------------------------------------------------------------------------


def _split_pair(symbol: str) -> tuple[str, str | None]:
    for sep in ("/", "-", ".", "_"):
        if sep in symbol:
            base, quote = symbol.split(sep, 1)
            return base.upper(), quote.upper()
    return symbol.upper(), None


def instrument_to_contract(instrument: Instrument, *, base_currency: str, crypto_exchange: str) -> ContractSpec:
    """Contrato IBKR de un activo. Lanza ``UnsupportedInstrumentError`` si no se puede operar aquí.

    - Acciones y ETF: ``STK`` en ``SMART`` (el enrutado inteligente de IBKR).
    - Cripto: ``CRYPTO`` en PAXOS/ZEROHASH, solo contra la divisa base (``BTC/USD``, ``BTC-USD`` o ``BTC``).
    - Índices y futuros: no (los índices se operan vía ETF; futuros necesitan vencimiento y multiplicador).
    - Forex: no en v1. IBKR guarda el forex como saldos de caja, no como posiciones, y la reconciliación de
      posiciones no lo vería: mejor rechazarlo que operar a ciegas.
    - Solo activos cotizados en ``base_currency``: el libro lleva una sola divisa y mezclar daría un equity falso.
    """
    ac = instrument.asset_class
    currency = instrument.currency.upper()
    if ac in (AssetClass.STOCK, AssetClass.ETF):
        if currency != base_currency:
            raise UnsupportedInstrumentError(f"{instrument.symbol}: solo se opera en {base_currency}, no {currency}")
        return ContractSpec(SecType.STOCK, instrument.symbol.upper(), currency, "SMART")
    if ac is AssetClass.CRYPTO:
        base, quote = _split_pair(instrument.symbol)
        quote = quote or currency
        if quote != base_currency or currency != base_currency:
            raise UnsupportedInstrumentError(
                f"{instrument.symbol}: IBKR solo opera cripto contra {base_currency} (no {quote}/{currency})"
            )
        return ContractSpec(SecType.CRYPTO, base, base_currency, crypto_exchange)
    raise UnsupportedInstrumentError(f"{instrument.symbol}: la clase {ac.value} no se opera en IBKR paper (v1)")


def contract_to_instrument(contract: ContractSpec) -> Instrument:
    """Activo propio para un contrato de IBKR que no conocemos (p. ej. una posición abierta a mano).

    ``STK`` se toma como acción: IBKR no distingue acción de ETF.
    """
    if contract.sec_type is SecType.CRYPTO:
        return Instrument(f"{contract.symbol}/{contract.currency}", AssetClass.CRYPTO, contract.currency)
    return Instrument(contract.symbol, AssetClass.STOCK, contract.currency)
