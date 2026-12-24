"""Consulta periódica: pide noticias, las graba con su hora de llegada, las clasifica y devuelve las importantes.

``poll_once`` hace UNA pasada (los tests la llaman con reloj y clientes falsos). ``run_polling`` la repite cada
``poll`` hasta que ``should_stop`` lo diga; los errores del proveedor se anotan y no tumban el bucle.
Finnhub gratis: 60 llamadas/min; ``FinnhubNewsClient`` hace una por símbolo y reparte los símbolos por turnos (10 por
pasada), así que con 5 min de intervalo nunca se acerca al límite.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta

from core.contracts import Instrument
from events.live.important import ImportantNews, important_news
from events.news.classifier import NewsClassifier, classify_pending
from events.news.client import NewsClient, record_news
from events.news.store import NewsStore


def poll_once(
    clients: Sequence[NewsClient],
    store: NewsStore,
    classifier: NewsClassifier,
    instruments: Mapping[str, Instrument],
    *,
    now: datetime,
    clock: Callable[[], datetime],
    since: datetime | None = None,
    min_importance: float = 0.6,
    max_age: timedelta = timedelta(minutes=120),
    errors: list[str] | None = None,
) -> list[ImportantNews]:
    """Una pasada. Devuelve las noticias importantes NUEVAS desde ``since`` (cursor de quien llama)."""
    for client in clients:
        try:
            record_news(client, store, now=now)
        except Exception as exc:  # noqa: BLE001 - un proveedor caído no debe parar a los demás
            if errors is not None:
                errors.append(f"{type(client).__name__}: {type(exc).__name__}")
    classify_pending(store, classifier, clock=clock)
    return important_news(
        store, instruments, as_of=clock(), since=since, min_importance=min_importance, max_age=max_age
    )


def run_polling(
    step: Callable[[], object],
    *,
    interval: timedelta,
    sleep: Callable[[float], None],
    should_stop: Callable[[], bool],
) -> int:
    """Repite ``step`` cada ``interval``. Devuelve cuántas pasadas hizo."""
    if interval <= timedelta(0):
        raise ValueError("interval debe ser positivo")
    runs = 0
    while not should_stop():
        step()
        runs += 1
        if should_stop():
            break
        sleep(interval.total_seconds())
    return runs
