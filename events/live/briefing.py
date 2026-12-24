"""Informe antes de la apertura y al cierre. SOLO EXPLICA: nunca decide ni da órdenes (principio 6).

- ``due_report(now, last_sent)`` dice si toca informe de apertura o de cierre, con el calendario de la bolsa de EE. UU.:
  en fin de semana y festivos ninguno, y con cierre a las 13:00 el de cierre sale entonces y no tres horas después.
- ``build_briefing`` junta datos YA conocidos (noticias importantes, eventos próximos, riesgo del día)
  sin mirar al futuro.
- ``render_plain`` escribe el informe en texto plano (sin clave de Claude, o si Claude falla).
- ``generate_briefing`` pide a Claude (``LLMClient``) que lo explique en lenguaje sencillo. Si no hay cliente, si falla,
  o si la respuesta contiene lenguaje de órdenes (comprar/vender...), se usa el texto plano.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from core.market_calendar import UsMarketCalendar
from events.live.calendar import NY, ScheduledEvent
from events.live.important import ImportantNews
from events.live.settings import BriefingSettings
from events.news.classifier import ClassificationUnavailableError, LLMClient

OPEN, CLOSE = "apertura", "cierre"
CLOSE_REPORT_WINDOW = timedelta(hours=3)  # si a su hora no se pudo (motor parado, sin red), hasta cuándo se intenta

SYSTEM_PROMPT = (
    "Eres un analista que EXPLICA el contexto del mercado a un principiante, en español, en pocas líneas. "
    "Recibes noticias importantes y eventos próximos ya conocidos. Resume qué ha pasado y qué se espera vigilar. "
    "NUNCA des órdenes, recomendaciones ni señales de compra o venta, ni prediques precios: solo explica. "
    "No inventes datos que no estén en la entrada."
)
# Lenguaje de órdenes que no debe salir en un informe. Si aparece, se descarta la respuesta de Claude.
_ORDERS = re.compile(
    r"\b(compra|comprar|compres|vende|vender|vendas|recomiendo|recomendamos|aconsejo|deberías|debes (comprar|vender)"
    r"|buy|sell|long|short)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class BriefingData:
    kind: str  # OPEN | CLOSE
    as_of: datetime
    news: tuple[ImportantNews, ...]
    upcoming: tuple[ScheduledEvent, ...]
    risk_multiplier: float  # multiplicador de riesgo de hoy según el calendario (1.0 = normal)
    blocked_now: bool  # ¿hay ahora una ventana de «no abrir» por un evento?


def due_report(now: datetime, last_sent: dict[str, datetime], settings: BriefingSettings) -> str | None:
    """``OPEN``/``CLOSE`` si toca enviarlo ahora (una vez por día y tipo), o ``None``."""
    day = now.astimezone(NY).date()
    session = UsMarketCalendar().session(day)
    if session is None:
        return None
    opens, closes = session
    close_at = closes + settings.close_report_after_close
    plan = (
        (OPEN, opens - settings.open_report_before_open, opens),
        (CLOSE, close_at, close_at + CLOSE_REPORT_WINDOW),
    )
    for kind, start, end in plan:
        sent = last_sent.get(kind)
        if start <= now < end and (sent is None or sent.astimezone(NY).date() != day):
            return kind
    return None


def build_briefing(
    kind: str,
    as_of: datetime,
    news: Sequence[ImportantNews],
    upcoming: Sequence[ScheduledEvent],
    *,
    risk_multiplier: float = 1.0,
    blocked_now: bool = False,
    settings: BriefingSettings,
) -> BriefingData:
    if kind not in (OPEN, CLOSE):
        raise ValueError("kind debe ser 'apertura' o 'cierre'")
    if as_of.tzinfo is None:
        raise ValueError("as_of debe llevar zona horaria")
    seen = [n for n in news if n.detected_at <= as_of]  # nunca noticias del futuro
    top = sorted(seen, key=lambda n: (-n.importance, n.detected_at))[: settings.max_news]
    return BriefingData(
        kind, as_of.astimezone(UTC), tuple(top), tuple(e for e in upcoming), risk_multiplier, blocked_now
    )


def render_plain(data: BriefingData) -> str:
    lines = [f"Informe de {data.kind} — {data.as_of:%Y-%m-%d %H:%M} UTC (solo informativo, no es una recomendación)"]
    lines.append("Noticias importantes:")
    if data.news:
        for n in data.news:
            where = "todo el mercado" if n.market_wide else ", ".join(a.instrument.symbol for a in n.assets)
            sense = {"long": "positiva", "short": "negativa", "flat": "neutra"}[
                n.assets[0].direction.value if n.assets else "flat"
            ]
            lines.append(f"- [{n.category}] {n.headline} ({where}; importancia {n.importance:.2f}, {sense})")
    else:
        lines.append("- ninguna")
    lines.append("Eventos próximos:")
    if data.upcoming:
        lines += [f"- {e.at:%Y-%m-%d %H:%M} UTC · {e.name}" for e in data.upcoming]
    else:
        lines.append("- ninguno")
    if data.blocked_now:
        lines.append("Aviso: ahora hay una ventana de «no abrir operaciones» por un evento.")
    if data.risk_multiplier < 1.0:
        lines.append(f"Aviso: hoy el riesgo por operación se reduce a x{data.risk_multiplier:.2f} por un evento.")
    return "\n".join(lines)


def generate_briefing(data: BriefingData, llm: LLMClient | None, settings: BriefingSettings) -> str:
    """Informe explicado por Claude, o texto plano si no hay cliente, falla o responde con lenguaje de órdenes."""
    plain = render_plain(data)
    if llm is None:
        return plain
    try:
        answer = llm.complete(
            model_id=settings.model_id,
            system=SYSTEM_PROMPT,
            user=f"Informe de {data.kind}. Datos conocidos:\n{plain}",
            max_tokens=settings.max_tokens,
        ).strip()
    except ClassificationUnavailableError:
        return plain
    if not answer or _ORDERS.search(answer):
        return plain
    return f"{answer}\n\n---\n{plain}"
