"""Salidas parciales (bloque S38): vender una parte al llegar a +xR y subir el stop a la entrada.

El director (``portfolio.trade_plan``) ya calcula en cada plan los niveles de salida parcial (``PartialExit``: precio,
R y fracción a cerrar) y si el stop pasa a la entrada tras el primero. Este módulo lo lleva a la práctica:

- Al ejecutarse una entrada, el motor guarda con :meth:`PartialState.from_plan` los niveles y la cantidad inicial.
- En cada vela, :meth:`PartialState.next_exit` dice si el CIERRE ha cruzado el siguiente nivel (largo: cierre ≥ nivel;
  corto: cierre ≤ nivel) y cuánto cerrar: ``fracción × cantidad inicial``, redondeado hacia abajo a ``step`` y nunca
  la posición entera (lo que queda lo gestionan el stop y el objetivo).
- La orden es un FLAT que pasa por ``risk/`` como cualquier otra; el motor solo puede REDUCIR lo aprobado.

Solo con brokers que saben ejecutar una salida parcial (``SupportsPartialExit``: hoy ``SimBroker``); con otro broker
no se hace nada y se avisa una vez en el diario.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any, Protocol, runtime_checkable

from core.contracts import AssetClass, Direction, Instrument, RiskVerdict
from core.stops import TrailTighten
from portfolio.trade_plan import TradePlan


@runtime_checkable
class SupportsPartialExit(Protocol):
    """Broker que sabe cerrar solo una parte de una posición y subir su stop a la entrada.

    Orden de las llamadas: primero ``move_stop_to_breakeven`` (y ``trail_stop``) y después ``submit_partial``. Un broker
    real tiene que reponer el stop con la cantidad que queda al enviar la parcial, y lo repone con lo que ya sabe."""

    def move_stop_to_breakeven(self, instrument: Instrument) -> bool: ...

    def submit_partial(self, verdict: RiskVerdict, now: Any) -> None: ...


@runtime_checkable
class SupportsTrailAfterPartial(Protocol):
    """Broker que sabe convertir el stop del resto en trailing con suelo en la entrada (decisión #50)."""

    def trail_stop(self, instrument: Instrument) -> bool: ...


@runtime_checkable
class SupportsTrailingBest(Protocol):
    """Broker que admite el mejor precio que conoce el motor, para que su stop trailing no retroceda al reponerlo."""

    def note_trailing_best(self, instrument: Instrument, best_ratio: float) -> None: ...


@runtime_checkable
class SupportsTrailTighten(Protocol):
    """Broker cuyo stop trailing sabe acercarse al precio según crece la ganancia (decisión #60)."""

    def tighten_trail(self, instrument: Instrument, tighten: TrailTighten) -> None: ...


def quantity_step(instrument: Instrument) -> float:
    """Paso de cantidad: unidades enteras en acciones, ETF e índices (IBKR no acepta fracciones por API)."""
    if instrument.asset_class in (AssetClass.STOCK, AssetClass.ETF, AssetClass.INDEX):
        return 1.0
    return 1e-8


@dataclass(frozen=True, slots=True)
class PartialState:
    """Niveles pendientes de una posición abierta y cuántos se han hecho ya."""

    direction: Direction
    initial_quantity: float  # sin signo
    levels: tuple[tuple[float, float], ...]  # (precio, fracción de la cantidad inicial)
    done: int = 0
    breakeven: bool = False  # subir el stop a la entrada tras el primero
    trail: bool = False  # decisión #50: tras el primero, el stop del resto sigue al precio (suelo en la entrada)
    entry: float = 0.0  # precio de entrada del plan (0 = desconocido, estados antiguos): los niveles van relativos a él

    @classmethod
    def from_plan(cls, plan: TradePlan, quantity: float) -> PartialState | None:
        """Estado nuevo desde el plan del director (``None`` si el plan no tiene parciales)."""
        if not plan.partials or quantity <= 0 or plan.direction is Direction.FLAT:
            return None
        levels = tuple((p.at_price, p.close_fraction) for p in plan.partials)
        return cls(
            plan.direction,
            abs(quantity),
            levels,
            0,
            plan.move_stop_to_breakeven,
            plan.trail_after_partial,
            plan.entry,
        )

    def next_exit(
        self, close: float, position_quantity: float, step: float, avg_price: float | None = None
    ) -> tuple[float, float] | None:
        """``(cantidad, nivel)`` a cerrar si el cierre cruza el siguiente nivel; ``None`` si no toca.

        Con ``avg_price`` (precio medio de la posición) los niveles se miden desde él y no desde la entrada del plan,
        igual que el stop: así siguen bien tras un split (el precio y la cantidad cambian de escala) y +xR es +xR
        desde la ejecución real. La cantidad sale de lo que queda (``fracción / parte aún abierta``), que da lo mismo
        que ``fracción × cantidad inicial`` sin splits y sigue bien con ellos.
        Nunca cierra la posición entera ni con una cantidad que no llega al paso mínimo."""
        if self.done >= len(self.levels):
            return None
        sign = 1.0 if self.direction is Direction.LONG else -1.0
        if position_quantity * sign <= 0:
            return None
        level, fraction = self.levels[self.done]
        if avg_price is not None and avg_price > 0 and self.entry > 0:
            level *= avg_price / self.entry
        if (close - level) * sign < 0:
            return None
        held = abs(position_quantity)
        remaining = 1.0 - sum(f for _, f in self.levels[: self.done])
        qty = math.floor(held * fraction / remaining / step + 1e-9) * step
        if qty <= 0 or qty >= held:
            return None
        return qty, level

    def advanced(self) -> PartialState:
        """El mismo estado con un nivel más hecho."""
        return replace(self, done=self.done + 1)

    def to_dict(self) -> dict[str, Any]:
        return {
            "direction": self.direction.value,
            "initial_quantity": self.initial_quantity,
            "levels": [list(level) for level in self.levels],
            "done": self.done,
            "breakeven": self.breakeven,
            "trail": self.trail,
            "entry": self.entry,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PartialState:
        return cls(
            Direction(data["direction"]),
            float(data["initial_quantity"]),
            tuple((float(a), float(b)) for a, b in data["levels"]),
            int(data.get("done", 0)),
            bool(data.get("breakeven", False)),
            bool(data.get("trail", False)),
            float(data.get("entry", 0.0)),
        )


__all__ = [
    "PartialState",
    "SupportsPartialExit",
    "SupportsTrailAfterPartial",
    "SupportsTrailTighten",
    "SupportsTrailingBest",
    "quantity_step",
]
