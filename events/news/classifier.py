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
import logging
import os
import re
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Protocol

from events.news.store import NewsClassification, NewsItem, NewsStore

log = logging.getLogger(__name__)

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


# Claude cuenta en ``max_tokens`` lo que piensa antes de contestar. Con el tope justo del JSON (300) podía gastarlo todo
# pensando: la respuesta llegaba vacía o a medias y la noticia se quedaba sin clasificar para siempre.
THINKING_ROOM = 2000


class ClassificationUnavailableError(Exception):
    """Claude no puede responder ahora (sin clave, sin saldo, red): no se guarda nada y se reintenta luego."""


class LLMClient(Protocol):
    def complete(self, *, model_id: str, system: str, user: str, max_tokens: int) -> str: ...


class NewsClassifier(Protocol):
    model_id: str
    prompt_version: str

    def classify(self, item: NewsItem, *, classified_at: datetime) -> NewsClassification: ...


class SpendMeter(Protocol):
    """Control del gasto (``engine_ai.client.EngineSpendMeter``): este módulo no sabe de precios ni de límites."""

    def exhausted(self) -> str | None: ...

    def add(self, model: str, input_tokens: int, output_tokens: int) -> None: ...


def make_anthropic_llm(api_key_env: str = "ANTHROPIC_API_KEY", *, meter: SpendMeter | None = None) -> LLMClient | None:
    """Cliente real de Anthropic. La clave sale SOLO de ``os.environ[api_key_env]``; sin clave devuelve ``None``.

    ``meter``: apunta lo que cuesta cada llamada y, con el límite del mes gastado, no llama."""
    key = os.environ.get(api_key_env)
    if not key:
        return None
    try:
        import anthropic  # type: ignore[import-not-found,unused-ignore]
    except ImportError as exc:
        raise ClassificationUnavailableError("falta el paquete 'anthropic'") from exc

    # El plazo de fábrica es de 10 min y 2 reintentos: una conexión colgada tendría parado el bucle del motor.
    client = anthropic.Anthropic(api_key=key, timeout=30.0, max_retries=1)

    class _Anthropic:
        def complete(self, *, model_id: str, system: str, user: str, max_tokens: int) -> str:
            spent = meter.exhausted() if meter is not None else None
            if spent is not None:
                raise ClassificationUnavailableError(spent)
            try:
                message = client.messages.create(
                    model=model_id,
                    max_tokens=max_tokens + THINKING_ROOM,
                    system=system,
                    messages=[{"role": "user", "content": user}],
                    output_config={"effort": "low"},  # lo aconsejado para clasificar: piensa poco y contesta antes
                )
            except anthropic.APIError as exc:
                raise ClassificationUnavailableError(str(exc)) from exc
            if meter is not None:  # una respuesta que luego no valga también se paga
                try:
                    meter.add(message.model, message.usage.input_tokens, message.usage.output_tokens)
                except OSError as exc:  # sin poder apuntarlo (disco lleno), no se tira una respuesta ya pagada
                    log.warning("gasto de Claude sin apuntar: %s", exc)
            return "".join(block.text for block in message.content if getattr(block, "type", "") == "text")

    return _Anthropic()


def _aliases(symbols: tuple[str, ...]) -> dict[str, str]:
    """Nombre en clave de cada símbolo: EMPRESA_A, EMPRESA_B... (a partir del 27, con su número)."""
    return {s: f"EMPRESA_{chr(ord('A') + i) if i < 26 else i + 1}" for i, s in enumerate(dict.fromkeys(symbols))}


def _anonymize(text: str, aliases: Mapping[str, str]) -> str:
    for symbol, alias in aliases.items():
        text = re.sub(rf"\b{re.escape(symbol)}\b", alias, text)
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
        aliases = _aliases(item.symbols) if self._anonymize else {}
        text = _anonymize(f"Titular: {item.headline}\nResumen: {item.summary}", aliases)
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
        # Claude contesta con el nombre en clave que ha leído: sin deshacerlo, la noticia no era de ningún activo.
        real = {alias: symbol for symbol, alias in aliases.items()}
        return NewsClassification(
            **base,  # type: ignore[arg-type]
            valid=True,
            tickers=tuple(dict.fromkeys(real.get(t, t) for t in data["tickers"])),
            category=data["category"],
            severity=float(data["severity"]),
            direction=data["direction"],
            is_scheduled=data["is_scheduled"],
            novelty=data["novelty"],
            confidence=float(data["confidence"]),
        )


def classify_pending(
    store: NewsStore,
    classifier: NewsClassifier,
    *,
    clock: Callable[[], datetime],
    limit: int | None = None,
    since: datetime | None = None,
) -> int:
    """Clasifica las noticias sin clasificar (una vez cada una). Devuelve cuántas guardó.

    ``since`` y ``limit`` (en vivo): solo las llegadas desde entonces y como mucho ``limit``, la más reciente primero.
    """
    done = 0
    for item in store.unclassified(limit, since=since):
        try:
            result = classifier.classify(item, classified_at=clock())
        except ClassificationUnavailableError:
            break
        store.save_classification(result)
        done += 1
    return done
