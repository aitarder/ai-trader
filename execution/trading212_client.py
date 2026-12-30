"""Cliente de la **demo** de Trading 212 para ``IbkrBroker`` (bloque S49).

Cumple el mismo ``Protocol`` que el cliente de IBKR (``execution.ibkr_client.IbkrClient``), así que el broker, su libro,
la reconciliación, los stops y el motor son exactamente los mismos. Aquí solo está lo que cambia:

- **Solo demo.** La dirección está fija en el código (``DEMO_URL``). Una clave de dinero real da error 401 en ella.
- **Sin identificador propio.** Trading 212 no deja marcar las órdenes: la relación ``order_ref`` → número de Trading 212
  se guarda en ``orders_path`` ANTES de enviar. Si la respuesta se pierde, la orden NO se repite: se da la conexión por
  caída y, al volver, se busca por activo, cantidad, tipo y hora.
- **Sin stop trailing.** Se imita con un stop fijo que se cancela y se repone más arriba cuando el precio sube
  (``TRAIL_STEP``). Solo se mueve cuando el motor da un paso; entre pasos queda puesto el último.
- **Ejecuciones de otros días:** sí las da (historial), al revés que IB Gateway.
- **Límites de peticiones:** por cuenta. Se respetan las cabeceras ``x-ratelimit-*`` y un mínimo entre consultas.
- Precios de ejecución y de posición en la moneda del activo; los costes llegan en la de la cuenta y se convierten con el
  propio cambio de la operación.

La red es inyectable (``http``) para los tests.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.files import read_text, write_text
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

log = logging.getLogger(__name__)

DEMO_URL = "https://demo.trading212.com/api/v0"
ACCOUNT_PREFIX = "T212DEMO"  # las cuentas de IBKR nunca empiezan así (ver ``execution.settings``)
KEY_ENV, SECRET_ENV = "TRADING212_API_KEY", "TRADING212_API_SECRET"

TRAIL_STEP = 0.005  # el stop se repone cuando toca subirlo al menos un 0,5 %
_POLL_S = 5.0  # Trading 212 deja mirar las órdenes vivas una vez cada 5 s
_POSITIONS_S = 1.5
_INSTRUMENTS_AGE = timedelta(hours=24)
_KEEP = timedelta(days=10)
_FIND_TRIES = 3  # veces que se busca una orden cuya respuesta se perdió antes de darla por no enviada
_GONE_CANCELLED = timedelta(seconds=60)  # cancelación pedida y ya no está ni viva ni en el historial
_GONE = timedelta(hours=1)
_CLOCK_SLACK = timedelta(seconds=60)  # reloj del ordenador frente al de Trading 212
_MAX_WAIT_S = 65.0

# método + ruta -> segundos mínimos entre peticiones, si la respuesta no trae cabeceras de límite
_MIN_INTERVAL = {
    "GET /equity/account/summary": 5.0,
    "GET /equity/orders": 5.0,
    "GET /equity/positions": 1.0,
    "GET /equity/history/orders": 3.0,
    "GET /equity/metadata/instruments": 50.0,
    "POST /equity/orders/limit": 2.0,
    "POST /equity/orders/stop": 2.0,
    "POST /equity/orders/stop_limit": 2.0,
    "POST /equity/orders/market": 1.2,
    "DELETE /equity/orders": 1.2,
}
_STATUS = {
    "FILLED": OrderStatus.FILLED,
    "CANCELLED": OrderStatus.CANCELLED,
    "REJECTED": OrderStatus.REJECTED,
}

# (método, url, cabeceras, cuerpo, timeout) -> (código, cabeceras en minúsculas, texto). ``OSError`` si no hay red.
Http = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, Mapping[str, str], str]]


def http_request(
    method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
) -> tuple[int, Mapping[str, str], str]:  # pragma: no cover - red real
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:  # noqa: S310 - dirección fija
            return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return int(exc.code), {k.lower(): v for k, v in exc.headers.items()}, exc.read().decode("utf-8", "replace")


def auth_headers(key: str, secret: str) -> dict[str, str]:
    token = base64.b64encode(f"{key.strip()}:{secret.strip()}".encode()).decode()
    return {"Authorization": f"Basic {token}", "Accept": "application/json", "User-Agent": "Mozilla/5.0"}


@dataclass(slots=True)
class _Order:
    """Una orden nuestra. Un trailing puede haber pasado por varias órdenes de Trading 212: ``ids``, la última la viva."""

    ref: str
    ticker: str
    symbol: str
    quantity: float  # con signo: negativa = venta
    kind: str  # market, limit, stop o stop_limit
    sent_at: str
    tif: str = "DAY"
    limit_price: float | None = None
    stop_price: float | None = None
    trail: float | None = None  # fracción (0,05 = 5 %)
    ids: list[int] = field(default_factory=list)
    unanswered: bool = True  # enviada (o a punto) y sin respuesta: no se sabe si existe
    status: str = OrderStatus.SUBMITTED.value
    filled: float = 0.0
    message: str = ""
    cancelling: bool = False  # la ha pedido el broker
    moving: bool = False  # se está cancelando para reponer el stop más arriba
    gone_since: str | None = None
    fills: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def terminal(self) -> bool:
        return OrderStatus(self.status).is_terminal


def _at(value: object) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise BrokerError(f"Trading 212: hora inválida {value!r}") from exc
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _num(value: object) -> float:
    try:
        out = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    return out if math.isfinite(out) else 0.0


def _norm(symbol: str) -> str:
    return symbol.strip().upper().replace("-", ".").replace("/", ".")


def _reason(status: int, text: str) -> str:
    """Motivo legible de un error, sin datos de la cuenta."""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        detail = str(data.get("detail") or data.get("clarification") or data.get("title") or "")
        kind = str(data.get("type") or data.get("code") or "").rsplit("/", 1)[-1]
        if detail or kind:
            return f"{status} {kind} {detail}".strip()[:200]
    if status == 401:
        return "401: la clave no vale (tiene que ser la de la demo, con su secreto)"
    if status == 403:
        return "403: a la clave le falta un permiso"
    return f"error {status}"


class Trading212Client:
    """Implementa ``IbkrClient`` contra la demo de Trading 212. Solo compra y vende acciones; sin cortos."""

    def __init__(
        self,
        key: str,
        secret: str,
        *,
        orders_path: Path | None = None,
        instruments_path: Path | None = None,
        http: Http = http_request,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 20.0,
    ) -> None:
        if not key.strip() or not secret.strip():
            raise ValueError(
                "falta la clave de la demo de Trading 212 (son dos: la clave y el secreto). Se pegan en la app"
            )
        self._headers = auth_headers(key, secret)
        self._http, self._clock, self._monotonic, self._sleep = http, clock, monotonic, sleep
        self._timeout = timeout
        self._orders_path, self._instruments_path = orders_path, instruments_path
        self._connected = False
        self._account = ""
        self._next: dict[str, float] = {}
        self._polled = -math.inf
        self._positions: list[dict[str, Any]] = []
        self._positions_at = -math.inf
        self._tickers: dict[str, str] = {}  # símbolo normalizado -> ticker de Trading 212
        self._symbols: dict[str, str] = {}  # ticker -> símbolo con el que opera el motor
        self._orders: dict[str, _Order] = {}
        self._load()

    # --- Red --------------------------------------------------------------------------------------------------

    def _call(self, method: str, path: str, *, body: dict[str, Any] | None = None, item: str = "") -> Any:
        """Una petición. ``BrokerError`` = Trading 212 dice que no (no se ha hecho nada). ``BrokerConnectionError`` = no
        se sabe: sin red, sin respuesta o fallo suyo."""
        endpoint = f"{method} {path.split('?', 1)[0]}"
        payload = None if body is None else json.dumps(body).encode()
        headers = self._headers if payload is None else {**self._headers, "Content-Type": "application/json"}
        for attempt in range(3):
            wait = self._next.get(endpoint, -math.inf) - self._monotonic()
            if wait > 0:
                self._sleep(min(wait, _MAX_WAIT_S))
            try:
                status, answer, text = self._http(method, DEMO_URL + path + item, headers, payload, self._timeout)
            except OSError as exc:
                self._connected = False
                raise BrokerConnectionError(f"Trading 212 no contesta: {exc}") from exc
            self._pace(endpoint, answer, status)
            if status == 429 and attempt < 2:  # rechazada por ir deprisa: no se ha hecho nada, se puede repetir
                continue
            break
        if 200 <= status < 300:
            try:
                return json.loads(text) if text.strip() else None
            except ValueError as exc:
                self._connected = False
                raise BrokerConnectionError("Trading 212 ha contestado algo que no se entiende") from exc
        if status == 408 or status >= 500:
            self._connected = False
            raise BrokerConnectionError(f"Trading 212 no responde bien ({_reason(status, text)})")
        raise BrokerError(f"Trading 212: {_reason(status, text)}")

    def _pace(self, endpoint: str, headers: Mapping[str, str], status: int) -> None:
        now = self._monotonic()
        remaining, reset = headers.get("x-ratelimit-remaining"), _num(headers.get("x-ratelimit-reset"))
        if remaining is not None and reset > 0:
            free = status != 429 and _num(remaining) >= 1
            self._next[endpoint] = now if free else now + max(0.5, reset - self._clock().timestamp() + 0.5)
        else:
            self._next[endpoint] = now + (max(5.0, _MIN_INTERVAL.get(endpoint, 1.0)) if status == 429 else 0.0)
            if status != 429:
                self._next[endpoint] = now + _MIN_INTERVAL.get(endpoint, 1.0)

    # --- Conexión ---------------------------------------------------------------------------------------------

    def connect(self, host: str, port: int, client_id: int, timeout: float) -> None:
        """``host``, ``port`` y ``client_id`` son de IBKR: aquí no se usan (la dirección es siempre la de la demo)."""
        summary = self._call("GET", "/equity/account/summary")
        if not isinstance(summary, dict) or not summary.get("id"):
            raise BrokerError("Trading 212 no dice qué cuenta es")
        self._account = f"{ACCOUNT_PREFIX}{summary['id']}"
        self._load_instruments()
        self._connected = True

    def disconnect(self) -> None:
        self._connected = False

    def is_connected(self) -> bool:
        return self._connected

    def managed_accounts(self) -> list[str]:
        return [self._account]

    def pump(self) -> None:
        if self._connected and self._monotonic() - self._polled >= _POLL_S:
            self._poll()

    def refresh(self) -> None:
        for attempt in range(_FIND_TRIES):
            self._poll()
            if not any(o.unanswered for o in self._orders.values()):
                break
            if attempt + 1 < _FIND_TRIES:
                self._sleep(_POLL_S)
        self._fetch_positions()

    def request_past_executions(self, days: int) -> None:
        """Nada más que pedir: el historial de las órdenes nuestras ya trae las de cualquier día."""
        self._poll()

    # --- Activos ----------------------------------------------------------------------------------------------

    def _load_instruments(self) -> None:
        """Lista de activos (unos 5 MB, una vez al día, guardada en disco)."""
        path = self._instruments_path
        saved: dict[str, Any] = {}
        if path is not None and path.exists():
            try:
                saved = json.loads(read_text(path))
                fresh = self._clock() - _at(saved["at"]) < _INSTRUMENTS_AGE
            except (OSError, ValueError, KeyError, TypeError, BrokerError):
                saved, fresh = {}, False
            if fresh or (self._tickers and saved):
                self._tickers = dict(saved["tickers"])
                if fresh:
                    return
        try:
            rows = self._call("GET", "/equity/metadata/instruments")
        except BrokerError as exc:
            if not saved:
                raise
            log.warning("lista de activos de Trading 212 sin poner al día: %s", exc)
            self._tickers = dict(saved["tickers"])
            return
        tickers: dict[str, str] = {}
        for row in rows if isinstance(rows, list) else []:
            ticker, short = str(row.get("ticker") or ""), _norm(str(row.get("shortName") or ""))
            if not ticker.endswith("_US_EQ") or row.get("currencyCode") != "USD" or row.get("type") != "STOCK":
                continue
            # El nombre corto manda: hay tickers antiguos (META sigue siendo FB_US_EQ). Si dos lo comparten, el exacto.
            if short and (short not in tickers or ticker == f"{short.replace('.', '_')}_US_EQ"):
                tickers[short] = ticker
        if not tickers:
            raise BrokerError("Trading 212 no ha dado la lista de acciones")
        self._tickers = tickers
        if path is not None:
            write_text(path, json.dumps({"at": self._clock().isoformat(), "tickers": tickers}))

    def _ticker(self, contract: ContractSpec) -> str:
        if contract.sec_type is not SecType.STOCK or contract.currency != "USD":
            raise BrokerError(f"{contract.symbol}: en Trading 212 solo se operan acciones de EE. UU.")
        ticker = self._tickers.get(_norm(contract.symbol))
        if ticker is None:
            raise BrokerError(f"{contract.symbol} no está en Trading 212")
        return ticker

    def _contract(self, ticker: str, currency: str = "USD") -> ContractSpec:
        symbol = self._symbols.get(ticker)
        if symbol is None:
            symbol = next((s for s, t in self._tickers.items() if t == ticker), ticker)
        return ContractSpec(SecType.STOCK, symbol.upper(), currency or "USD", "SMART")

    # --- Órdenes ----------------------------------------------------------------------------------------------

    def place_order(self, request: OrderRequest) -> int:
        ticker = self._ticker(request.contract)
        sign = 1 if request.action is OrderAction.BUY else -1
        held = sum(_num(p.get("quantity")) for p in self._current_positions() if self._ticker_of(p) == ticker)
        if sign < 0 and request.quantity > held + 1e-9:
            raise BrokerError(
                f"{request.contract.symbol}: vender {request.quantity:g} teniendo {held:g} sería un corto"
            )
        kinds = {"MKT": "market", "LMT": "limit", "STP": "stop", "STP LMT": "stop_limit", "TRAIL": "stop"}
        kind = kinds.get(request.order_type)
        if kind is None:
            raise BrokerError(f"Trading 212 no tiene órdenes {request.order_type}")
        order = _Order(
            ref=request.order_ref,
            ticker=ticker,
            symbol=request.contract.symbol,
            quantity=sign * request.quantity,
            kind=kind,
            sent_at=self._clock().isoformat(),
            tif="GOOD_TILL_CANCEL" if request.tif == "GTC" else "DAY",
            limit_price=request.limit_price,
            stop_price=request.stop_price,
        )
        if request.order_type == "TRAIL":
            assert request.trailing_percent is not None
            order.trail = request.trailing_percent / 100
            order.stop_price = request.trail_stop_price or self._trail_level(order)
            if order.stop_price is None:
                raise BrokerError(f"{request.contract.symbol}: sin precio para poner el stop")
        self._symbols[ticker] = request.contract.symbol.upper()
        self._orders[order.ref] = order
        self._send(order)
        return order.ids[-1]

    def _send(self, order: _Order) -> None:
        """Envía la orden (o el stop repuesto). Se guarda antes: si se cae a mitad, al volver se busca."""
        body: dict[str, Any] = {"ticker": order.ticker, "quantity": order.quantity}
        if order.kind == "market":
            body["extendedHours"] = False
        else:
            body["timeValidity"] = order.tif
        if order.kind in ("limit", "stop_limit"):
            body["limitPrice"] = order.limit_price
        if order.kind in ("stop", "stop_limit"):
            body["stopPrice"] = order.stop_price
        order.unanswered, order.moving, order.gone_since = True, False, None
        order.sent_at = self._clock().isoformat()
        self._save()
        try:
            answer = self._call("POST", f"/equity/orders/{order.kind}", body=body)
        except BrokerConnectionError:
            raise  # puede que exista: ``unanswered`` se resuelve al volver a conectar
        except BrokerError as exc:
            order.unanswered = False
            order.status, order.message = OrderStatus.REJECTED.value, str(exc)
            self._save()
            raise
        if not isinstance(answer, dict) or not answer.get("id"):
            self._connected = False
            raise BrokerConnectionError("Trading 212 no ha dado el número de la orden")
        order.ids.append(int(answer["id"]))
        order.unanswered = False
        self._polled = min(self._polled, self._monotonic() - _POLL_S + 1.0)  # una a mercado se ejecuta en un segundo
        self._save()

    def cancel_order(self, order_ref: str) -> None:
        order = self._orders.get(order_ref)
        if order is None or order.terminal or not order.ids:
            raise BrokerError(f"no hay orden viva {order_ref}")
        order.cancelling = True
        if not order.moving:  # si se estaba subiendo el stop, la cancelación ya está pedida: solo no se repone
            self._call("DELETE", "/equity/orders", item=f"/{order.ids[-1]}")
        self._polled = -math.inf
        self._save()

    def _trail_level(self, order: _Order) -> float | None:
        """Nivel que tocaría ahora, al céntimo y nunca más holgado."""
        price = next((_num(p.get("currentPrice")) for p in self._positions if self._ticker_of(p) == order.ticker), 0.0)
        if order.trail is None or price <= 0:
            return None
        return round(math.ceil(price * (1 - order.trail) * 100 - 1e-9) / 100, 2)

    def _raise_trailing(self) -> None:
        for order in self._orders.values():
            if order.trail is None or order.terminal or order.cancelling or order.moving or order.unanswered:
                continue
            level = self._trail_level(order)
            if level is None or order.stop_price is None or level < order.stop_price * (1 + TRAIL_STEP):
                continue
            try:
                self._call("DELETE", "/equity/orders", item=f"/{order.ids[-1]}")
            except BrokerConnectionError:
                raise
            except BrokerError as exc:  # p. ej. acaba de saltar: lo dirá el historial
                log.info("stop de %s sin mover: %s", order.symbol, exc)
                continue
            log.info("stop de %s: %g → %g", order.symbol, order.stop_price, level)
            order.stop_price, order.moving = level, True

    # --- Consultas --------------------------------------------------------------------------------------------

    def _poll(self) -> None:
        """Pone al día las órdenes vivas (y las que se quedaron sin respuesta) y sube los stops trailing."""
        self._polled = self._monotonic()
        live = [o for o in self._orders.values() if not o.terminal]
        if not live:
            return
        rows = self._call("GET", "/equity/orders")
        self._polled = self._monotonic()
        pending = {int(r["id"]): r for r in rows if isinstance(r, dict) and r.get("id")} if rows else {}
        history: dict[str, list[dict[str, Any]]] = {}

        def past(ticker: str) -> list[dict[str, Any]]:
            if ticker not in history:
                query = urllib.parse.urlencode({"limit": 50, "ticker": ticker})
                page = self._call("GET", f"/equity/history/orders?{query}")
                items = page.get("items") if isinstance(page, dict) else None
                history[ticker] = [i for i in items or [] if isinstance(i, dict)]
            return history[ticker]

        for order in live:
            if order.unanswered and not self._find(order, pending, past(order.ticker)):
                continue
            row = pending.get(order.ids[-1])
            if row is not None and not _num(row.get("filledQuantity")):
                order.gone_since = None
                continue
            self._update(order, row, past(order.ticker))
        self._raise_trailing()
        self._positions_at = -math.inf
        self._save()

    def _find(self, order: _Order, pending: Mapping[int, dict[str, Any]], past: Sequence[dict[str, Any]]) -> bool:
        """Busca una orden cuya respuesta se perdió. ``True`` si ya tiene número."""
        known = {i for o in self._orders.values() for i in o.ids}
        since = _at(order.sent_at) - _CLOCK_SLACK
        rows = [*pending.values(), *(i["order"] for i in past if isinstance(i.get("order"), dict))]
        for row in rows:
            quantity = abs(_num(row.get("quantity"))) * (-1 if row.get("side") == "SELL" else 1)
            if (
                row.get("id")
                and int(row["id"]) not in known
                and row.get("ticker") == order.ticker
                and str(row.get("type")).lower() == order.kind
                and abs(quantity - order.quantity) < 1e-9
                and row.get("createdAt")
                and _at(row["createdAt"]) >= since
            ):
                order.ids.append(int(row["id"]))
                order.unanswered = False
                log.warning("orden %s encontrada en Trading 212 tras perder la respuesta", order.ref)
                return True
        return False

    def _update(self, order: _Order, row: dict[str, Any] | None, past: Sequence[dict[str, Any]]) -> None:
        now = self._clock()
        status = ""
        filled = _num(row.get("filledQuantity")) if row else 0.0
        for entry in past:
            head, fill = entry.get("order"), entry.get("fill")
            if not isinstance(head, dict) or not head.get("id") or int(head["id"]) not in order.ids:
                continue
            if int(head["id"]) == order.ids[-1]:
                status = str(head.get("status") or "")
                filled = max(abs(filled), abs(_num(head.get("filledQuantity"))))
            if isinstance(fill, dict) and fill.get("id") and fill.get("type", "TRADE") == "TRADE":
                order.fills[str(fill["id"])] = self._fill(fill)
        order.filled = max(order.filled, abs(filled), sum(f["quantity"] for f in order.fills.values()))
        if row is not None:  # sigue viva, a medias
            order.gone_since = None
            return
        end = _STATUS.get(status)
        if end is None:
            # Ni viva ni terminada: el historial va unos segundos por detrás. Se espera antes de darla por acabada.
            since = _at(order.gone_since) if order.gone_since else now
            order.gone_since = since.isoformat()
            if now - since < (_GONE_CANCELLED if order.cancelling or order.moving else _GONE):
                return
            end = OrderStatus.CANCELLED
            order.message = "Trading 212 ya no la tiene"
        if end is OrderStatus.CANCELLED and order.moving and not order.cancelling and not order.filled:
            try:
                self._send(order)  # el mismo stop, más arriba
            except BrokerConnectionError:
                raise
            except BrokerError as exc:  # queda rechazada: el broker lo cuenta y lo vuelve a poner
                log.error("stop de %s no repuesto: %s", order.symbol, exc)
            return
        order.status, order.moving = end.value, False

    @staticmethod
    def _fill(fill: Mapping[str, Any]) -> dict[str, Any]:
        """Ejecución, con sus costes en la moneda del activo."""
        quantity, price = abs(_num(fill.get("quantity"))), _num(fill.get("price"))
        wallet = fill.get("walletImpact")
        costs = 0.0
        if isinstance(wallet, dict):
            taxes = sum(abs(_num(t.get("quantity"))) for t in wallet.get("taxes") or [] if isinstance(t, dict))
            net = abs(_num(wallet.get("netValue")))
            costs = taxes * quantity * price / net if net > 0 else 0.0
        return {"quantity": quantity, "price": price, "at": _at(fill.get("filledAt")).isoformat(), "costs": costs}

    def order_updates(self) -> Sequence[OrderUpdate]:
        return [
            OrderUpdate(
                order_ref=o.ref,
                order_id=o.ids[-1] if o.ids else 0,
                status=OrderStatus(o.status),
                filled=o.filled,
                remaining=max(0.0, abs(o.quantity) - o.filled),
                message=o.message,
            )
            for o in self._orders.values()
            if not o.unanswered
        ]

    def executions(self) -> Sequence[ExecutionReport]:
        out: list[ExecutionReport] = []
        for order in self._orders.values():
            done = 0.0
            for fill_id, fill in sorted(order.fills.items(), key=lambda kv: (kv[1]["at"], int(kv[0]))):
                done += fill["quantity"]
                out.append(
                    ExecutionReport(
                        exec_id=f"t212:{fill_id}",
                        order_id=order.ids[-1],
                        order_ref=order.ref,
                        account=self._account,
                        contract=self._contract(order.ticker),
                        side=OrderAction.BUY if order.quantity > 0 else OrderAction.SELL,
                        shares=fill["quantity"],
                        price=fill["price"],
                        time=_at(fill["at"]),
                        commission=fill["costs"],
                        commission_currency="USD",
                        cumulative=done,
                    )
                )
        return out

    @staticmethod
    def _ticker_of(position: Mapping[str, Any]) -> str:
        instrument = position.get("instrument")
        return str((instrument.get("ticker") if isinstance(instrument, dict) else None) or position.get("ticker") or "")

    def _fetch_positions(self) -> None:
        rows = self._call("GET", "/equity/positions")
        self._positions = [r for r in rows or [] if isinstance(r, dict)]
        self._positions_at = self._monotonic()

    def _current_positions(self) -> list[dict[str, Any]]:
        if self._monotonic() - self._positions_at >= _POSITIONS_S:
            self._fetch_positions()
        return self._positions

    def positions(self, account: str) -> Sequence[BrokerPosition]:
        out: list[BrokerPosition] = []
        for row in self._current_positions():
            instrument = row.get("instrument")
            currency = str(instrument.get("currency") or "USD") if isinstance(instrument, dict) else "USD"
            contract = self._contract(self._ticker_of(row), currency)
            average = _num(row.get("averagePricePaid"))
            out.append(BrokerPosition(self._account, contract, _num(row.get("quantity")), average))
        return [p for p in out if p.account == account]

    def market_price(self, contract: ContractSpec) -> float | None:
        """Solo de lo que hay en cartera: Trading 212 no da precios de lo demás."""
        ticker = self._tickers.get(_norm(contract.symbol))
        for row in self._current_positions():
            if self._ticker_of(row) == ticker:
                return _num(row.get("currentPrice")) or None
        return None

    def price_source(self, contract: ContractSpec) -> str | None:
        return "trading212"

    def min_tick(self, contract: ContractSpec) -> float:
        return 0.01

    # --- Disco ------------------------------------------------------------------------------------------------

    def _load(self) -> None:
        path = self._orders_path
        if path is None or not path.exists():
            return
        try:
            data = json.loads(read_text(path))
            self._symbols = {str(k): str(v) for k, v in data["symbols"].items()}
            self._orders = {o["ref"]: _Order(**o) for o in data["orders"]}
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"{path} no se puede leer ({type(exc).__name__}: {exc})") from exc

    def _save(self) -> None:
        if self._orders_path is None:
            return
        limit = self._clock() - _KEEP
        self._orders = {
            ref: o for ref, o in self._orders.items() if _at(o.sent_at) >= limit or not (o.terminal or o.unanswered)
        }
        data = {"symbols": self._symbols, "orders": [asdict(o) for o in self._orders.values()]}
        write_text(self._orders_path, json.dumps(data, indent=1))
