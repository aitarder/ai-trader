"""Precios «en directo» gratis de Yahoo para el análisis entre velas (S34), sin suscripción de datos de IBKR.

Sin suscripción de datos de EE. UU., IBKR no da ticks a la cuenta paper (error 10197 o nada, ni en diferido). Yahoo da
gratis velas de 1 minuto casi al momento para las acciones de EE. UU.: aquí se pide la de hoy de todos los activos en
UNA llamada (``yfinance.download``) y se toma el último cierre y la suma del volumen del día. Cumple el mismo
``QuoteFeed`` que ``IbkrQuoteFeed``, así que ``LiveAnalysis`` no cambia.

- Como mucho una descarga cada ``min_interval_s`` (60 s por defecto): entre medias devuelve lo último que tiene.
- ``at`` es la hora real del precio (el final de su vela), no la de la descarga: a veces Yahoo contesta con las velas
  paradas en un minuto, y hasta la primera vela del día da la sesión ANTERIOR entera. ``LiveAnalysis`` no usa lo viejo.
- Un fallo nunca lanza: el activo se queda sin precio ese ciclo y el motor sigue con sus velas. Si Yahoo no contesta
  (``download_table``), no se le vuelve a preguntar en ``HUNG_PAUSE_S``: cada intento detiene el bucle del motor.
- ``fetcher`` se puede cambiar en los tests (sin red).
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta

from core.contracts import AssetClass, Instrument
from data.models import DataSourceUnavailableError
from data.sources.yahoo import download_table
from execution.live_quotes import LiveQuote

log = logging.getLogger(__name__)

# símbolos → símbolo → (último precio, volumen de su día, final de su vela); los que no vengan se quedan sin precio.
Fetcher = Callable[[Sequence[str]], Mapping[str, tuple[float, float, datetime]]]
HUNG_PAUSE_S = 600.0


def yahoo_last_minute(symbols: Sequence[str]) -> dict[str, tuple[float, float, datetime]]:
    """Última vela de 1 min y volumen de su día de cada símbolo, en una sola descarga de ``yfinance``."""
    frame = download_table(symbols, period="1d", interval="1m", prepost=False)
    out: dict[str, tuple[float, float, datetime]] = {}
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
            until = datetime.fromtimestamp(closes.index[-1].timestamp(), UTC) + timedelta(minutes=1)
            out[symbol] = (float(closes.iloc[-1]), float(part["Volume"].fillna(0).sum()), until)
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
            rows = self._fetch([i.symbol for i in self.instruments])
        except DataSourceUnavailableError as exc:
            log.warning("precios en directo de Yahoo en pausa %d min: %s", HUNG_PAUSE_S // 60, exc)
            self._last_fetch = clock + HUNG_PAUSE_S
            return dict(self._cache)
        except Exception as exc:  # sin red o Yahoo caído: se sigue con lo último y se reintenta al siguiente minuto
            log.debug("Yahoo no dio precios: %s", exc)
            return dict(self._cache)
        for instrument in self.instruments:
            row = rows.get(instrument.symbol)
            if row is None:
                continue
            price, volume, until = row
            if not (math.isfinite(price) and price > 0):
                continue
            volume = volume if math.isfinite(volume) and volume >= 0 else 0.0
            self._cache[instrument] = LiveQuote(instrument, price, volume, min(until, now), "yahoo")
        return dict(self._cache)

    def close(self) -> None:
        """Nada que cerrar (sin líneas abiertas); existe para que el motor la trate igual que ``IbkrQuoteFeed``."""
