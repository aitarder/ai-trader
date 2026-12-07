"""Clientes de noticias (fuente gratuita) detrás de un ``Protocol``. Los tests usan un cliente falso: sin red."""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Protocol

from events.news.store import NewsItem, NewsStore


class NewsClient(Protocol):
    """Devuelve las noticias que el proveedor ofrece ahora (``since`` = pista de cuánto mirar atrás)."""

    def fetch(self, *, since: datetime) -> Sequence[NewsItem]: ...


def record_news(client: NewsClient, store: NewsStore, *, now: datetime, lookback: timedelta = timedelta(days=1)) -> int:
    """Pide noticias y las graba con ``received_at = now``. Devuelve cuántas eran nuevas.

    Si el proveedor falla (red, clave) la excepción sube: quien llama decide; no se inventa nada.
    """
    new = 0
    for item in client.fetch(since=now - lookback):
        new += store.add(item, now)
    return new


def _http_get(url: str) -> str:  # pragma: no cover - red real, nunca en tests
    with urllib.request.urlopen(url, timeout=20) as response:  # noqa: S310 - URL https fija del proveedor
        return str(response.read().decode("utf-8"))


class FinnhubNewsClient:
    """Noticias de empresa de Finnhub (nivel gratuito). La clave se lee SOLO de la variable de entorno ``key_env``.

    Sin clave (o sin símbolos) ``fetch`` devuelve ``[]``. ``http_get`` es inyectable para tests.
    PENDIENTE: no se ha probado contra la API real (sin red en el desarrollo); revisar campos al activarlo.
    """

    provider = "finnhub"

    def __init__(
        self, symbols: Sequence[str], *, key_env: str = "FINNHUB_API_KEY", http_get: Callable[[str], str] = _http_get
    ) -> None:
        self._symbols = tuple(symbols)
        self._key_env = key_env
        self._http_get = http_get

    def fetch(self, *, since: datetime) -> list[NewsItem]:
        key = os.environ.get(self._key_env)
        if not key:
            return []
        out: list[NewsItem] = []
        for symbol in self._symbols:
            query = urllib.parse.urlencode(
                {
                    "symbol": symbol,
                    "from": since.astimezone(UTC).date().isoformat(),
                    "to": datetime.now(UTC).date().isoformat(),
                    "token": key,
                }
            )
            rows = json.loads(self._http_get(f"https://finnhub.io/api/v1/company-news?{query}"))
            for row in rows:
                if not row.get("headline") or "id" not in row or "datetime" not in row:
                    continue
                out.append(
                    NewsItem(
                        news_id=f"{symbol}:{row['id']}",
                        provider=self.provider,
                        published_at=datetime.fromtimestamp(int(row["datetime"]), UTC),
                        headline=str(row["headline"]),
                        summary=str(row.get("summary", "")),
                        symbols=(symbol,),
                        url=str(row.get("url", "")),
                    )
                )
        return out
