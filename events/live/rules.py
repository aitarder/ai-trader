"""Clasificador de noticias por reglas simples (sin red, sin IA, sin mirar el futuro).

Cumple ``events.news.NewsClassifier``: sirve con ``classify_pending`` igual que ``HaikuClassifier``. Solo lee el
titular y el resumen de la noticia. Importancia = severidad de la regla más fuerte (+0,05 por cada regla extra
coincidente, tope 1). Sentido = suma de las reglas coincidentes (positivas y negativas se compensan).

Límites conocidos (por eso la confianza es baja): no entiende negaciones ("no incumple"), ironía ni contexto, y el
sentido es el mismo para todos los activos de la noticia. ``FallbackClassifier`` la usa cuando Claude no responde.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from events.news.classifier import ClassificationUnavailableError, NewsClassifier
from events.news.store import NewsClassification, NewsItem


@dataclass(frozen=True, slots=True)
class Rule:
    pattern: str
    category: str  # una de events.news.CATEGORIES
    severity: float  # 0..1
    sign: int  # +1 positiva, -1 negativa, 0 neutra


RULES: tuple[Rule, ...] = (
    Rule(r"\b(bankruptcy|chapter 11|insolvenc|quiebra|default(s|ed)?)\b", "fraude_contabilidad", 0.95, -1),
    Rule(
        r"\b(fraud|accounting (irregularit|probe)|restat(es|ed|ement)|fraude|sec charges)\b",
        "fraude_contabilidad",
        0.9,
        -1,
    ),
    Rule(
        r"\b(halt(s|ed)? trading|trading halt|delist(s|ed|ing)?|suspende la cotizaci)", "suspension_cotizacion", 0.9, -1
    ),
    Rule(r"\b(hack(ed)?|exploit|stolen funds|exchange outage)\b", "cripto_hack_o_exchange", 0.85, -1),
    Rule(
        r"\b(acquire[sd]?|acquisition|takeover|buyout|merger|to be acquired|adquiere|opa)\b",
        "fusion_adquisicion",
        0.8,
        0,
    ),
    Rule(
        r"\b(cuts?|lowers?|slashes|withdraws?|reduce[sd]?) (full[- ]year |annual )?(guidance|outlook|forecast)",
        "guia_beneficios",
        0.75,
        -1,
    ),
    Rule(
        r"\b(raises?|lifts?|boosts?|increase[sd]?) (full[- ]year |annual )?(guidance|outlook|forecast)",
        "guia_beneficios",
        0.75,
        1,
    ),
    Rule(r"\b(profit warning|warns?|warning)\b", "guia_beneficios", 0.7, -1),
    Rule(r"\b(misses?|missed|falls? short of|below (analyst )?(estimates|expectations))\b", "resultados", 0.7, -1),
    Rule(
        r"\b(beats?|tops?|above (analyst )?(estimates|expectations)|record (revenue|profit|earnings))\b",
        "resultados",
        0.7,
        1,
    ),
    Rule(r"\b(earnings|quarterly results|results for|resultados trimestrales)\b", "resultados", 0.5, 0),
    Rule(
        r"\b(lawsuit|sues?|sued|class action|antitrust|investigation|probe|subpoena|demanda|investigaci)",
        "litigio",
        0.65,
        -1,
    ),
    Rule(r"\b(fine[sd]?|penalt(y|ies)|ban(s|ned)?|sanctions?|recall(s|ed)?|multa)\b", "regulatorio", 0.65, -1),
    Rule(r"\b(fda approv(es|al|ed)|approval from|wins? approval|clears? )", "regulatorio", 0.7, 1),
    Rule(r"\b(fda reject|rejects?|denied approval|complete response letter)", "regulatorio", 0.7, -1),
    Rule(r"\b(downgrade[sd]?|cut to (sell|underperform|reduce))", "otro", 0.55, -1),
    Rule(r"\b(upgrade[sd]?|raised to (buy|outperform|overweight))", "otro", 0.55, 1),
    Rule(
        r"\b(plunge[sd]?|crash(es|ed)?|tumble[sd]?|sink(s)?|slump(s|ed)?|plummet(s|ed)?|se desploma)\b", "otro", 0.6, -1
    ),
    Rule(r"\b(surge[sd]?|soar(s|ed)?|jump(s|ed)?|rall(y|ies|ied)|skyrocket(s|ed)?|se dispara)\b", "otro", 0.6, 1),
    Rule(
        r"\b(rate (hike|cut)|fed (raises|cuts|holds)|cpi|inflation|nonfarm|payrolls|jobs report|fomc|ipc)\b",
        "macro",
        0.7,
        0,
    ),
    Rule(r"\b(war|invasion|missile|attack|sanctions on|tariffs?|embargo|guerra|aranceles?)\b", "geopolitica", 0.65, 0),
)
_COMPILED = tuple((re.compile(rule.pattern, re.IGNORECASE), rule) for rule in RULES)
RULES_MODEL_ID = "reglas"
RULES_VERSION = "v1"


def rules_version() -> str:
    """Cambia si cambian las reglas (igual que ``prompt_version`` con Haiku)."""
    import hashlib

    return hashlib.sha256(repr(RULES).encode()).hexdigest()[:12]


class RuleClassifier:
    """Clasifica por palabras clave. Determinista: la misma noticia da siempre el mismo resultado."""

    model_id = RULES_MODEL_ID

    def __init__(self, *, confidence: float = 0.4) -> None:
        if not 0.0 <= confidence <= 1.0:
            raise ValueError("confidence debe estar entre 0 y 1")
        self._confidence = confidence
        self.prompt_version = rules_version()

    def classify(self, item: NewsItem, *, classified_at: datetime) -> NewsClassification:
        text = f"{item.headline}\n{item.summary}"
        hits = [rule for regex, rule in _COMPILED if regex.search(text)]
        if hits:
            top = max(hits, key=lambda r: r.severity)
            severity = min(1.0, top.severity + 0.05 * (len(hits) - 1))
            score = sum(rule.sign * rule.severity for rule in hits)
            direction = "positiva" if score > 0 else "negativa" if score < 0 else "neutra"
            category = top.category
        else:
            severity, direction, category = 0.0, "neutra", "otro"
        return NewsClassification(
            news_id=item.news_id,
            provider=item.provider,
            classified_at=classified_at,
            model_id=self.model_id,
            prompt_version=self.prompt_version,
            input_text=text,
            raw_response=json.dumps({"coincidencias": [r.pattern for r in hits]}, ensure_ascii=False),
            valid=True,
            tickers=item.symbols,
            category=category,
            severity=severity,
            direction=direction,
            is_scheduled=category in ("macro",),
            novelty="nueva",
            confidence=self._confidence if hits else 0.0,
        )


class FallbackClassifier:
    """Prueba primero ``primary`` (p. ej. Haiku) y, si Claude no está disponible, usa ``fallback`` (reglas).

    Tras un fallo no se vuelve a llamar a ``primary`` durante ``retry_after``: con Claude caído, esperar el tiempo
    agotado de cada noticia de la pasada tenía parado el motor."""

    def __init__(
        self, primary: NewsClassifier, fallback: NewsClassifier, *, retry_after: timedelta = timedelta(minutes=5)
    ) -> None:
        self._primary = primary
        self._fallback = fallback
        self._retry_after = retry_after
        self._down_until: datetime | None = None
        self.model_id = primary.model_id
        self.prompt_version = primary.prompt_version

    def classify(self, item: NewsItem, *, classified_at: datetime) -> NewsClassification:
        if self._down_until is None or classified_at >= self._down_until:
            try:
                return self._primary.classify(item, classified_at=classified_at)
            except ClassificationUnavailableError:
                self._down_until = classified_at + self._retry_after
        return self._fallback.classify(item, classified_at=classified_at)
