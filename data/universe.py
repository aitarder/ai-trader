"""Universo point-in-time: qué valores cotizaban en una fecha, con identificador permanente (bloque C16).

Problema: si el universo de un backtest se elige con la lista de HOY, solo contiene ganadores (sesgo de
supervivencia), y además los tickers se reutilizan (el mismo símbolo puede ser dos empresas en épocas distintas).

- ``Listing``: un valor con ``id`` permanente (no cambia nunca, aunque cambie el ticker), su ``Instrument`` y el
  periodo en que cotizó (``listed_from`` y ``listed_to``, ambos incluidos; ``listed_to`` vacío = sigue cotizando).
- ``MemoryUniverse``: ``members(as_of)`` devuelve solo lo que cotizaba en esa fecha (una empresa deslistada en 2008
  aparece en 2007 y no en 2009); ``resolve(symbol, as_of)`` traduce un ticker al valor que lo usaba entonces.
- ``load_universe_csv``: carga desde un CSV con columnas ``id, symbol, asset_class, exchange, currency,
  listed_from, listed_to`` (y, opcional, ``delist_reason``). Fechas ISO (AAAA-MM-DD).

Pedir una fecha posterior a "hoy" es leer el futuro: ``LookAheadError``. ``Listing`` rellena
``Instrument.instrument_id`` con su ``id`` permanente (X1); ese campo no entra en la igualdad ni en el hash.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol

from core.contracts import AssetClass, Instrument, LookAheadError

CSV_COLUMNS = ("id", "symbol", "asset_class", "exchange", "currency", "listed_from", "listed_to")


class UniverseError(ValueError):
    """Datos de universo inválidos (ids repetidos, fechas incoherentes, tickers solapados...)."""


@dataclass(frozen=True, slots=True)
class Listing:
    """Un valor concreto durante el periodo en que cotizó con un ticker."""

    id: str  # identificador permanente
    instrument: Instrument
    listed_from: date  # primer día de cotización
    listed_to: date | None = None  # último día de cotización (incluido); None = sigue cotizando
    delist_reason: str = ""  # opcional: quiebra, compra, cambio de ticker...

    def __post_init__(self) -> None:
        if not self.id.strip():
            raise UniverseError("Listing sin id")
        inst_id = self.instrument.instrument_id
        if inst_id is None:
            # El Instrument lleva el id permanente (core, X1); no entra en == ni en hash.
            object.__setattr__(self, "instrument", replace(self.instrument, instrument_id=self.id))
        elif inst_id != self.id:
            raise UniverseError(f"{self.id}: el Instrument trae instrument_id distinto ({inst_id})")
        if self.listed_to is not None and self.listed_to < self.listed_from:
            raise UniverseError(f"{self.id}: listed_to {self.listed_to} anterior a listed_from {self.listed_from}")

    def is_active(self, as_of: date) -> bool:
        return self.listed_from <= as_of and (self.listed_to is None or as_of <= self.listed_to)

    def _overlaps(self, other: Listing) -> bool:
        end_a = self.listed_to or date.max
        end_b = other.listed_to or date.max
        return self.listed_from <= end_b and other.listed_from <= end_a


class UniverseSource(Protocol):
    """Lo que necesitan los demás módulos: el universo válido en una fecha."""

    def members(self, as_of: date, *, now: date | None = None) -> list[Listing]: ...


class MemoryUniverse:
    """Universo en memoria. Valida que un mismo ticker/bolsa no esté en dos valores a la vez."""

    def __init__(self, listings: Iterable[Listing] = ()) -> None:
        self._listings: list[Listing] = []
        self.add(listings)

    def add(self, listings: Iterable[Listing]) -> None:
        for new in listings:
            for old in self._listings:
                if old.id == new.id:
                    raise UniverseError(f"id repetido: {new.id}")
                same_ticker = (
                    old.instrument.symbol == new.instrument.symbol
                    and old.instrument.exchange == new.instrument.exchange
                )
                if same_ticker and old._overlaps(new):
                    raise UniverseError(
                        f"el ticker {new.instrument.symbol} está en {old.id} y {new.id} a la vez (periodos solapados)"
                    )
            self._listings.append(new)

    @staticmethod
    def _check_not_future(as_of: date, now: date | None) -> None:
        today = now or datetime.now(UTC).date()
        if as_of > today:
            raise LookAheadError(f"universo pedido para {as_of}, posterior a {today}")

    def members(self, as_of: date, *, now: date | None = None) -> list[Listing]:
        """Valores que cotizaban en ``as_of`` (ordenados por id). ``as_of`` posterior a ``now`` → LookAheadError."""
        self._check_not_future(as_of, now)
        return sorted((x for x in self._listings if x.is_active(as_of)), key=lambda x: x.id)

    def resolve(
        self, symbol: str, as_of: date, *, exchange: str | None = None, now: date | None = None
    ) -> Listing | None:
        """El valor que usaba ``symbol`` en ``as_of`` (o None). Mapa ticker ↔ id permanente por periodo."""
        for listing in self.members(as_of, now=now):
            inst = listing.instrument
            if inst.symbol == symbol and (exchange is None or inst.exchange == exchange):
                return listing
        return None

    def history(self, symbol: str) -> list[Listing]:
        """Todos los valores que han usado ese ticker, por fecha de inicio (para ver reutilizaciones)."""
        return sorted((x for x in self._listings if x.instrument.symbol == symbol), key=lambda x: x.listed_from)

    def all_listings(self) -> list[Listing]:
        """Todos los valores (activos y dados de baja), ordenados por id."""
        return sorted(self._listings, key=lambda x: x.id)

    def get(self, listing_id: str) -> Listing | None:
        return next((x for x in self._listings if x.id == listing_id), None)

    def __len__(self) -> int:
        return len(self._listings)


def _parse_date(value: str, where: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError as exc:
        raise UniverseError(f"{where}: fecha no válida {value!r} (formato AAAA-MM-DD)") from exc


def load_universe_csv(path: str | Path) -> MemoryUniverse:
    """Lee un CSV ``id, symbol, asset_class, exchange, currency, listed_from, listed_to[, delist_reason]``."""
    with Path(path).open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = set(CSV_COLUMNS) - set(reader.fieldnames or ())
        if missing:
            raise UniverseError(f"{path}: faltan columnas {sorted(missing)}")
        listings: list[Listing] = []
        for line, row in enumerate(reader, start=2):
            where = f"{path} línea {line}"
            try:
                asset_class = AssetClass(row["asset_class"].strip().lower())
            except ValueError as exc:
                raise UniverseError(f"{where}: asset_class no válida {row['asset_class']!r}") from exc
            to_raw = (row["listed_to"] or "").strip()
            listings.append(
                Listing(
                    id=(row["id"] or "").strip(),
                    instrument=Instrument(
                        symbol=(row["symbol"] or "").strip(),
                        asset_class=asset_class,
                        currency=(row["currency"] or "USD").strip() or "USD",
                        exchange=(row["exchange"] or "").strip() or None,
                    ),
                    listed_from=_parse_date(row["listed_from"], where),
                    listed_to=_parse_date(to_raw, where) if to_raw else None,
                    delist_reason=(row.get("delist_reason") or "").strip(),
                )
            )
    return MemoryUniverse(listings)
