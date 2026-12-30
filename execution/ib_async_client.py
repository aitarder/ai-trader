"""Cliente real de IBKR sobre ``ib_async`` (sucesor mantenido de ``ib_insync``).

Instalar con ``pip install -e ".[ibkr]"``. Se importa en tiempo de ejecución para que el resto del proyecto (y
la CI) no dependa de la librería. Todo lo que viene de IBKR se convierte aquí a los tipos neutros de
``execution.ibkr_client``; la lógica (duplicados, reconciliación, comisiones) vive en ``IbkrBroker`` y está
probada con un cliente falso. Este archivo es fino a propósito: solo traduce.

Uso:

    client = IbAsyncClient()
    broker = IbkrBroker(client, CostModel(...), universe=universo_del_motor)
    broker.connect(datetime.now(UTC))
"""

from __future__ import annotations

import asyncio
import importlib
import math
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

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
    normalize_ib_status,
)
from execution.live_quotes import RawTick
from execution.public_prices import PublicCryptoPrices

_UNSET = 1e300  # IBKR usa Double.MAX_VALUE como "sin valor"
_DELAYED_FROZEN = 4  # tipo de datos de mercado: en vivo si hay suscripción; si no, diferido
# Espera máxima de cada petición (``IB.RequestTimeout``; de fábrica, 0 = para siempre). Al despertar de una suspensión,
# el Gateway puede aceptar la conexión y no contestar a nada más: sin límite, el motor se queda ahí, sin error y sin
# dar pasos, hasta que lo corta el vigilante a los 20 min. Al escáner le pasó el 30-12-2026.
_REQUEST_TIMEOUT_S = 30.0
_HISTORY_TIMEOUT_S = 10.0  # respaldo con el histórico: no bloquear el paso si IBKR no contesta
_NEWS_TIMEOUT_S = 10.0  # noticias (solo lectura): tampoco deben bloquear el paso
# IB Gateway ha recuperado su conexión con IBKR: «data lost» (olvida lo que se le había pedido) y «data maintained».
_DATA_LOST, _DATA_MAINTAINED = 1101, 1102
_PAST_EXECUTIONS_TIMEOUT_S = 10.0  # ejecuciones de otros días: puede que esta versión de IB Gateway no conteste
_ORDER_CANCELLED = 202  # «Order Canceled - reason:», con el motivo solo si no la ha cancelado una persona

# Fuente del último precio de cada contrato (se apunta en el diario). ``Ticker.marketDataType`` de IBKR:
# 1 en vivo, 2 congelado (último en vivo con el mercado cerrado), 3 diferido, 4 diferido congelado.
SOURCE_PORTFOLIO = "ibkr_cartera"
SOURCE_HISTORY = "ibkr_ultimo_cierre"
_IB_DATA_TYPES = {1: "ibkr_vivo", 2: "ibkr_congelado", 3: "ibkr_diferido", 4: "ibkr_diferido_congelado"}


def _error_text(entry: Any) -> str:
    """Mensaje de IBKR sin la ficha del contrato que ib_async le añade detrás."""
    return str(entry.message).split(", contract: ", 1)[0]


def _refused(log: Sequence[Any]) -> bool:
    """¿Acabó la orden porque IBKR no la quiso? ib_async deja en «Cancelled» tanto la que alguien cancela como la que
    IBKR no acepta (201 y demás errores) o retira por su cuenta (202 con un motivo)."""
    if any(entry.status == "PendingCancel" for entry in log):
        return False  # se pidió cancelarla
    return any(
        entry.status == "Cancelled"
        and entry.errorCode
        and (entry.errorCode != _ORDER_CANCELLED or _error_text(entry).partition("reason:")[2].strip() != "")
        for entry in log
    )


def _num(value: object) -> float | None:
    """Decimal/float/None de IBKR → float, o None si no hay valor real."""
    if value is None or isinstance(value, bool):
        return None
    try:
        out = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out) or abs(out) >= _UNSET:
        return None
    return out


def _utc(value: object) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    raise BrokerError(f"hora de ejecución inválida: {value!r}")


