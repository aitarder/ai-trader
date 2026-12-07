"""Clasificador de noticias con Claude Haiku detrás de un ``Protocol`` (sin llamar a la API en tests).

- ``LLMClient`` = lo mínimo que necesitamos de Claude (``complete`` → texto). Los tests pasan uno falso.
  ``make_anthropic_llm`` crea el real leyendo la clave SOLO de una variable de entorno (sin clave → ``None``).
- ``HaikuClassifier`` arma un prompt versionado (``prompt_version`` = hash del texto) con el titular y el resumen
  (opcionalmente anonimizando los tickers), pide un JSON fijo y lo valida. Si no valida → resultado ``valid=False``
  (neutral, no se reintenta con otro texto).
- ``classify_pending`` clasifica cada noticia UNA vez y guarda ``classified_at``, ``model_id`` y ``prompt_version``.
  Si Claude no está disponible (``ClassificationUnavailableError``) para y devuelve lo hecho: lo pendiente
  (sin saldo, red) se queda sin clasificar (neutral) y se reintenta en la siguiente pasada.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from datetime import datetime
from typing import Any, Protocol

from events.news.store import NewsClassification, NewsItem, NewsStore

CATEGORIES = (
    "resultados",
    "guia_beneficios",
    "regulatorio",
    "fraude_contabilidad",
    "litigio",
    "fusion_adquisicion",
    "suspension_cotizacion",
    "macro",
    "geopolitica",
    "cripto_hack_o_exchange",
    "otro",
)
DIRECTIONS = ("positiva", "negativa", "neutra")
NOVELTIES = ("nueva", "repetida")

SYSTEM_PROMPT = (
    "Eres un clasificador de noticias financieras. Recibes un titular y un resumen. Responde SOLO con un objeto JSON "
    'con exactamente estas claves: "tickers" (lista de símbolos afectados, puede ir vacía), "category" (una de: '
    + ", ".join(CATEGORIES)
    + '), "severity" (0 a 1: cuánto puede mover el precio), "direction" (positiva, negativa o neutra), '
    '"is_scheduled" (true si es un evento programado), "novelty" (nueva o repetida) y "confidence" (0 a 1). '
    "Sin texto fuera del JSON."
)


def prompt_version(system_prompt: str = SYSTEM_PROMPT, anonymize: bool = True) -> str:
    """Hash corto del prompt (y de si se anonimiza): cambia en cuanto cambia cualquiera de los dos."""
    return hashlib.sha256(f"{system_prompt}|anonymize={anonymize}".encode()).hexdigest()[:12]


class ClassificationUnavailableError(Exception):
    """Claude no puede responder ahora (sin clave, sin saldo, red): no se guarda nada y se reintenta luego."""


class LLMClient(Protocol):
    def complete(self, *, model_id: str, system: str, user: str, max_tokens: int) -> str: ...


class NewsClassifier(Protocol):
    model_id: str
    prompt_version: str

    def classify(self, item: NewsItem, *, classified_at: datetime) -> NewsClassification: ...


def make_anthropic_llm(api_key_env: str = "ANTHROPIC_API_KEY") -> LLMClient | None:  # pragma: no cover - red real
    """Cliente real de Anthropic. La clave sale SOLO de ``os.environ[api_key_env]``; sin clave devuelve ``None``."""
    key = os.environ.get(api_key_env)
    if not key:
        return None
    try:
        import anthropic  # type: ignore[import-not-found,unused-ignore]
    except ImportError as exc:
        raise ClassificationUnavailableError("falta el paquete 'anthropic'") from exc

    client = anthropic.Anthropic(api_key=key)

    class _Anthropic:
        def complete(self, *, model_id: str, system: str, user: str, max_tokens: int) -> str:
            try:
                message = client.messages.create(
                    model=model_id, max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": user}]
                )
            except anthropic.APIError as exc:
                raise ClassificationUnavailableError(str(exc)) from exc
            return "".join(block.text for block in message.content if getattr(block, "type", "") == "text")

    return _Anthropic()


def _anonymize(text: str, symbols: tuple[str, ...]) -> str:
    for index, symbol in enumerate(symbols):
        text = re.sub(rf"\b{re.escape(symbol)}\b", f"EMPRESA_{chr(ord('A') + index % 26)}", text)
    return text


def parse_response(raw: str) -> dict[str, Any] | None:
    """Valida el JSON de Claude. ``None`` si no cumple el esquema (nada de arreglarlo ni adivinar)."""
    try:
        data = json.loads(raw.strip())
    except (json.JSONDecodeError, AttributeError):
        return None
    if not isinstance(data, dict) or set(data) != {
        "tickers",
        "category",
        "severity",
        "direction",
        "is_scheduled",
        "novelty",
        "confidence",
    }:
        return None
    tickers = data["tickers"]
    if not isinstance(tickers, list) or not all(isinstance(t, str) for t in tickers):
        return None
    if data["category"] not in CATEGORIES or data["direction"] not in DIRECTIONS or data["novelty"] not in NOVELTIES:
        return None
    if not isinstance(data["is_scheduled"], bool):
        return None
    for name in ("severity", "confidence"):
        value = data[name]
        if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
            return None
    return data


class HaikuClassifier:
    """Clasifica con un ``LLMClient``. Una llamada por noticia; el resultado se guarda en ``NewsStore``."""

    def __init__(
        self,
        llm: LLMClient,
        *,
        model_id: str = "claude-haiku-5-5",
        anonymize: bool = True,
        max_tokens: int = 300,
        system_prompt: str = SYSTEM_PROMPT,
    ) -> None:
        self._llm = llm
        self.model_id = model_id
        self._anonymize = anonymize
        self._max_tokens = max_tokens
        self._system = system_prompt
        self.prompt_version = prompt_version(system_prompt, anonymize)

    def classify(self, item: NewsItem, *, classified_at: datetime) -> NewsClassification:
        text = f"Titular: {item.headline}\nResumen: {item.summary}"
        if self._anonymize:
            text = _anonymize(text, item.symbols)
        raw = self._llm.complete(model_id=self.model_id, system=self._system, user=text, max_tokens=self._max_tokens)
        data = parse_response(raw)
        base = {
            "news_id": item.news_id,
            "provider": item.provider,
            "classified_at": classified_at,
            "model_id": self.model_id,
            "prompt_version": self.prompt_version,
            "input_text": text,
            "raw_response": raw,
        }
        if data is None:
            return NewsClassification(**base, valid=False)  # type: ignore[arg-type]
        return NewsClassification(
            **base,  # type: ignore[arg-type]
            valid=True,
            tickers=tuple(data["tickers"]),
            category=data["category"],
            severity=float(data["severity"]),
            direction=data["direction"],
            is_scheduled=data["is_scheduled"],
            novelty=data["novelty"],
            confidence=float(data["confidence"]),
        )


def classify_pending(
    store: NewsStore, classifier: NewsClassifier, *, clock: Callable[[], datetime], limit: int | None = None
) -> int:
    """Clasifica las noticias sin clasificar (una vez cada una). Devuelve cuántas guardó."""
    done = 0
    for item in store.unclassified(limit):
        try:
            result = classifier.classify(item, classified_at=clock())
        except ClassificationUnavailableError:
            break
        store.save_classification(result)
        done += 1
    return done
