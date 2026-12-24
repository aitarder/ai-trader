"""Clasificador e informes con el SDK de Claude (falso): que la petición deje sitio para contestar."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from events.news.classifier import ClassificationUnavailableError, HaikuClassifier, make_anthropic_llm
from events.news.store import NewsItem
from tests.helpers_claude import FakeAnthropic

NOW = datetime(2026, 12, 21, 16, tzinfo=UTC)
ANSWER = json.dumps(
    {
        "tickers": ["EMPRESA_A"],
        "category": "resultados",
        "severity": 0.8,
        "direction": "positiva",
        "is_scheduled": True,
        "novelty": "nueva",
        "confidence": 0.9,
    }
)


def test_pensar_no_se_come_la_respuesta(monkeypatch: pytest.MonkeyPatch) -> None:
    """Haiku 5.5 piensa por defecto y eso cuenta en ``max_tokens``: con el tope justo del JSON (300) la respuesta
    llegaba vacía y la noticia se quedaba sin clasificar para siempre."""
    fake = FakeAnthropic(ANSWER)
    fake.install(monkeypatch)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "clave-de-prueba")
    llm = make_anthropic_llm()
    assert llm is not None
    item = NewsItem("1", "finnhub", NOW, "AAPL beats estimates", "", ("AAPL",))
    result = HaikuClassifier(llm, max_tokens=300).classify(item, classified_at=NOW)
    assert result.valid and result.tickers == ("AAPL",)
    request = fake.calls[0]
    assert request["max_tokens"] >= 1024 and request["output_config"] == {"effort": "low"}


def test_un_error_de_la_api_deja_la_noticia_pendiente(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeAnthropic()
    fake.error = fake.install(monkeypatch).APIError("sin saldo")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "clave-de-prueba")
    llm = make_anthropic_llm()
    assert llm is not None
    with pytest.raises(ClassificationUnavailableError, match="sin saldo"):
        llm.complete(model_id="claude-haiku-5-5", system="s", user="u", max_tokens=300)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert make_anthropic_llm() is None
