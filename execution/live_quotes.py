"""Precios en directo de IBKR para el análisis entre velas (bloque S34).

IBKR da gratis hasta ~100 líneas de datos de mercado a la vez (y, sin suscripción de pago, con el tipo de datos
"diferido congelado" que ya usa ``IbAsyncClient``: en vivo si la cuenta tiene datos, si no diferido). Aquí se
suscribe una línea por activo del universo, **sin cripto** (decisión #34) y sin pasar de ``max_lines``.

``IbkrQuoteFeed`` solo habla con un ``QuoteClient`` (Protocol mínimo); en real lo implementa ``IbAsyncClient`` y en
los tests, un cliente falso. Un fallo de IBKR nunca lanza: el activo se queda sin precio ese ciclo y el motor sigue
con sus velas.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from core.contracts import AssetClass, Instrument
from execution.ibkr_client import ContractSpec, UnsupportedInstrumentError, instrument_to_contract

log = logging.getLogger(__name__)

MAX_FREE_LINES = 100  # tope de líneas simultáneas de datos de mercado de IBKR sin pagar más


@dataclass(frozen=True, slots=True)
class LiveQuote:
    """Último precio de un activo y el volumen acumulado del día (la unidad es la del feed: solo se usan ratios)."""

    instrument: Instrument
    price: float
    day_volume: float
    at: datetime
    source: str = ""


@dataclass(frozen=True, slots=True)
class RawTick:
    """Lo que el cliente de IBKR sabe de una línea abierta (``None`` = todavía sin dato)."""

    price: float | None
    day_volume: float | None
    source: str = ""


class QuoteClient(Protocol):
    """Lo mínimo que ``IbkrQuoteFeed`` necesita de IBKR."""

    def subscribe_quote(self, contract: ContractSpec) -> None: ...

    def unsubscribe_quote(self, contract: ContractSpec) -> None: ...

    def read_tick(self, contract: ContractSpec) -> RawTick | None: ...


class QuoteFeed(Protocol):
    """Quien da precios en directo al análisis. ``IbkrQuoteFeed`` en real; un objeto falso en los tests."""

    def quotes(self, now: datetime) -> Mapping[Instrument, LiveQuote]: ...


def streamable(universe: Sequence[Instrument], *, base_currency: str, max_lines: int) -> list[Instrument]:
    """Activos que se pueden seguir en directo: sin cripto y operables en IBKR, como mucho ``max_lines``."""
    out: list[Instrument] = []
    for instrument in universe:
        if instrument.asset_class is AssetClass.CRYPTO:
            continue  # decisión #34: por ahora sin cripto
        try:
            instrument_to_contract(instrument, base_currency=base_currency, crypto_exchange="")
        except UnsupportedInstrumentError:
            continue
        out.append(instrument)
    return out[: max(0, min(max_lines, MAX_FREE_LINES))]


class IbkrQuoteFeed:
    """Mantiene una línea de datos por activo y devuelve el último precio y volumen de cada una."""

    def __init__(
        self,
        client: QuoteClient,
        universe: Sequence[Instrument],
        *,
        base_currency: str = "USD",
        max_lines: int = MAX_FREE_LINES,
    ) -> None:
        self._client = client
        self.instruments = tuple(streamable(universe, base_currency=base_currency, max_lines=max_lines))
        self.skipped = tuple(i for i in universe if i not in self.instruments)  # cripto, no operables o sobre el tope
        self._contracts = {
            i: instrument_to_contract(i, base_currency=base_currency, crypto_exchange="") for i in self.instruments
        }
        self._subscribed: set[Instrument] = set()

    def quotes(self, now: datetime) -> Mapping[Instrument, LiveQuote]:
        out: dict[Instrument, LiveQuote] = {}
        for instrument, contract in self._contracts.items():
            if instrument not in self._subscribed:
                try:
                    self._client.subscribe_quote(contract)
                except Exception as exc:  # IBKR sin datos para este activo: se reintenta en el siguiente ciclo
                    log.debug("sin línea de datos para %s: %s", instrument.symbol, exc)
                    continue
                self._subscribed.add(instrument)
            try:
                tick = self._client.read_tick(contract)
            except Exception as exc:
                log.debug("lectura de %s fallida: %s", instrument.symbol, exc)
                continue
            if tick is None:  # el cliente ya no tiene la línea (reconexión): se vuelve a abrir en el siguiente ciclo
                self._subscribed.discard(instrument)
                continue
            if tick.price is None or not tick.price > 0:
                continue
            volume = tick.day_volume if tick.day_volume is not None and tick.day_volume >= 0 else 0.0
            out[instrument] = LiveQuote(instrument, tick.price, volume, now, tick.source)
        return out

    def close(self) -> None:
        for instrument in list(self._subscribed):
            try:
                self._client.unsubscribe_quote(self._contracts[instrument])
            except Exception as exc:  # al cerrar no importa
                log.debug("no se pudo cerrar la línea de %s: %s", instrument.symbol, exc)
        self._subscribed.clear()
