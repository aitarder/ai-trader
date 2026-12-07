"""Deslistados y aviso de sesgo de supervivencia (bloque C17).

- ``delisting_events``: a partir de ``Listing.listed_to`` / ``delist_reason`` (C16) crea un ``DelistingEvent`` por
  cada valor que ya dejó de cotizar en ``as_of``, con su último precio y su retorno final.
  Si falta el retorno final y la baja fue por malos resultados (quiebra, liquidación...), se aplica
  ``delisting_return_default`` por bolsa (``config/data.example.yaml``, sección ``survivorship``; los de NYSE y
  AMEX son PROVISIONALES). Si falta y la baja no fue por malos resultados (compra, cambio de ticker), el retorno
  queda en ``None``: hace falta el dato real. El motor (bloque S13) consumirá el evento para cerrar posiciones.
- ``survivorship_check``: avisos de que el universo parece elegido con la lista de hoy.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime

from core.contracts import Instrument
from data.universe import Listing, MemoryUniverse

# Motivos de baja (en minúsculas) que cuentan como "malos resultados".
PERFORMANCE_REASONS = frozenset(
    {
        "quiebra",
        "bankruptcy",
        "liquidacion",
        "liquidación",
        "liquidation",
        "incumplimiento",
        "malos_resultados",
        "performance",
    }
)


@dataclass(frozen=True, slots=True)
class DelistingEvent:
    """Un valor deja de cotizar. ``delisted_on`` es el último día de cotización."""

    listing_id: str
    instrument: Instrument
    delisted_on: date
    reason: str
    last_price: float | None  # None = desconocido (hay que obtenerlo antes de usar el evento en un backtest)
    final_return: float | None  # retorno del último periodo hasta la baja (-0,55 = pierde un 55 %); None = desconocido
    return_is_estimated: bool  # True si viene de ``delisting_return_default`` y no de un dato real


def is_performance_delisting(reason: str) -> bool:
    return reason.strip().lower() in PERFORMANCE_REASONS


def default_delisting_return(exchange: str | None, defaults: Mapping[str, float]) -> float:
    """Retorno final supuesto para la bolsa (``default`` si no está). Sin ``default`` en la config: error."""
    if exchange is not None and exchange in defaults:
        return defaults[exchange]
    if "default" not in defaults:
        raise ValueError("delisting_return_default: falta 'default'")
    return defaults["default"]


def delisting_event(
    listing: Listing,
    defaults: Mapping[str, float],
    *,
    last_price: float | None = None,
    final_return: float | None = None,
) -> DelistingEvent:
    """Evento de baja de ``listing`` (que debe tener ``listed_to``)."""
    if listing.listed_to is None:
        raise ValueError(f"{listing.id} sigue cotizando: no tiene baja")
    if last_price is not None and last_price <= 0:
        raise ValueError(f"{listing.id}: el último precio debe ser positivo")
    if final_return is not None and final_return < -1:
        raise ValueError(f"{listing.id}: un retorno final no puede ser menor que -100 %")
    estimated = False
    if final_return is None and is_performance_delisting(listing.delist_reason):
        final_return = default_delisting_return(listing.instrument.exchange, defaults)
        estimated = True
    return DelistingEvent(
        listing_id=listing.id,
        instrument=listing.instrument,
        delisted_on=listing.listed_to,
        reason=listing.delist_reason,
        last_price=last_price,
        final_return=final_return,
        return_is_estimated=estimated,
    )


def delisting_events(
    universe: MemoryUniverse,
    as_of: date,
    defaults: Mapping[str, float],
    *,
    last_prices: Mapping[str, float] | None = None,
    final_returns: Mapping[str, float] | None = None,
) -> list[DelistingEvent]:
    """Bajas ya ocurridas en ``as_of`` (``listed_to <= as_of``), por fecha. Las futuras no se ven (point-in-time)."""
    events = [
        delisting_event(
            x,
            defaults,
            last_price=(last_prices or {}).get(x.id),
            final_return=(final_returns or {}).get(x.id),
        )
        for x in universe.all_listings()
        if x.listed_to is not None and x.listed_to <= as_of
    ]
    return sorted(events, key=lambda e: (e.delisted_on, e.listing_id))


def survivorship_check(
    universe: MemoryUniverse, as_of: date, *, start: date | None = None, today: date | None = None
) -> list[str]:
    """Avisos de que el universo parece elegido con la lista de hoy (lista vacía = sin sospechas).

    - Ningún valor dado de baja en todo el universo, o ninguno entre ``start`` y ``as_of``.
    - Todos los miembros de ``as_of`` siguen cotizando hoy (nadie de la época ha desaparecido).
    - Universo vacío en ``as_of``.
    Son heurísticas: avisan, no prueban. Un universo que de verdad no tuvo bajas daría un falso aviso.
    """
    now = today or datetime.now(UTC).date()
    listings = universe.all_listings()
    warnings: list[str] = []
    members = universe.members(as_of, now=now)
    if not members:
        return [f"el universo está vacío en {as_of}"]
    delisted = [x for x in listings if x.listed_to is not None and x.listed_to <= now]
    if not delisted:
        warnings.append("ningún valor del universo ha dejado de cotizar: parece elegido con la lista de hoy")
    elif start is not None and not any(start <= (x.listed_to or date.max) <= as_of for x in delisted):
        warnings.append(f"ningún valor dejó de cotizar entre {start} y {as_of}: posible sesgo de supervivencia")
    if delisted and all(x.listed_to is None for x in members):
        warnings.append(f"todos los miembros de {as_of} siguen cotizando hoy: nadie de esa época ha desaparecido")
    return warnings
