"""Deslistados en el motor (bloque S13, de I2/C17).

Cuando un valor deja de cotizar ya no hay vela siguiente donde ejecutar un FLAT: la posición se quedaría abierta y
valorada a su último precio para siempre (sesgo de supervivencia: se pierde justo la caída). El motor consume el
``data.delisting.DelistingEvent`` de C17 y cierra la posición a:

    precio = (``last_price`` del evento, o el último precio conocido por el broker) × (1 + ``final_return``)

``final_return`` ya trae el retorno por defecto de la bolsa si la baja fue por malos resultados y faltaba el dato
(``survivorship.delisting_return_default`` de ``config/data``). Si es ``None`` (compra o cambio de ticker sin dato),
se cierra al último precio y el diario lo avisa.

Point-in-time: ``delisted_on`` es el último día de cotización; el evento se usa a partir del día UTC siguiente.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Protocol

from data.delisting import DelistingEvent, delisting_events
from data.universe import MemoryUniverse

MIN_PRICE = 1e-6  # ``Fill`` exige precio positivo: una baja del −100 % se liquida a este precio


class DelistingSource(Protocol):
    """Deslistados conocidos en ``as_of``."""

    def delistings(self, *, as_of: datetime) -> Sequence[DelistingEvent]: ...


def is_known(event: DelistingEvent, now: datetime) -> bool:
    """Se conoce a partir del día siguiente a su último día de cotización."""
    return event.delisted_on < now.date()


class MemoryDelistings:
    """Lista fija de eventos (tests y backtests con bajas conocidas)."""

    def __init__(self, events: Sequence[DelistingEvent]) -> None:
        self._events = tuple(events)

    def delistings(self, *, as_of: datetime) -> Sequence[DelistingEvent]:
        return [e for e in self._events if is_known(e, as_of)]


class UniverseDelistings:
    """Adapta ``data.delisting.delisting_events`` (C17) a ``DelistingSource``."""

    def __init__(
        self,
        universe: MemoryUniverse,
        defaults: Mapping[str, float],
        *,
        last_prices: Mapping[str, float] | None = None,
        final_returns: Mapping[str, float] | None = None,
    ) -> None:
        self.universe = universe
        self.defaults = defaults
        self.last_prices = last_prices
        self.final_returns = final_returns

    def delistings(self, *, as_of: datetime) -> Sequence[DelistingEvent]:
        day: date = as_of.date()
        events = delisting_events(
            self.universe, day, self.defaults, last_prices=self.last_prices, final_returns=self.final_returns
        )
        return [e for e in events if is_known(e, as_of)]


def settlement_price(event: DelistingEvent, broker_last: float) -> float:
    """Precio de liquidación: (último precio del evento o del broker) × (1 + retorno final)."""
    base = event.last_price if event.last_price is not None else broker_last
    ret = event.final_return if event.final_return is not None else 0.0
    return max(base * (1 + ret), MIN_PRICE)


def describe(event: DelistingEvent) -> str:
    if event.final_return is None:
        return "sin retorno final (falta el dato real): al último precio"
    kind = "por defecto de su bolsa" if event.return_is_estimated else "real"
    return f"retorno final {event.final_return:+.0%} ({kind})"
