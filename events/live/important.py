"""«Noticia importante» como evento para que S34 dispare una decisión extra entre velas.

API para S34 (solo lee lo guardado en ``NewsStore``; no llama a la red ni a Claude):

    important_news(store, instruments, *, as_of, since=None, settings_min=0.6, max_age=timedelta(minutes=120))
        -> list[ImportantNews]

- ``as_of``: «ahora». Solo salen noticias con ``detected_at <= as_of`` (``detected_at = max(received_at,
  classified_at)``, la misma regla que ``NewsEventSource``): nunca se ve el futuro.
- ``since``: cursor de S34. Con ``since`` solo salen las detectadas DESPUÉS (``detected_at > since``), así cada noticia
  dispara una vez. S34 guarda ``max(n.detected_at)`` de lo recibido y lo pasa en la siguiente llamada.
- ``ImportantNews.assets``: un ``AssetReaction`` por activo del universo afectado (importancia y sentido: LONG =
  noticia positiva, SHORT = negativa, FLAT = neutra/dudosa). ``market_wide=True`` (sin tickers: macro, geopolítica)
  afecta a todo el universo y ``assets`` queda vacío.
- ``ImportantNewsSource.events(as_of=)`` cumple ``EventSource`` y las devuelve como ``MarketEvent`` (categoría de la
  noticia, ``impact = urgency = importance``, ``expected_direction = FLAT`` como en ``NewsEventSource``).

El sentido es una pista para explicar y para el director; la decisión de operar sigue siendo del ML y de ``risk/``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from core.contracts import Direction, Instrument, MarketEvent
from events.news.source import NewsEventSource
from events.news.store import NewsStore

_DIRECTION = {"positiva": Direction.LONG, "negativa": Direction.SHORT, "neutra": Direction.FLAT}


@dataclass(frozen=True, slots=True)
class AssetReaction:
    instrument: Instrument
    direction: Direction  # sentido esperado para ESTE activo según la clasificación
    importance: float  # 0..1


@dataclass(frozen=True, slots=True)
class ImportantNews:
    news_id: str
    provider: str
    headline: str
    detected_at: datetime
    category: str
    importance: float
    confidence: float
    market_wide: bool
    assets: tuple[AssetReaction, ...]
    classifier: str  # "<model_id>/<prompt_version>" para auditar

    @property
    def event_id(self) -> str:
        return f"noticia:{self.provider}:{self.news_id}"


def important_news(
    store: NewsStore,
    instruments: Mapping[str, Instrument],
    *,
    as_of: datetime,
    since: datetime | None = None,
    min_importance: float = 0.6,
    max_age: timedelta = timedelta(minutes=120),
) -> list[ImportantNews]:
    """Noticias importantes detectadas hasta ``as_of`` (ver docstring del módulo). Orden: detected_at, news_id."""
    if not 0.0 <= min_importance <= 1.0 or max_age <= timedelta(0):
        raise ValueError("min_importance en [0, 1] y max_age > 0")
    clock = NewsEventSource(store, instruments)
    out: list[ImportantNews] = []
    for stored in clock.recent(as_of, max_age):
        cls = stored.classification
        if cls is None or not cls.valid or cls.severity < min_importance:
            continue
        detected = clock.detected_at(stored)
        if detected > as_of or as_of - detected > max_age or (since is not None and detected <= since):
            continue
        direction = _DIRECTION.get(cls.direction, Direction.FLAT)
        if cls.tickers:
            known = [instruments[t] for t in dict.fromkeys(cls.tickers) if t in instruments]
            if not known:
                continue  # nombra activos que no operamos: no afecta a nada (igual que NewsEventSource)
            assets = tuple(AssetReaction(i, direction, cls.severity) for i in known)
        else:
            assets = ()
        out.append(
            ImportantNews(
                news_id=stored.item.news_id,
                provider=stored.item.provider,
                headline=stored.item.headline,
                detected_at=detected,
                category=cls.category,
                importance=cls.severity,
                confidence=cls.confidence,
                market_wide=not cls.tickers,
                assets=assets,
                classifier=f"{cls.model_id}/{cls.prompt_version}",
            )
        )
    return sorted(out, key=lambda n: (n.detected_at, n.news_id))


class ImportantNewsSource:
    """``EventSource`` con solo las noticias importantes (no está en modo sombra: la activa quien la construya)."""

    def __init__(
        self,
        store: NewsStore,
        instruments: Mapping[str, Instrument],
        *,
        min_importance: float = 0.6,
        max_age: timedelta = timedelta(minutes=120),
    ) -> None:
        self._store = store
        self._instruments = dict(instruments)
        self._min = min_importance
        self._max_age = max_age

    def events(self, *, as_of: datetime) -> Sequence[MarketEvent]:
        out: list[MarketEvent] = []
        for news in important_news(
            self._store, self._instruments, as_of=as_of, min_importance=self._min, max_age=self._max_age
        ):
            out.append(
                MarketEvent(
                    event_id=news.event_id,
                    detected_at=news.detected_at,
                    category=news.category,
                    instruments=tuple(a.instrument for a in news.assets),
                    impact=news.importance,
                    expected_direction=Direction.FLAT,
                    urgency=news.importance,
                    confidence=news.confidence,
                    summary=f"[IMPORTANTE] {news.headline} ({news.classifier})",
                )
            )
        return out
