"""IBKR falso que se porta mal a propósito, para los tests de mezclas al azar (``test_*_caos.py``)."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime

from execution.ibkr_client import (
    BrokerError,
    ExecutionReport,
    OrderAction,
    OrderRequest,
)
from tests.helpers_execution import T0, FakeIbkrClient, _Order

STOPS = ("STP", "TRAIL")


class PowerCutError(BaseException):
    """Se va la luz: el proceso muere ahí mismo (``BaseException`` para que ningún ``except`` del código lo pare)."""


@dataclass
class ChaoticIbkr(FakeIbkrClient):
    """Ejecuta a trozos, avisa tarde, pierde cancelaciones, rechaza órdenes y corta la conexión cuando quiere.

    ``calm``: todo va bien; sirve para dejar que se asiente y mirar en qué ha quedado la cosa."""

    rng: random.Random = field(default_factory=random.Random)
    now: datetime = T0
    calm: bool = False
    power_cuts: float = 0.0  # probabilidad de que se vaya la luz en cada petición a IBKR
    nights: float = 0.0  # probabilidad de que, al volver a conectar, ya sea otro día
    late: dict[str, int] = field(default_factory=dict)  # ejecución -> lecturas que faltan para que se vea
    best: dict[str, float] = field(default_factory=dict)  # stop -> mejor precio desde que está puesto

    # --- lo que ve el programa ---

    def connect(self, host: str, port: int, client_id: int, timeout: float) -> None:
        if self.nights and self.rng.random() < self.nights:
            self.trade()
            self.midnight()
        super().connect(host, port, client_id, timeout)

    def pump(self) -> None:
        super().pump()
        self._power()
        self.late = {e: n - 1 for e, n in self.late.items() if n > 1}

    def executions(self) -> list[ExecutionReport]:
        return [e for e in super().executions() if e.exec_id not in self.late]

    def refresh(self) -> None:
        super().refresh()
        self._power()
        self.late.clear()  # al (re)conectar se piden todas las ejecuciones del día
        if self.rng.random() < 0.3:
            self.trade()

    def place_order(self, request: OrderRequest) -> int:
        self._power()
        if not self.calm:
            luck = self.rng.random()
            if luck < 0.04:
                raise BrokerError("orden rechazada")
            if luck < 0.07:  # cae la conexión y la orden no llega
                self.connected = False
                raise ConnectionError("socket cerrado")
            self.drop_on_place = luck < 0.10  # cae la conexión, pero la orden sí llega
        order_id = super().place_order(request)
        self._power()
        return order_id

    def cancel_order(self, order_ref: str) -> None:
        self._power()
        self.confirm_cancels = self.calm or self.rng.random() > 0.15  # si no, la petición se pierde
        self.cancel_after_pumps = 0 if self.calm else self.rng.choice([0, 1, 3, 200])
        super().cancel_order(order_ref)
        self._power()

    def wait(self, _seconds: float) -> None:
        """Mientras el programa espera, el mercado no; y la conexión también puede caer justo ahí."""
        self.trade()
        if not self.calm and self.rng.random() < 0.03:
            self.connected = False

    def _power(self) -> None:
        if not self.calm and self.rng.random() < self.power_cuts:
            raise PowerCutError

    # --- el mercado ---

    def quantity(self, key: str) -> float:
        held = self.broker_positions.get(key)
        return 0.0 if held is None else held.quantity

    def alive(self) -> list[_Order]:
        return [o for o in self.orders.values() if not o.status.is_terminal]

    def trade(self) -> None:
        """Lo que se ejecuta ahora mismo. Nunca se puede vender más de lo que hay (ni recomprar de más un corto)."""
        for order in self.alive():
            ref, request, key = order.request.order_ref, order.request, order.request.contract.key
            if not self._executes(order):
                continue
            left = request.quantity - order.filled
            whole = self.calm or left < 2 or self.rng.random() < 0.6
            part = left if whole else float(self.rng.randint(1, int(left) - 1))
            before = self.quantity(key)
            paid = self.calm or self.rng.random() < 0.8  # si no, la comisión no llega y se estima al cabo de un minuto
            report = self.execute(ref, part, self.prices[key], at=self.now, commission=1.0 if paid else None)
            if not self.calm and self.rng.random() < 0.3:
                self.late[report.exec_id] = self.rng.randint(1, 6)
            if before and request.action is (OrderAction.SELL if before > 0 else OrderAction.BUY):
                after = self.quantity(key)
                assert before * after >= 0, f"{ref} ({request.order_type}) cierra de más: {before:g} -> {after:g}"

    def _executes(self, order: _Order) -> bool:
        """A mercado, casi siempre; un stop, cuando el precio lo toca (a veces con retraso)."""
        if order.request.order_type not in STOPS:
            return self.calm or self.rng.random() < 0.6
        return self._stop_hit(order) and (self.calm or self.rng.random() < 0.5)

    def _stop_hit(self, order: _Order) -> bool:
        request = order.request
        price = self.prices[request.contract.key]
        selling = request.action is OrderAction.SELL
        if request.order_type == "STP":
            level = request.stop_price or 0.0
        else:
            distance = (request.trailing_percent or 0.0) / 100
            best = self.best.get(request.order_ref, price)
            best = self.best[request.order_ref] = max(best, price) if selling else min(best, price)
            level = best * (1 - distance if selling else 1 + distance)
            if request.trail_stop_price is not None:  # nace ya en ese nivel y solo mejora
                level = max(level, request.trail_stop_price) if selling else min(level, request.trail_stop_price)
        return price <= level if selling else price >= level


__all__ = ["STOPS", "ChaoticIbkr", "PowerCutError"]
