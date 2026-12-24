"""Clientes de noticias (fuente gratuita) detrás de un ``Protocol``. Los tests usan un cliente falso: sin red."""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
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


def _next_batch(symbols: tuple[str, ...], cursor: int, size: int) -> tuple[tuple[str, ...], int]:
    """Los ``size`` símbolos que tocan desde ``cursor`` (dando la vuelta) y el cursor de la siguiente pasada."""
    n = len(symbols)
    if n <= size:
        return symbols, 0
    return tuple(symbols[(cursor + i) % n] for i in range(size)), (cursor + size) % n


class FinnhubNewsClient:
    """Noticias de empresa de Finnhub (nivel gratuito). La clave se lee SOLO de la variable de entorno ``key_env``.

    Sin clave (o sin símbolos) ``fetch`` devuelve ``[]``. ``http_get`` es inyectable para tests.

    Hace una llamada por símbolo, así que cada ``fetch`` pide como mucho ``symbols_per_fetch`` símbolos, por turnos
    (como ``IbkrNewsClient``): con 100 símbolos, 10 por pasada y una pasada cada 5 min, cada uno se mira cada ~50 min.
    Con los 100 seguidos el motor quedaba parado y se pasaba el límite gratis (60 llamadas/min). Un símbolo que falla
    se salta; tras dos fallos seguidos (Finnhub caído o límite agotado) la pasada se corta. Si no contesta ninguno,
    la excepción sube, sin la URL (lleva la clave).
    PENDIENTE: no se ha probado contra la API real (sin red en el desarrollo); revisar campos al activarlo.
    """

    provider = "finnhub"

    def __init__(
        self,
        symbols: Sequence[str],
        *,
        key_env: str = "FINNHUB_API_KEY",
        http_get: Callable[[str], str] = _http_get,
        symbols_per_fetch: int = 10,
    ) -> None:
        if symbols_per_fetch < 1:
            raise ValueError("symbols_per_fetch debe ser al menos 1")
        self._symbols = tuple(dict.fromkeys(symbols))
        self._key_env = key_env
        self._http_get = http_get
        self._per_fetch = symbols_per_fetch
        self._cursor = 0

    def fetch(self, *, since: datetime) -> list[NewsItem]:
        key = os.environ.get(self._key_env)
        if not key:
            return []
        out: list[NewsItem] = []
        batch, self._cursor = _next_batch(self._symbols, self._cursor, self._per_fetch)
        failures: list[str] = []
        answered = False
        in_a_row = 0
        for symbol in batch:
            query = urllib.parse.urlencode(
                {
                    "symbol": symbol,
                    "from": since.astimezone(UTC).date().isoformat(),
                    "to": datetime.now(UTC).date().isoformat(),
                    "token": key,
                }
            )
            try:
                rows = json.loads(self._http_get(f"https://finnhub.io/api/v1/company-news?{query}"))
            except Exception as exc:  # noqa: BLE001 - un símbolo que falla no tapa a los demás
                failures.append(f"{symbol}: {type(exc).__name__}")
                in_a_row += 1
                if in_a_row >= 2:
                    break  # seguir serían hasta 20 s de espera por símbolo con el motor parado
                continue
            answered, in_a_row = True, 0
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
        if failures and not answered:
            raise RuntimeError("Finnhub no dio noticias de ningún símbolo: " + "; ".join(failures))
        return out


# ---------------------------------------------------------------------------------------------------- IBKR


IBKR_FREE_PROVIDERS: tuple[str, ...] = ("BRFUPDN", "BRFG", "DJNL")
"""Proveedores gratis por la API de IBKR: subidas/bajadas de analistas, columnas de mercado y Dow Jones."""

_IBKR_META = re.compile(r"^\s*\{([^}]*)\}\s*")


@dataclass(frozen=True, slots=True)
class IbkrHeadline:
    """Un titular tal como lo da ``reqHistoricalNews`` (``time`` en UTC)."""

    time: datetime
    provider: str
    article_id: str
    text: str


class IbkrNewsApi(Protocol):
    """Lo mínimo que se pide a IBKR (el motor lo da con su propia conexión). Los tests usan uno falso."""

    def providers(self) -> Sequence[str]: ...

    def headlines(self, symbol: str, provider_codes: Sequence[str], count: int) -> Sequence[IbkrHeadline]: ...


def split_ibkr_headline(text: str) -> tuple[str, str]:
    """Separa la cabecera técnica de IBKR (``{A:800015:L:en:K:-0.97:C:0.97}``) del titular. Devuelve (titular, meta).

    ``K`` es la puntuación de sentimiento que añade IBKR: se guarda tal cual en el resumen para estudiarla después.
    """
    match = _IBKR_META.match(text)
    if match is None:
        return text.strip(), ""
    return text[match.end() :].strip(), match.group(1)


