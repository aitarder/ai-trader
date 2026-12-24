"""Precios «en directo» gratis de Yahoo para el análisis entre velas (S34), sin suscripción de datos de IBKR.

Sin suscripción de datos de EE. UU., IBKR no da ticks a la cuenta paper (error 10197 o nada, ni en diferido). Yahoo da
gratis velas de 1 minuto casi al momento para las acciones de EE. UU.: aquí se pide la de hoy de todos los activos en
UNA llamada (``yfinance.download``) y se toma el último cierre y la suma del volumen del día. Cumple el mismo
``QuoteFeed`` que ``IbkrQuoteFeed``, así que ``LiveAnalysis`` no cambia.

- Como mucho una descarga cada ``min_interval_s`` (60 s por defecto): entre medias devuelve lo último que tiene, con
  su hora real (``at``), para no inventar movimiento.
- Un fallo nunca lanza: el activo se queda sin precio ese ciclo y el motor sigue con sus velas.
- ``fetcher`` se puede cambiar en los tests (sin red).
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from core.contracts import AssetClass, Instrument
from execution.live_quotes import LiveQuote

log = logging.getLogger(__name__)

# (símbolos, ahora) → símbolo → (último precio, volumen del día); los que no vengan se quedan sin precio.
Fetcher = Callable[[Sequence[str], datetime], Mapping[str, tuple[float, float]]]


def yahoo_last_minute(symbols: Sequence[str], now: datetime) -> dict[str, tuple[float, float]]:
    """Última vela de 1 min de hoy y volumen del día de cada símbolo, en una sola descarga de ``yfinance``.

    Hasta la primera vela de hoy, Yahoo devuelve la sesión ANTERIOR entera: ese símbolo se queda sin precio (con el
    cierre de ayer como precio de ahora, cada hueco de apertura parecía un salto de un minuto a otro)."""
    import yfinance

    frame: Any = yfinance.download(
        list(symbols),
        period="1d",
        interval="1m",
        group_by="ticker",
        auto_adjust=False,
        prepost=False,
        threads=True,
        progress=False,
    )
    out: dict[str, tuple[float, float]] = {}
    if frame is None or getattr(frame, "empty", True):
        return out
    for symbol in symbols:
        try:
            try:
                part = frame[symbol]
            except KeyError:
                if len(symbols) != 1:
                    continue
                part = frame  # un solo símbolo: algunas versiones de yfinance no lo agrupan
            closes = part["Close"].dropna()
            if closes.empty:
                continue
            last = closes.index[-1]
            if last.date() != now.astimezone(last.tzinfo).date():
                continue
            volume = float(part["Volume"].fillna(0).sum())
            out[symbol] = (float(closes.iloc[-1]), volume)
        except (KeyError, IndexError, ValueError, TypeError):
            continue
    return out


class YahooQuoteFeed:
    """Último precio y volumen del día de cada activo (sin cripto), refrescados como mucho cada ``min_interval_s``."""

    def __init__(
        self,
        universe: Sequence[Instrument],
        *,
        max_lines: int = 100,
        min_interval_s: float = 60.0,
        fetcher: Fetcher | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        stocks = [i for i in universe if i.asset_class is not AssetClass.CRYPTO]
        self.instruments = tuple(stocks[: max(0, max_lines)])
        self.skipped = tuple(i for i in universe if i not in self.instruments)
        self._fetch = fetcher or yahoo_last_minute
        self._min_interval = min_interval_s
        self._monotonic = monotonic
        self._last_fetch: float | None = None
        self._cache: dict[Instrument, LiveQuote] = {}

    def quotes(self, now: datetime) -> Mapping[Instrument, LiveQuote]:
        clock = self._monotonic()
        if self._last_fetch is not None and clock - self._last_fetch < self._min_interval:
            return dict(self._cache)
        self._last_fetch = clock
        if not self.instruments:
            return {}
        try:
            rows = self._fetch([i.symbol for i in self.instruments], now)
        except Exception as exc:  # sin red o Yahoo caído: se sigue con lo último y se reintenta al siguiente minuto
            log.debug("Yahoo no dio precios: %s", exc)
            return dict(self._cache)
        for instrument in self.instruments:
            row = rows.get(instrument.symbol)
            if row is None:
                continue
            price, volume = row
            if not (math.isfinite(price) and price > 0):
                continue
            volume = volume if math.isfinite(volume) and volume >= 0 else 0.0
            self._cache[instrument] = LiveQuote(instrument, price, volume, now, "yahoo")
        return dict(self._cache)

    def close(self) -> None:
        """Nada que cerrar (sin líneas abiertas); existe para que el motor la trate igual que ``IbkrQuoteFeed``."""
