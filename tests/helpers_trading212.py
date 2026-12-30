"""Demo de Trading 212 falsa, en memoria y por HTTP (la función ``http`` que usa ``Trading212Client``)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

INSTRUMENTS = [
    {"ticker": "AAPL_US_EQ", "shortName": "AAPL", "currencyCode": "USD", "type": "STOCK"},
    {"ticker": "FB_US_EQ", "shortName": "META", "currencyCode": "USD", "type": "STOCK"},
    {"ticker": "BRK_B_US_EQ", "shortName": "BRK.B", "currencyCode": "USD", "type": "STOCK"},
    {"ticker": "SPY_US_EQ", "shortName": "SPY", "currencyCode": "USD", "type": "ETF"},
    {"ticker": "SANe_EQ", "shortName": "SAN", "currencyCode": "EUR", "type": "STOCK"},
]
FX = 0.87  # euros por dólar


@dataclass
class FakeTrading212:
    now: datetime = datetime(2026, 12, 7, 14, 30, tzinfo=UTC)
    mono: float = 0.0
    prices: dict[str, float] = field(default_factory=lambda: {"AAPL_US_EQ": 100.0, "FB_US_EQ": 500.0})
    held: dict[str, float] = field(default_factory=dict)
    cost: dict[str, float] = field(default_factory=dict)
    pending: dict[int, dict[str, Any]] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    calls: list[tuple[str, str]] = field(default_factory=list)
    urls: set[str] = field(default_factory=set)
    bodies: list[dict[str, Any]] = field(default_factory=list)
    open: bool = True  # con la bolsa cerrada, las órdenes a mercado se quedan esperando
    drop_answer: bool = False  # la siguiente orden llega, pero la respuesta se pierde
    down: bool = False
    next_error: tuple[int, dict[str, str], str] | None = None
    seq: int = 1000

    # --- reloj ---

    def clock(self) -> datetime:
        return self.now

    def monotonic(self) -> float:
        return self.mono

    def sleep(self, seconds: float) -> None:
        self.mono += seconds
        self.now += timedelta(seconds=seconds)

    # --- la red ---

    def http(
        self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float
    ) -> tuple[int, Mapping[str, str], str]:
        path = url.split("/api/v0", 1)[1]
        self.urls.add(url.split("/api/v0", 1)[0])
        self.calls.append((method, path))
        if self.down:
            raise OSError("sin red")
        if self.next_error is not None:
            error, self.next_error = self.next_error, None
            return error
        answer = self._route(method, path, json.loads(body) if body else {})
        if method == "POST" and self.drop_answer:
            self.drop_answer = False
            raise TimeoutError("se perdió la respuesta")
        return answer

    def _route(self, method: str, path: str, body: dict[str, Any]) -> tuple[int, dict[str, str], str]:
        route = path.split("?")[0]
        if method == "GET" and route == "/equity/account/summary":
            return self._ok({"id": 77, "currency": "EUR"})
        if method == "GET" and route == "/equity/metadata/instruments":
            return self._ok(INSTRUMENTS)
        if method == "GET" and route == "/equity/orders":
            return self._ok(list(self.pending.values()))
        if method == "GET" and route == "/equity/history/orders":
            return self._ok({"items": [i for i in self.history if f"ticker={i['order']['ticker']}" in path]})
        if method == "GET" and route == "/equity/positions":
            return self._ok(
                [
                    {
                        "instrument": {"ticker": t, "currency": "USD"},
                        "quantity": q,
                        "currentPrice": self.prices[t],
                        "averagePricePaid": self.cost[t],
                    }
                    for t, q in self.held.items()
                    if abs(q) > 1e-12
                ]
            )
        if method == "DELETE":
            order_id = int(route.rsplit("/", 1)[1])
            if order_id not in self.pending:
                return 404, {}, "{}"
            self._end(self.pending.pop(order_id), "CANCELLED")
            return 200, {}, ""
        if method == "POST":
            return self._place(route.rsplit("/", 1)[1], body)
        raise AssertionError(f"petición inesperada: {method} {path}")

    @staticmethod
    def _ok(data: Any) -> tuple[int, dict[str, str], str]:
        return 200, {}, json.dumps(data)

    def _place(self, kind: str, body: dict[str, Any]) -> tuple[int, dict[str, str], str]:
        self.bodies.append({"kind": kind, **body})
        if kind == "stop" and body["stopPrice"] >= self.prices[body["ticker"]]:
            return 400, {}, json.dumps({"type": "/api-errors/price-too-far", "detail": "stop above the price"})
        self.seq += 1
        order = {
            "id": self.seq,
            "ticker": body["ticker"],
            "quantity": body["quantity"],
            "side": "BUY" if body["quantity"] > 0 else "SELL",
            "type": kind.upper(),
            "status": "NEW",
            "filledQuantity": 0,
            "createdAt": self.now.isoformat().replace("+00:00", "Z"),
        }
        self.pending[self.seq] = order
        if kind == "market" and self.open:
            self.fill(self.seq)
        return self._ok(order)

    # --- lo que pasa en el mercado ---

    def _end(self, order: dict[str, Any], status: str, fill: dict[str, Any] | None = None) -> None:
        self.history.insert(0, {"order": {**order, "status": status}, "fill": fill})

    def fill(self, order_id: int, price: float | None = None) -> None:
        order = self.pending.pop(order_id)
        ticker, quantity = order["ticker"], order["quantity"]
        paid = self.prices[ticker] if price is None else price
        old = self.held.get(ticker, 0.0)
        if quantity > 0:
            self.cost[ticker] = (old * self.cost.get(ticker, 0.0) + quantity * paid) / (old + quantity)
        self.held[ticker] = round(old + quantity, 9)
        self.seq += 1
        value = abs(quantity) * paid * FX
        order["filledQuantity"] = quantity
        self._end(
            order,
            "FILLED",
            {
                "id": self.seq,
                "type": "TRADE",
                "quantity": quantity,
                "price": paid,
                "filledAt": self.now.isoformat().replace("+00:00", "Z"),
                "walletImpact": {
                    "currency": "EUR",
                    "netValue": value,
                    "taxes": [{"name": "CURRENCY_CONVERSION_FEE", "quantity": -value * 0.0015, "currency": "EUR"}],
                },
            },
        )

    def live(self, kind: str = "STOP") -> list[dict[str, Any]]:
        return [o for o in self.pending.values() if o["type"] == kind]
