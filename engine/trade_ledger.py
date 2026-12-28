"""Libro de operaciones cerradas (bloque S36): de las ejecuciones al ``TradeOutcome`` que mide el director.

El presupuesto diario de S35 (``portfolio.trade_budget``) necesita, por cada operación cerrada, su resultado NETO de
costes y el riesgo asumido al abrirla. Aquí se calcula siguiendo las ejecuciones (``Fill``) de cada activo:

- Una operación empieza con la primera ejecución sobre un activo sin posición y termina cuando la cantidad vuelve a
  cero (varias compras/ventas parciales dentro de ella cuentan como una sola operación).
- Resultado neto = suma de los resultados realizados al cerrar − TODOS los costes pagados (entradas y salidas).
- Riesgo asumido = cantidad × precio de entrada × distancia del stop con la que se abrió (``stop_hint``). Sin stop
  conocido se usa ``fallback_stop`` (prudente), para que la operación cuente igualmente.
- Si una ejecución cruza el cero (de largo a corto), la parte que cierra y la que abre se reparten los costes en
  proporción a la cantidad.

Solo mira ejecuciones ya ocurridas (pasado). ``to_dict``/``from_dict`` guardan el libro entre reinicios.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from core.contracts import Fill, Instrument
from engine.journal import instrument_from_dict, instrument_to_dict, parse_dt
from portfolio.trade_budget import TradeOutcome

MAX_CLOSED = 500  # operaciones cerradas que se recuerdan (el presupuesto usa las últimas ~30)
_EPS = 1e-9


@dataclass(slots=True)
class _OpenTrade:
    quantity: float  # con signo
    avg_price: float
    risked: float  # pérdida máxima prevista acumulada (> 0)
    realized: float  # resultado realizado por cierres parciales, sin costes
    costs: float  # costes pagados en la operación hasta ahora


class TradeLedger:
    """Sigue las ejecuciones y acumula las operaciones cerradas."""

    def __init__(self, fallback_stop: float = 0.05) -> None:
        if not 0 < fallback_stop < 1:
            raise ValueError("fallback_stop debe estar entre 0 y 1")
        self.fallback_stop = fallback_stop
        self._open: dict[Instrument, _OpenTrade] = {}
        self.closed: list[TradeOutcome] = []

    def on_fill(self, fill: Fill, stop_hint: float | None = None) -> list[TradeOutcome]:
        """Aplica una ejecución. Devuelve las operaciones que acaba de cerrar (normalmente 0 o 1)."""
        stop = stop_hint if stop_hint is not None and math.isfinite(stop_hint) and stop_hint > 0 else self.fallback_stop
        trade = self._open.get(fill.instrument)
        qty = fill.quantity
        if abs(qty) < _EPS:
            return []
        done: list[TradeOutcome] = []
        if trade is None or abs(trade.quantity) < _EPS:
            self._open[fill.instrument] = _OpenTrade(qty, fill.price, abs(qty) * fill.price * stop, 0.0, fill.costs)
            return done
        if (trade.quantity > 0) == (qty > 0):  # aumenta la posición
            total = trade.quantity + qty
            trade.avg_price = (trade.avg_price * trade.quantity + fill.price * qty) / total
            trade.quantity = total
            trade.risked += abs(qty) * fill.price * stop
            trade.costs += fill.costs
            return done
        closing = min(abs(qty), abs(trade.quantity))
        share = closing / abs(qty)  # parte de la ejecución que cierra
        sign = 1.0 if trade.quantity > 0 else -1.0
        trade.realized += sign * closing * (fill.price - trade.avg_price)
        trade.costs += fill.costs * share
        trade.quantity -= sign * closing
        if abs(trade.quantity) < _EPS:
            outcome = TradeOutcome(fill.filled_at, trade.realized - trade.costs, max(trade.risked, _EPS))
            self.closed.append(outcome)
            del self.closed[:-MAX_CLOSED]
            del self._open[fill.instrument]
            done.append(outcome)
            rest = abs(qty) - closing
            if rest > _EPS:  # cruza el cero: lo que sobra abre la operación contraria
                new_qty = rest if qty > 0 else -rest
                self._open[fill.instrument] = _OpenTrade(
                    new_qty, fill.price, rest * fill.price * stop, 0.0, fill.costs * (1 - share)
                )
        return done

    def on_split(self, instrument: Instrument, ratio: float) -> None:
        """Split de una operación abierta: las ejecuciones siguientes llegan en las acciones nuevas."""
        trade = self._open.get(instrument)
        if trade is not None:
            trade.quantity *= ratio
            trade.avg_price /= ratio

    # ------------------------------------------------------------------------------------------ persistencia

    def to_dict(self) -> dict[str, Any]:
        return {
            "open": [
                {
                    "instrument": instrument_to_dict(i),
                    "quantity": t.quantity,
                    "avg_price": t.avg_price,
                    "risked": t.risked,
                    "realized": t.realized,
                    "costs": t.costs,
                }
                for i, t in self._open.items()
            ],
            "closed": [
                {"closed_at": o.closed_at.isoformat(), "net_pnl": o.net_pnl, "risked": o.risked} for o in self.closed
            ],
        }

    def load_dict(self, data: Mapping[str, Any]) -> None:
        self._open = {
            instrument_from_dict(e["instrument"]): _OpenTrade(
                float(e["quantity"]), float(e["avg_price"]), float(e["risked"]), float(e["realized"]), float(e["costs"])
            )
            for e in data.get("open", [])
        }
        self.closed = [
            TradeOutcome(_dt(e["closed_at"]), float(e["net_pnl"]), float(e["risked"])) for e in data.get("closed", [])
        ]


def _dt(value: Any) -> datetime:
    return parse_dt(value)
