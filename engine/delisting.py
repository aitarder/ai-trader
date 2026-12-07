"""Deslistados en el motor (bloque S13, de I2/C17).

Cuando un valor deja de cotizar ya no hay vela siguiente donde ejecutar un FLAT: la posición se quedaría abierta y
valorada a su último precio para siempre (sesgo de supervivencia: se pierde justo la caída). El motor consume el
evento de deslistado y cierra la posición:

- al ``final_price`` del evento (último precio o pago de la compra), si lo trae;
- si no, y la baja fue por malos resultados (``reason == "performance"``), al último precio × (1 + retorno por
  defecto de su bolsa) (``delisting.return_default`` en ``config/engine``; Nasdaq −0,55 [Shumway y Warther 1999],
  NYSE/AMEX −0,30 PROVISIONAL sin confirmar, ver I2);
- si no, al último precio conocido.

C17 (de Carlos) aún no está en ``main``: aquí solo se fija lo que el motor necesita (``Delisting`` y
``DelistingSource``). Cuando C17 entre, su fuente cumple este protocolo o se adapta con unas líneas.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from core.contracts import Instrument, LookAheadError

PERFORMANCE = "performance"


@dataclass(frozen=True, slots=True)
class Delisting:
    """Un valor deja de cotizar en ``delisted_at``; se supo en ``available_at``."""

    instrument: Instrument
    delisted_at: datetime
    available_at: datetime
    reason: str  # "performance" (malos resultados, quiebra, exclusión), "acquisition", "other"…
    final_price: float | None = None  # último precio o pago por acción, si el proveedor lo da

    def __post_init__(self) -> None:
        for name in ("delisted_at", "available_at"):
            value = getattr(self, name)
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"{name} debe llevar zona horaria (UTC)")
        if self.final_price is not None and not self.final_price >= 0:
            raise ValueError("final_price no puede ser negativo")


class DelistingSource(Protocol):
    """Deslistados conocidos en ``as_of`` (``available_at <= as_of``)."""

    def delistings(self, *, as_of: datetime) -> Sequence[Delisting]: ...


class MemoryDelistings:
    """Fuente en memoria (tests y backtests con una lista conocida)."""

    def __init__(self, items: Sequence[Delisting]) -> None:
        self._items = tuple(items)

    def delistings(self, *, as_of: datetime) -> Sequence[Delisting]:
        return [d for d in self._items if d.available_at <= as_of]


def check_known(delisting: Delisting, now: datetime) -> None:
    if delisting.available_at > now:
        raise LookAheadError(f"deslistado de {delisting.instrument.symbol} aún no conocido en {now.isoformat()}")


def default_return(delisting: Delisting, defaults: Mapping[str, float]) -> float:
    """Retorno aplicado al último precio cuando no hay ``final_price`` (0 si no fue por malos resultados)."""
    if delisting.final_price is not None or delisting.reason != PERFORMANCE:
        return 0.0
    exchange = (delisting.instrument.exchange or "").upper()
    return defaults.get(exchange, defaults.get("default", 0.0))


def settlement_price(delisting: Delisting, last_price: float, defaults: Mapping[str, float]) -> float:
    """Precio al que se cierra la posición. Nunca 0 (``Fill`` exige precio positivo): mínimo 1e-6."""
    if delisting.final_price is not None:
        price = delisting.final_price
    else:
        price = last_price * (1 + default_return(delisting, defaults))
    return max(price, 1e-6)
