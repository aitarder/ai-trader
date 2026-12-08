"""Precios de cripto en tiempo real, gratis y sin clave, de las APIs públicas de los exchanges.

Solo para VALORAR posiciones (equity, drawdown, pérdida diaria) cuando IBKR no da datos a la cuenta paper
(p. ej. error 10197: la cuenta real tiene una sesión abierta en otro sitio). Las órdenes siguen yendo por IBKR y
las decisiones del motor siguen usando las velas de ``data/``.

Orden: Coinbase Exchange y, si falla, Kraken. Las dos cotizan contra USD (no USDT), igual que la cripto de IBKR
(PAXOS/ZEROHASH). Binance no se usa: cotiza contra USDT y bloquea algunas regiones.

- Coinbase: ``GET https://api.exchange.coinbase.com/products/BTC-USD/ticker`` → ``{"price": "91500.12", ...}``.
- Kraken: ``GET https://api.kraken.com/0/public/Ticker?pair=XBTUSD`` → ``{"error": [], "result": {"XXBTZUSD":
  {"c": ["91500.1", "0.01"], ...}}}`` (``c`` = último precio negociado). Kraken llama ``XBT`` al bitcoin.

Sin red o con respuesta rara devuelve ``None`` y quien llama sigue con IBKR (diferido o último cierre). Un fallo
nunca lanza: valorar con un precio algo viejo es mejor que parar el paso.
"""

from __future__ import annotations

import json
import logging
import math
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

COINBASE = "coinbase"
KRAKEN = "kraken"
_TIMEOUT_S = 5.0
_CACHE_S = 15.0  # varias llamadas en el mismo paso (state, cierre, stop) no repiten la petición
_KRAKEN_NAMES = {"BTC": "XBT", "DOGE": "XDG"}


@dataclass(frozen=True, slots=True)
class PublicQuote:
    """Último precio de un par y de dónde salió (``coinbase`` o ``kraken``)."""

    price: float
    source: str


def fetch_json(url: str) -> Any:
    """GET de un JSON público (sin clave). Lanza si no hay red o la respuesta no es JSON."""
    request = urllib.request.Request(url, headers={"User-Agent": "ai-trader", "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as response:  # noqa: S310 - URL fija https
        return json.loads(response.read().decode("utf-8"))


def _positive(value: object) -> float | None:
    try:
        out = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) and out > 0 else None


class PublicCryptoPrices:
    """Precio en vivo de un par cripto (``BTC``/``USD``) desde Coinbase y, si falla, Kraken."""

    def __init__(
        self,
        fetch: Callable[[str], Any] = fetch_json,
        *,
        clock: Callable[[], float] = time.monotonic,
        cache_seconds: float = _CACHE_S,
    ) -> None:
        self._fetch = fetch
        self._clock = clock
        self._cache_seconds = cache_seconds
        self._cache: dict[str, tuple[float, PublicQuote]] = {}

    def quote(self, base: str, quote: str) -> PublicQuote | None:
        """Último precio de ``base``/``quote`` o ``None`` si ninguna API responde bien."""
        pair = f"{base.upper()}-{quote.upper()}"
        cached = self._cache.get(pair)
        now = self._clock()
        if cached is not None and now - cached[0] < self._cache_seconds:
            return cached[1]
        for source, getter in ((COINBASE, self._coinbase), (KRAKEN, self._kraken)):
            try:
                price = getter(base.upper(), quote.upper())
            except Exception as exc:  # red, HTTP 4xx/5xx, JSON roto: se prueba la siguiente
                log.debug("precio público de %s en %s no disponible: %s", pair, source, exc)
                continue
            if price is not None:
                result = PublicQuote(price, source)
                self._cache[pair] = (now, result)
                return result
        return None

    def _coinbase(self, base: str, quote: str) -> float | None:
        data = self._fetch(f"https://api.exchange.coinbase.com/products/{base}-{quote}/ticker")
        return _positive(data.get("price")) if isinstance(data, dict) else None

    def _kraken(self, base: str, quote: str) -> float | None:
        name = _KRAKEN_NAMES.get(base, base)
        data = self._fetch(f"https://api.kraken.com/0/public/Ticker?pair={name}{quote}")
        if not isinstance(data, dict) or data.get("error"):
            return None
        result = data.get("result")
        if not isinstance(result, dict) or len(result) != 1:
            return None
        (ticker,) = result.values()
        last = ticker.get("c") if isinstance(ticker, dict) else None
        return _positive(last[0]) if isinstance(last, list) and last else None