def _news_time(value: object) -> datetime:
    """Hora de un titular de IBKR (llega en UTC, con o sin zona)."""
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return datetime.strptime(str(value)[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)


class IbAsyncClient:
    """Implementa ``execution.ibkr_client.IbkrClient`` con ``ib_async`` (modo síncrono)."""

    def __init__(self, public_prices: PublicCryptoPrices | None = None) -> None:
        """``public_prices``: si se da, la cripto se valora primero con el precio en vivo gratis de Coinbase/Kraken
        (IBKR no da datos a la paper mientras la cuenta real tenga otra sesión abierta)."""
        try:
            self._lib: Any = importlib.import_module("ib_async")
        except ImportError as exc:  # pragma: no cover - depende del entorno
            raise BrokerError('falta ib_async: pip install -e ".[ibkr]"') from exc
        self._ib: Any = self._lib.IB()
        self._contracts: dict[str, Any] = {}
        self._min_ticks: dict[str, float] = {}
        self._public = public_prices
        self._sources: dict[str, str] = {}
        self._streams: dict[str, Any] = {}
        self._restored = False  # IB Gateway ha estado sin conexión con IBKR y ya la tiene
        self._ib.errorEvent += self._on_message

    # --- Conexión -----------------------------------------------------------------------------------------

    def connect(self, host: str, port: int, client_id: int, timeout: float) -> None:
        self._ib.RequestTimeout = 0  # aquí ya hay un límite por fase (``timeout``); el general cortaría una lenta
        try:
            self._ib.connect(host, port, clientId=client_id, timeout=timeout, readonly=False)
        except Exception as exc:
            raise BrokerConnectionError(f"no se pudo conectar a {host}:{port}: {exc}") from exc
        self._ib.RequestTimeout = _REQUEST_TIMEOUT_S
        self._ib.reqMarketDataType(_DELAYED_FROZEN)
        self._streams.clear()  # las líneas de la conexión anterior ya no existen: hay que volver a abrirlas
        self._restored = False  # al conectar se pide todo

    def disconnect(self) -> None:
        self._ib.disconnect()

    def is_connected(self) -> bool:
        return bool(self._ib.isConnected())

    def managed_accounts(self) -> list[str]:
        return [str(a) for a in self._ib.managedAccounts()]

    def pump(self) -> None:
        self._ib.sleep(0)
        if self._restored:
            # Lo que se ejecutó durante el corte puede no llegar solo, y tras un «data lost» IBKR deja de avisar de las
            # posiciones: con las de antes, la siguiente operación parecería un descuadre y pararía las entradas.
            self.refresh()
            self._restored = False

    def _on_message(self, _req_id: int, code: int, _text: str, _contract: Any) -> None:
        """Avisos de IB Gateway. Aquí solo se apuntan: preguntarle algo desde su propio aviso lo bloquearía."""
        if code == _DATA_LOST:
            self._streams.clear()  # las líneas de precio hay que volver a abrirlas
        if code in (_DATA_LOST, _DATA_MAINTAINED):
            self._restored = True

    def refresh(self) -> None:
        try:
            self._ib.reqAllOpenOrders()
            self._ib.reqCompletedOrders(True)
            self._ib.reqExecutions()
            self._ib.reqPositions()
        except TimeoutError as exc:
            self.disconnect()  # conectado pero mudo: que el siguiente paso abra una conexión nueva
            raise BrokerConnectionError(f"IBKR no contesta en {_REQUEST_TIMEOUT_S:.0f} s") from exc

    def request_past_executions(self, days: int) -> None:
        try:
            wanted = self._lib.ExecutionFilter(lastNDays=days)
        except TypeError:  # ib_async anterior a la 3.0
            raise BrokerError("esta versión de ib_async no sabe pedir ejecuciones de otros días") from None
        self._lib.util.run(asyncio.wait_for(self._ib.reqExecutionsAsync(wanted), _PAST_EXECUTIONS_TIMEOUT_S))

    # --- Órdenes ------------------------------------------------------------------------------------------

    def place_order(self, request: OrderRequest) -> int:
        contract = self._qualified(request.contract)
        order = self._lib.Order(
            action=request.action.value,
            totalQuantity=request.quantity,
            orderType=request.order_type,
            tif=request.tif,
            account=request.account,
            orderRef=request.order_ref,
            transmit=True,
        )
        if request.limit_price is not None:
            order.lmtPrice = request.limit_price
        if request.stop_price is not None:
            order.auxPrice = request.stop_price  # precio de disparo de STP y STP LMT
        if request.trailing_percent is not None:
            order.trailingPercent = request.trailing_percent
        if request.trail_stop_price is not None:
            order.trailStopPrice = request.trail_stop_price  # nivel inicial del TRAIL (decisión #50: la entrada)
        trade = self._ib.placeOrder(contract, order)
        self._ib.sleep(0)
        return int(trade.order.orderId)

    def cancel_order(self, order_ref: str) -> None:
        for trade in self._ib.openTrades():
            if str(trade.order.orderRef or "") == order_ref:
                self._ib.cancelOrder(trade.order)
                self._ib.sleep(0)
                return
        raise BrokerError(f"no hay orden abierta con orderRef {order_ref}")

    def order_updates(self) -> Sequence[OrderUpdate]:
        out: list[OrderUpdate] = []
        for trade in self._ib.trades():
            ref = str(trade.order.orderRef or "")
            if not ref:
                continue
            status = normalize_ib_status(str(trade.orderStatus.status))
            if status is OrderStatus.CANCELLED and _refused(trade.log):
                status = OrderStatus.REJECTED
            message = ""
            if status in (OrderStatus.REJECTED, OrderStatus.CANCELLED):
                errors = [_error_text(e) for e in trade.log if getattr(e, "errorCode", 0) or e.message]
                message = errors[-1] if errors else ""
            out.append(
                OrderUpdate(
                    order_ref=ref,
                    order_id=int(trade.order.orderId),
                    status=status,
                    filled=_num(trade.orderStatus.filled) or 0.0,
                    remaining=_num(trade.orderStatus.remaining) or 0.0,
                    message=message,
                )
            )
        return out

    def executions(self) -> Sequence[ExecutionReport]:
        out: list[ExecutionReport] = []
        for fill in self._ib.fills():
            spec = self._spec(fill.contract)
            if spec is None:
                continue
            ex = fill.execution
            report = fill.commissionReport
            commission_raw = getattr(report, "commissionAndFees", None)
            if commission_raw is None:
                commission_raw = getattr(report, "commission", None)
            commission = _num(commission_raw) if str(getattr(report, "execId", "")) else None
            shares = _num(ex.shares) or 0.0
            price = _num(ex.price) or 0.0
            out.append(
                ExecutionReport(
                    exec_id=str(ex.execId),
                    order_id=int(ex.orderId),
                    order_ref=str(ex.orderRef or ""),
                    account=str(ex.acctNumber),
                    contract=spec,
                    side=OrderAction.BUY if str(ex.side).upper() in ("BOT", "BUY") else OrderAction.SELL,
                    shares=abs(shares),
                    price=price,
                    time=_utc(ex.time),
                    commission=commission,
                    commission_currency=str(getattr(report, "currency", "") or ""),
                    cumulative=_num(ex.cumQty) or 0.0,
                )
            )
        return out

    # --- Cuenta y precios ---------------------------------------------------------------------------------

    def positions(self, account: str) -> Sequence[BrokerPosition]:
        out: list[BrokerPosition] = []
        for pos in self._ib.positions(account):
            spec = self._spec(pos.contract)
            if spec is None:
                continue  # opciones, futuros...: el sistema no los opera
            out.append(BrokerPosition(str(pos.account), spec, _num(pos.position) or 0.0, _num(pos.avgCost) or 0.0))
        return out

    def market_price(self, contract: ContractSpec) -> float | None:
        price, source = self._find_price(contract)
        if source is not None:
            self._sources[contract.key] = source
        return price

    def price_source(self, contract: ContractSpec) -> str | None:
        return self._sources.get(contract.key)

    def _find_price(self, contract: ContractSpec) -> tuple[float | None, str | None]:
        """Precio y fuente. Cripto: API pública en vivo (si está activada) → IBKR. Bolsa: IBKR.

        En IBKR (``reqMarketDataType(4)``): en vivo si la cuenta tiene datos (p. ej. las cotizaciones gratuitas no
        consolidadas de EE. UU. de IBKR Pro, compartidas con la paper), si no diferido y, si tampoco, último cierre."""
        if contract.sec_type is SecType.CRYPTO and self._public is not None:
            quote = self._public.quote(contract.symbol, contract.currency)
            if quote is not None:
                return quote.price, quote.source
        for item in self._ib.portfolio():
            spec = self._spec(item.contract)
            if spec is not None and spec.key == contract.key:
                price = _num(item.marketPrice)
                if price is not None and price > 0:
                    return price, SOURCE_PORTFOLIO
        qualified = self._qualified(contract)
        price, source = self._snapshot_price(qualified)
        if price is not None:
            return price, source
        # Sin precio en vivo ni diferido (p. ej. error 10197: la misma usuaria tiene una sesión real abierta en
        # otro sitio y IBKR no da datos a la paper): último cierre del histórico.
        price = self._historical_close(qualified, contract.sec_type)
        return price, (SOURCE_HISTORY if price is not None else None)

    def _snapshot_price(self, qualified: Any) -> tuple[float | None, str]:
        try:
            tickers = self._ib.reqTickers(qualified)
        except Exception:
            return None, ""
        if not tickers:
            return None, ""
        ticker = tickers[0]
        data_type = getattr(ticker, "marketDataType", None)
        source = _IB_DATA_TYPES.get(data_type, "ibkr") if isinstance(data_type, int) else "ibkr"
        for candidate in (ticker.marketPrice(), getattr(ticker, "close", None)):
            price = _num(candidate)
            if price is not None and price > 0:
                return price, source
        return None, ""

    def _historical_close(self, qualified: Any, sec_type: SecType) -> float | None:
        kinds = ("AGGTRADES", "MIDPOINT") if sec_type is SecType.CRYPTO else ("TRADES", "MIDPOINT")
        for what in kinds:
            try:
                bars = self._ib.reqHistoricalData(
                    qualified,
                    endDateTime="",
                    durationStr="5 D",
                    barSizeSetting="1 day",
                    whatToShow=what,
                    useRTH=False,
                    timeout=_HISTORY_TIMEOUT_S,
                )
            except Exception:
                continue
            for bar in reversed(list(bars or [])):
                price = _num(getattr(bar, "close", None))
                if price is not None and price > 0:
                    return price
        return None

    # --- Precios en directo (S34): una línea de datos por activo, sin cripto ---------------------------------

    def subscribe_quote(self, contract: ContractSpec) -> None:
        if contract.key in self._streams:
            return
        self._streams[contract.key] = self._ib.reqMktData(self._qualified(contract), "", False, False)

    def unsubscribe_quote(self, contract: ContractSpec) -> None:
        ticker = self._streams.pop(contract.key, None)
        if ticker is not None:
            self._ib.cancelMktData(ticker.contract)

    def read_tick(self, contract: ContractSpec) -> RawTick | None:
        ticker = self._streams.get(contract.key)
        if ticker is None:
            return None
        self._ib.sleep(0)  # procesa los ticks pendientes
        data_type = getattr(ticker, "marketDataType", None)
        source = _IB_DATA_TYPES.get(data_type, "ibkr") if isinstance(data_type, int) else "ibkr"
        return RawTick(_num(ticker.marketPrice()), _num(getattr(ticker, "volume", None)), source)

    def min_tick(self, contract: ContractSpec) -> float:
        if contract.key not in self._min_ticks:
            details = self._ib.reqContractDetails(self._qualified(contract))
            if not details:
                raise BrokerError(f"IBKR no conoce {contract.key}")
            tick = _num(details[0].minTick)
            if tick is None or tick <= 0:
                raise BrokerError(f"tick mínimo inválido para {contract.key}")
            self._min_ticks[contract.key] = tick
        return self._min_ticks[contract.key]

    # --- Noticias gratis (solo lectura, misma conexión: sin clientId nuevo ni «Error 326») -------------------

    def news_providers(self) -> list[str]:
        """Códigos de los proveedores de noticias que ve la cuenta (p. ej. ``BRFUPDN``, ``BRFG``, ``DJNL``)."""
        rows = self._lib.util.run(asyncio.wait_for(self._ib.reqNewsProvidersAsync(), _NEWS_TIMEOUT_S))
        return [str(p.code) for p in rows or []]

    def historical_news(
        self, contract: ContractSpec, provider_codes: Sequence[str], count: int
    ) -> list[tuple[datetime, str, str, str]]:
        """Últimos titulares de un activo: ``(hora UTC, proveedor, id del artículo, titular)``."""
        con_id = getattr(self._qualified(contract), "conId", 0)
        if not con_id:
            raise BrokerError(f"IBKR no da conId para {contract.key}")
        request = self._ib.reqHistoricalNewsAsync(con_id, "+".join(provider_codes), "", "", count)
        rows = self._lib.util.run(asyncio.wait_for(request, _NEWS_TIMEOUT_S))
        return [(_news_time(r.time), str(r.providerCode), str(r.articleId), str(r.headline)) for r in rows or []]

    # --- Contratos ----------------------------------------------------------------------------------------

    def _qualified(self, spec: ContractSpec) -> Any:
        """Contrato completo de IBKR. Las acciones van siempre por SMART: las posiciones y ejecuciones que devuelve IBKR
        traen la bolsa concreta (NASDAQ, ARCA...) y una orden enviada directa a ella se rechaza (error 10311)."""
        if spec.key not in self._contracts:
            if spec.sec_type is SecType.CRYPTO:
                contract = self._lib.Crypto(spec.symbol, spec.exchange, spec.currency)
            else:
                contract = self._lib.Stock(spec.symbol, "SMART", spec.currency)
            qualified = self._ib.qualifyContracts(contract)
            if not qualified or qualified[0] is None:
                raise BrokerError(f"IBKR no reconoce el contrato {spec.key} (¿símbolo ambiguo o inexistente?)")
            self._contracts[spec.key] = qualified[0]
        return self._contracts[spec.key]

    @staticmethod
    def _spec(contract: Any) -> ContractSpec | None:
        sec_type = str(getattr(contract, "secType", ""))
        if sec_type not in (SecType.STOCK.value, SecType.CRYPTO.value):
            return None
        exchange = str(getattr(contract, "exchange", "") or getattr(contract, "primaryExchange", "") or "")
        return ContractSpec(
            SecType(sec_type), str(contract.symbol).upper(), str(contract.currency).upper(), exchange or "SMART"
        )
