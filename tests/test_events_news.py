"""Tests de las noticias (bloque C15): almacén, cliente, clasificador Haiku (falso) y fuente de eventos. Sin red."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Direction, Instrument
from core.interfaces import EventSource
from events.news import (
    ClassificationUnavailableError,
    FinnhubNewsClient,
    HaikuClassifier,
    NewsClassification,
    NewsEventSource,
    NewsItem,
    NewsStore,
    classify_pending,
    load_news_settings,
    prompt_version,
    record_news,
)
from events.news.store import StoredNews

T0 = datetime(2026, 8, 3, 14, 0, tzinfo=UTC)
AAPL = Instrument("AAPL", AssetClass.STOCK, exchange="NASDAQ")
INSTRUMENTS = {"AAPL": AAPL}


def item(news_id: str = "1", published: datetime = T0, headline: str = "AAPL recibe una demanda", symbols=("AAPL",)):  # type: ignore[no-untyped-def]
    return NewsItem(news_id, "fake", published, headline, "Resumen de AAPL", tuple(symbols))


def answer(**over: object) -> str:
    data = {
        "tickers": ["AAPL"],
        "category": "litigio",
        "severity": 0.8,
        "direction": "negativa",
        "is_scheduled": False,
        "novelty": "nueva",
        "confidence": 0.7,
    }
    return json.dumps(data | over)


class FakeLLM:
    def __init__(self, responses: Sequence[str | Exception]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, object]] = []

    def complete(self, *, model_id: str, system: str, user: str, max_tokens: int) -> str:
        self.calls.append({"model_id": model_id, "system": system, "user": user, "max_tokens": max_tokens})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


class FakeClient:
    def __init__(self, items: Sequence[NewsItem]) -> None:
        self.items = items
        self.since: datetime | None = None

    def fetch(self, *, since: datetime) -> Sequence[NewsItem]:
        self.since = since
        return self.items


def classified_store(
    received: datetime | None = T0 + timedelta(minutes=5), classified: datetime | None = None
) -> NewsStore:
    store = NewsStore()
    store.add(item(), received)
    llm = FakeLLM([answer()])
    clock_value = classified or T0 + timedelta(minutes=10)
    classify_pending(store, HaikuClassifier(llm), clock=lambda: clock_value)
    return store


# --- almacén y cliente ---


def test_store_keeps_first_received_at_and_ignores_duplicates() -> None:
    store = NewsStore()
    assert store.add(item(), T0 + timedelta(minutes=1))
    assert not store.add(item(), T0 + timedelta(hours=9))  # el proveedor repite la noticia
    assert store.count() == 1
    assert store.unclassified()[0].news_id == "1"
    stored = classified_store().classified()[0]
    assert stored.received_at == T0 + timedelta(minutes=5)


def test_store_requires_utc_and_persists_on_disk(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        NewsStore().add(item(), datetime(2026, 8, 3, 14, 0))
    path = tmp_path / "var" / "news.sqlite"
    first = NewsStore(path)
    first.add(item(), T0)
    first.close()
    assert NewsStore(path).count() == 1


def test_record_news_stamps_received_at_with_now() -> None:
    client = FakeClient([item("1"), item("2")])
    store = NewsStore()
    now = T0 + timedelta(hours=1)
    assert record_news(client, store, now=now) == 2
    assert record_news(client, store, now=now + timedelta(hours=1)) == 0
    assert client.since == now + timedelta(hours=1) - timedelta(days=1)
    assert store.count() == 2


def test_finnhub_client_without_key_returns_nothing_and_never_hits_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)

    def boom(url: str) -> str:
        raise AssertionError("no debe haber red")

    assert FinnhubNewsClient(["AAPL"], http_get=boom).fetch(since=T0) == []


def test_finnhub_client_parses_fake_response(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINNHUB_API_KEY", "clave-falsa")
    seen: list[str] = []

    def fake_get(url: str) -> str:
        seen.append(url)
        return json.dumps(
            [{"id": 7, "datetime": int(T0.timestamp()), "headline": "AAPL sube", "summary": "s", "url": "u"}, {"id": 8}]
        )

    out = FinnhubNewsClient(["AAPL"], http_get=fake_get).fetch(since=T0)
    assert [(n.news_id, n.symbols, n.published_at) for n in out] == [("AAPL:7", ("AAPL",), T0)]
    assert "symbol=AAPL" in seen[0]


# --- clasificador ---


def test_classifier_stores_model_prompt_version_and_classified_at() -> None:
    store = NewsStore()
    store.add(item(), T0)
    llm = FakeLLM([answer()])
    clf = HaikuClassifier(llm, model_id="claude-haiku-5-5")
    assert classify_pending(store, clf, clock=lambda: T0 + timedelta(minutes=3)) == 1
    c = store.classified()[0].classification
    assert c is not None and c.valid
    assert (c.model_id, c.prompt_version, c.classified_at) == (
        "claude-haiku-5-5",
        clf.prompt_version,
        T0 + timedelta(minutes=3),
    )
    assert (c.category, c.severity, c.direction) == ("litigio", 0.8, "negativa")
    assert c.raw_response == answer() and "Titular" in c.input_text


def test_prompt_is_anonymized_and_version_changes_with_it() -> None:
    llm = FakeLLM([answer()])
    HaikuClassifier(llm).classify(item(), classified_at=T0)
    assert "AAPL" not in str(llm.calls[0]["user"]) and "EMPRESA_A" in str(llm.calls[0]["user"])
    llm2 = FakeLLM([answer()])
    HaikuClassifier(llm2, anonymize=False).classify(item(), classified_at=T0)
    assert "AAPL" in str(llm2.calls[0]["user"])
    assert prompt_version(anonymize=True) != prompt_version(anonymize=False) != prompt_version("otro prompt")


def test_the_codename_claude_answers_with_is_undone() -> None:
    """Claude solo ve EMPRESA_A y contesta EMPRESA_A: sin traducirlo, ninguna noticia de empresa era de nadie."""
    many = tuple(f"S{i}" for i in range(27))
    store = NewsStore()
    store.add(item(), T0)
    store.add(item("2", headline="S0 compra S26", symbols=many), T0)
    llm = FakeLLM([answer(tickers=["EMPRESA_A"]), answer(tickers=["EMPRESA_27", "EMPRESA_A", "EMPRESA_A", "MSFT"])])
    assert classify_pending(store, HaikuClassifier(llm), clock=lambda: T0) == 2
    assert "EMPRESA_A compra EMPRESA_27" in str(llm.calls[1]["user"])
    tickers = [n.classification.tickers for n in store.classified() if n.classification is not None]
    assert tickers == [("AAPL",), ("S26", "S0", "MSFT")]
    (event, *_) = NewsEventSource(store, INSTRUMENTS).events(as_of=T0)
    assert event.instruments == (AAPL,)


def test_live_pass_only_takes_recent_news_newest_first() -> None:
    """Con semanas de titulares grabados en sombra, encender las noticias no puede clasificarlos todos de golpe."""
    store = NewsStore()
    for days in range(1, 30):
        store.add(item(f"vieja{days}", T0 - timedelta(days=days)), T0 - timedelta(days=days))
    for minutes in (50, 10, 30):
        store.add(item(f"hace{minutes}", T0 - timedelta(minutes=minutes)), T0)
    assert len(store.unclassified()) == 32 and store.unclassified()[0].news_id == "vieja29"
    since = T0 - timedelta(hours=2)
    assert [n.news_id for n in store.unclassified(since=since)] == ["hace10", "hace30", "hace50"]
    llm = FakeLLM([answer()] * 32)
    assert classify_pending(store, HaikuClassifier(llm), clock=lambda: T0, since=since, limit=2) == 2
    assert classify_pending(store, HaikuClassifier(llm), clock=lambda: T0, since=since, limit=2) == 1
    assert len(llm.calls) == 3


def test_events_only_read_what_can_still_matter(monkeypatch: pytest.MonkeyPatch) -> None:
    """El almacén no para de crecer y se consulta en cada vuelta: solo se leen las filas de la ventana."""
    store = NewsStore()
    llm = FakeLLM([answer()] * 40)
    for days in range(40):
        when = T0 - timedelta(days=days)
        store.add(item(str(days), when), None if days == 1 else when)  # la 1 es histórica: sin hora de llegada
        classify_pending(store, HaikuClassifier(llm), clock=lambda when=when: when)  # type: ignore[misc]
    source = NewsEventSource(store, INSTRUMENTS, max_age=timedelta(hours=72))
    read: list[int] = []
    everything = store.classified

    def spy(*, since: datetime | None = None) -> list[StoredNews]:
        rows = everything(since=since)
        read.append(len(rows))
        return rows

    monkeypatch.setattr(store, "classified", spy)
    ids = [e.event_id for e in source.events(as_of=T0)]
    assert ids == ["noticia:fake:3", "noticia:fake:2", "noticia:fake:1", "noticia:fake:0"]
    assert read == [4], "de 40 noticias guardadas, solo las de los últimos 3 días"
    assert len(everything()) == 40


def test_never_reclassifies() -> None:
    store = NewsStore()
    store.add(item(), T0)
    llm = FakeLLM([answer(), answer(severity=0.1)])
    clf = HaikuClassifier(llm)
    assert classify_pending(store, clf, clock=lambda: T0) == 1
    assert classify_pending(store, clf, clock=lambda: T0 + timedelta(days=1)) == 0
    assert len(llm.calls) == 1
    first = store.classified()[0].classification
    assert first is not None and first.severity == 0.8
    with pytest.raises(ValueError, match="no se reclasifica"):
        store.save_classification(NewsClassification("1", "fake", T0, "m", "v", "", "", True))
    with pytest.raises(ValueError, match="desconocida"):
        store.save_classification(NewsClassification("zz", "fake", T0, "m", "v", "", "", True))


@pytest.mark.parametrize(
    "bad",
    [
        "no es json",
        "[]",
        answer(category="inventada"),
        answer(severity=1.5),
        answer(direction="alcista"),
        answer(tickers="AAPL"),
        json.dumps({"category": "otro"}),
        answer(is_scheduled="si"),
        answer(severity=True),
    ],
)
def test_invalid_response_is_stored_as_neutral_and_not_retried(bad: str) -> None:
    store = NewsStore()
    store.add(item(), T0)
    llm = FakeLLM([bad])
    assert classify_pending(store, HaikuClassifier(llm), clock=lambda: T0) == 1
    c = store.classified()[0].classification
    assert c is not None and not c.valid and c.severity == 0.0
    assert classify_pending(store, HaikuClassifier(llm), clock=lambda: T0) == 0  # no se reintenta
    assert NewsEventSource(store, INSTRUMENTS).events(as_of=T0 + timedelta(days=1)) == []


def test_unavailable_llm_stops_and_leaves_pending() -> None:
    store = NewsStore()
    for n in "123":
        store.add(item(n), T0)
    llm = FakeLLM([answer(), ClassificationUnavailableError("sin saldo")])
    assert classify_pending(store, HaikuClassifier(llm), clock=lambda: T0) == 1
    assert len(store.unclassified()) == 2  # lo pendiente queda sin clasificar para la próxima pasada


# --- fuente de eventos ---


def test_source_fulfils_event_source_protocol_and_shadow_has_zero_impact() -> None:
    source: EventSource = NewsEventSource(classified_store(), INSTRUMENTS)  # shadow por defecto
    (event,) = source.events(as_of=T0 + timedelta(hours=1))
    assert (event.impact, event.urgency) == (0.0, 0.0)
    assert event.category == "litigio" and event.instruments == (AAPL,) and event.expected_direction is Direction.FLAT
    assert event.confidence == 0.7 and "SOMBRA" in event.summary and "0.80" in event.summary
    assert event.event_id == "noticia:fake:1"


def test_non_shadow_uses_severity() -> None:
    (event,) = NewsEventSource(classified_store(), INSTRUMENTS, shadow=False).events(as_of=T0 + timedelta(hours=1))
    assert (event.impact, event.urgency) == (0.8, 0.8)


def test_detected_at_is_max_of_received_and_classified() -> None:
    # clasificada 3 h después de llegar: no existe para el motor hasta entonces
    store = classified_store(received=T0 + timedelta(minutes=5), classified=T0 + timedelta(hours=3))
    source = NewsEventSource(store, INSTRUMENTS)
    assert source.events(as_of=T0 + timedelta(hours=2, minutes=59)) == []
    (event,) = source.events(as_of=T0 + timedelta(hours=3))
    assert event.detected_at == T0 + timedelta(hours=3)
    # llegada posterior a la clasificación (importación): manda la llegada
    store2 = classified_store(received=T0 + timedelta(hours=5), classified=T0 + timedelta(hours=1))
    assert NewsEventSource(store2, INSTRUMENTS).events(as_of=T0 + timedelta(hours=4, minutes=59)) == []
    assert NewsEventSource(store2, INSTRUMENTS).events(as_of=T0 + timedelta(hours=5))[0].detected_at == T0 + timedelta(
        hours=5
    )


def test_without_received_at_uses_publication_plus_margin() -> None:
    store = classified_store(received=None, classified=T0 + timedelta(minutes=1))
    source = NewsEventSource(store, INSTRUMENTS, publish_margin=timedelta(hours=2))
    assert source.events(as_of=T0 + timedelta(hours=1, minutes=59)) == []
    assert source.events(as_of=T0 + timedelta(hours=2))[0].detected_at == T0 + timedelta(hours=2)


def test_events_never_exceed_as_of_and_expire() -> None:
    source = NewsEventSource(classified_store(), INSTRUMENTS, max_age=timedelta(hours=24))
    for hours in range(-5, 30):
        as_of = T0 + timedelta(hours=hours)
        assert all(e.detected_at <= as_of for e in source.events(as_of=as_of))
    assert source.events(as_of=T0 + timedelta(hours=25)) == []
    assert source.events(as_of=T0 + timedelta(hours=1))  # sigue activa dentro de la ventana
    assert source.events(as_of=T0 + timedelta(hours=1)) == source.events(as_of=T0 + timedelta(hours=1))  # reproducible


def test_unknown_tickers_are_ignored_but_market_wide_news_has_no_instruments() -> None:
    store = classified_store()
    assert NewsEventSource(store, {}).events(as_of=T0 + timedelta(days=1)) == []  # no afecta a todo el mercado
    store2 = NewsStore()
    store2.add(item("9", headline="La Fed sube tipos", symbols=()), T0)
    classify_pending(store2, HaikuClassifier(FakeLLM([answer(tickers=[], category="macro")])), clock=lambda: T0)
    (event,) = NewsEventSource(store2, {}).events(as_of=T0 + timedelta(hours=1))
    assert event.instruments == () and event.category == "macro"


def test_news_never_reaches_unclassified_items() -> None:
    store = NewsStore()
    store.add(item(), T0)
    assert NewsEventSource(store, INSTRUMENTS).events(as_of=T0 + timedelta(days=1)) == []


# --- config ---


def test_example_config_loads_in_shadow_mode_without_secrets() -> None:
    s = load_news_settings()
    assert s.shadow is True and s.model_id == "claude-haiku-5-5" and s.publish_margin == timedelta(hours=2)
    assert s.anthropic_key_env == "ANTHROPIC_API_KEY"
    text = Path("config/events.example.yaml").read_text(encoding="utf-8")
    assert "sk-ant" not in text


@pytest.mark.parametrize("change", [{"shadow": "si"}, {"max_age_hours": 0}, {"max_tokens": 2.5}, {"extra": 1}])
def test_config_rejects_bad_values(change: dict[str, object]) -> None:
    good = {
        "shadow": True,
        "model_id": "m",
        "anonymize_entities": True,
        "publish_margin_hours": 2,
        "max_age_hours": 72,
        "max_tokens": 300,
        "store_path": "x.sqlite",
        "anthropic_key_env": "A",
        "finnhub_key_env": "B",
    }
    with pytest.raises(ValueError):
        load_news_settings(good | change)
    assert load_news_settings(good).max_tokens == 300


def test_finnhub_reparte_los_simbolos_por_turnos(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINNHUB_API_KEY", "clave-falsa")
    asked: list[str] = []

    def fake_get(url: str) -> str:
        asked.append(url.split("symbol=")[1].split("&")[0])
        return "[]"

    client = FinnhubNewsClient(["A", "B", "C", "D", "E"], http_get=fake_get, symbols_per_fetch=2)
    for _ in range(3):
        assert client.fetch(since=T0) == []
    assert asked == ["A", "B", "C", "D", "E", "A"]


def test_finnhub_un_fallo_se_salta_y_dos_seguidos_cortan_sin_ensenar_la_clave(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINNHUB_API_KEY", "clave-falsa")
    asked: list[str] = []
    bad = {"A"}

    def fake_get(url: str) -> str:
        symbol = url.split("symbol=")[1].split("&")[0]
        asked.append(symbol)
        if symbol in bad:
            raise OSError(f"sin respuesta de {url}")
        return json.dumps([{"id": 7, "datetime": int(T0.timestamp()), "headline": f"{symbol} sube"}])

    symbols = ["A", "B", "C", "D"]
    out = FinnhubNewsClient(symbols, http_get=fake_get).fetch(since=T0)
    assert [n.news_id for n in out] == ["B:7", "C:7", "D:7"]
    asked.clear()
    bad |= set(symbols)
    with pytest.raises(RuntimeError) as err:
        FinnhubNewsClient(symbols, http_get=fake_get).fetch(since=T0)
    assert asked == ["A", "B"] and "clave-falsa" not in str(err.value)