class IbkrNewsClient:
    """Titulares gratis de IBKR (BRFUPDN, BRFG, DJNL) por la conexión que ya tiene el motor. Sin claves.

    - Cada ``fetch`` pide como mucho ``symbols_per_fetch`` símbolos, por turnos, para no frenar el bucle ni chocar con
      los límites de IBKR: con 100 símbolos, 10 por pasada y una pasada cada 5 min, cada símbolo se mira cada ~50 min.
    - Solo usa los proveedores de ``providers`` que la cuenta ve de verdad (se pregunta una vez). Si no ve ninguno,
      devuelve ``[]`` y vuelve a preguntar en la siguiente pasada.
    - Un símbolo que falla se salta; si fallan todos, la excepción sube (quien llama lo apunta y sigue). Si IBKR no
      contesta (tiempo agotado o conexión caída) la pasada se corta ahí.
    - ``connect`` (opcional) se llama una vez al empezar cada pasada, para abrir la conexión si no la hay. Si lanza,
      falla la pasada entera sin probar símbolo a símbolo. Después, si la api dice que no está conectada
      (``ready()``, opcional), no se pide nada.
    - Point-in-time: ``published_at`` es la hora de IBKR; la que cuenta es ``received_at``, que pone el almacén.
      El histórico de IBKR es corto (una caché de titulares recientes): no sirve para backtest, hay que grabar en vivo.
    """

    provider = "ibkr"

    def __init__(
        self,
        api: IbkrNewsApi,
        symbols: Sequence[str],
        *,
        providers: Sequence[str] = IBKR_FREE_PROVIDERS,
        symbols_per_fetch: int = 10,
        headlines_per_symbol: int = 10,
        connect: Callable[[], None] | None = None,
    ) -> None:
        if symbols_per_fetch < 1 or not 1 <= headlines_per_symbol <= 300:
            raise ValueError("symbols_per_fetch >= 1 y headlines_per_symbol entre 1 y 300")
        self._api = api
        self._symbols = tuple(dict.fromkeys(symbols))
        self._wanted = tuple(providers)
        self._per_fetch = symbols_per_fetch
        self._count = headlines_per_symbol
        self._connect = connect
        self._cursor = 0
        self._codes: tuple[str, ...] | None = None

    @property
    def provider_codes(self) -> tuple[str, ...]:
        """Proveedores en uso (vacío hasta la primera pasada o si la cuenta no ve ninguno)."""
        return self._codes or ()

    def _batch(self) -> tuple[str, ...]:
        batch, self._cursor = _next_batch(self._symbols, self._cursor, self._per_fetch)
        return batch

    def fetch(self, *, since: datetime) -> list[NewsItem]:
        if not self._symbols:
            return []
        if self._connect is not None:
            self._connect()
        ready = getattr(self._api, "ready", None)
        if callable(ready) and not ready():
            return []  # sin conexión no es un fallo de las noticias: se mira en la siguiente pasada
        if not self._codes:
            available = set(self._api.providers())
            self._codes = tuple(c for c in self._wanted if c in available)
            if not self._codes:
                return []
        by_id: dict[str, NewsItem] = {}
        batch = self._batch()
        failures: list[str] = []
        answered = False
        silent = 0  # símbolos seguidos sin respuesta
        for symbol in batch:
            try:
                rows = self._api.headlines(symbol, self._codes, self._count)
            except Exception as exc:  # noqa: BLE001 - un símbolo que falla no tapa a los demás
                failures.append(f"{symbol}: {type(exc).__name__}: {exc}")
                silent = silent + 1 if isinstance(exc, TimeoutError | ConnectionError) else 0
                if silent >= 2:
                    break  # IBKR no contesta: seguir serían 10 s de espera por símbolo con el motor parado
                continue
            answered, silent = True, 0
            for row in rows:
                if row.time < since:
                    continue
                headline, meta = split_ibkr_headline(row.text)
                if not headline or not row.article_id:
                    continue
                news_id = f"{row.provider}:{row.article_id}"
                previous = by_id.get(news_id)
                if previous is not None:  # el mismo artículo para varios símbolos: se juntan
                    if symbol not in previous.symbols:
                        by_id[news_id] = replace(previous, symbols=(*previous.symbols, symbol))
                    continue
                by_id[news_id] = NewsItem(
                    news_id=news_id,
                    provider=self.provider,
                    published_at=row.time,
                    headline=headline,
                    summary=f"[{row.provider}] {meta}".strip() if meta else f"[{row.provider}]",
                    symbols=(symbol,),
                )
        if failures and not answered:
            raise RuntimeError("IBKR no dio noticias de ningún símbolo: " + "; ".join(failures[:3]))
        return list(by_id.values())
