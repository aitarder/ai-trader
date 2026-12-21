"""Noticias (bloque C15): grabar, clasificar con Claude Haiku y entregar ``MarketEvent`` en modo sombra.

Piezas (todas sin red salvo los clientes reales, que nunca se usan en tests):
- ``store.NewsStore``: almacén SQLite de noticias (con ``received_at``) y de sus clasificaciones.
- ``client.NewsClient`` (Protocol), ``FinnhubNewsClient`` e ``IbkrNewsClient`` (gratis, por la conexión de IBKR):
  de dónde llegan las noticias.
- ``classifier.NewsClassifier`` (Protocol), ``HaikuClassifier`` y ``classify_pending``: clasifican una sola vez.
- ``source.NewsEventSource``: cumple ``core.interfaces.EventSource`` leyendo SOLO lo guardado.
"""

from events.news.classifier import (
    CATEGORIES,
    ClassificationUnavailableError,
    HaikuClassifier,
    LLMClient,
    NewsClassifier,
    classify_pending,
    make_anthropic_llm,
    prompt_version,
)
from events.news.client import (
    IBKR_FREE_PROVIDERS,
    FinnhubNewsClient,
    IbkrHeadline,
    IbkrNewsApi,
    IbkrNewsClient,
    NewsClient,
    record_news,
)
from events.news.settings import NewsSettings, load_news_settings
from events.news.source import NewsEventSource
from events.news.store import NewsClassification, NewsItem, NewsStore

__all__ = [
    "CATEGORIES",
    "IBKR_FREE_PROVIDERS",
    "ClassificationUnavailableError",
    "FinnhubNewsClient",
    "HaikuClassifier",
    "IbkrHeadline",
    "IbkrNewsApi",
    "IbkrNewsClient",
    "LLMClient",
    "NewsClassification",
    "NewsClassifier",
    "NewsClient",
    "NewsEventSource",
    "NewsItem",
    "NewsSettings",
    "NewsStore",
    "classify_pending",
    "load_news_settings",
    "make_anthropic_llm",
    "prompt_version",
    "record_news",
]
