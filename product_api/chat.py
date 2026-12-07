"""Chat con el agente (bloque S7b): preguntas en lenguaje natural sobre el estado, las operaciones y el diario.

Usa la integración con Claude del laboratorio (``engine_ai``, S21): mismo modelo, misma clave (``.env``) y **el mismo
límite de gasto mensual**. Claude recibe una foto de los datos (estado del motor, estadísticas netas de costes,
últimas decisiones, ejecuciones y avisos, estrategias y pesos) y contesta solo con eso. **Nunca opera ni cambia nada**:
la respuesta es texto (ARQUITECTURA, principio 6: Claude investiga y explica; nunca da órdenes).
"""

from __future__ import annotations

import importlib.util
import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from engine_ai.client import (
    BudgetedClient,
    ClaudeClient,
    LabConfig,
    LabUnavailableError,
    LocalClient,
    SpendLedger,
    make_client,
)
from execution.settings import ROOT, read_dotenv

MAX_HISTORY = 12  # turnos anteriores que se reenvían (los más recientes)
MAX_QUESTION = 2000
MAX_ANSWER_TOKENS = 4000

SYSTEM = (
    "Eres el asistente de AI Trader, un sistema de trading algorítmico que opera en simulación (cuenta paper). "
    "Contestas preguntas de sus dueños sobre el estado de la cuenta, las operaciones, las decisiones del diario, las "
    "estrategias y las estadísticas. Reglas: 1) usa solo los datos del bloque DATOS; si algo no está, dilo y explica "
    "dónde mirarlo, sin inventar cifras. 2) No das órdenes ni recomiendas comprar o vender: el sistema decide con sus "
    "reglas y su control de riesgo, y tú lo explicas. 3) Sé escéptico con pocas operaciones: con menos de ~30 "
    "casi todo es ruido; dilo cuando importe. 4) Todas las cifras son netas de costes salvo que se diga lo contrario. "
    "5) Responde en español, claro y breve, para alguien que empieza; usa listas cortas si ayudan. Importes en USD."
)


@dataclass(frozen=True, slots=True)
class ChatTurn:
    role: str  # "usuario" | "agente"
    text: str


ClientFactory = Callable[[LabConfig], ClaudeClient]


def _default_factory(config: LabConfig) -> ClaudeClient:
    return make_client(config)


def availability(config: LabConfig, root: Any = ROOT) -> dict[str, Any]:
    """Si el chat puede funcionar y, si no, por qué (para que la app lo explique sin gastar una llamada)."""
    now = datetime.now(UTC)
    spent = SpendLedger.load(config.spend_path).spent(now)
    reason = None
    if not config.enabled:
        reason = "El laboratorio de Claude está apagado (config/engine_ai: enabled: false)."
    elif config.provider == "local":
        if not LocalClient(config, root).reachable():
            reason = (
                f"El modelo local no responde en {config.local_url}. ¿Está abierto Ollama "
                f"(ollama run {config.local_model})?"
            )
    elif importlib.util.find_spec("anthropic") is None:
        reason = 'Falta el SDK de Claude en el motor: pip install -e ".[ai]"'
    elif not (os.environ.get("ANTHROPIC_API_KEY") or read_dotenv(root / ".env").get("ANTHROPIC_API_KEY")):
        reason = "Falta ANTHROPIC_API_KEY en el .env del motor."
    elif spent >= config.monthly_budget_usd:
        reason = f"Presupuesto del mes agotado ({spent:.2f} $ de {config.monthly_budget_usd:.2f} $)."
    return {
        "disponible": reason is None,
        "motivo": reason,
        "modelo": config.active_model,
        "proveedor": config.provider,
        "gastado_mes": round(spent, 4),
        "presupuesto_mes": config.monthly_budget_usd,
    }


def build_prompt(question: str, history: Sequence[ChatTurn], context: Mapping[str, Any]) -> str:
    lines = ["DATOS (foto del motor ahora mismo, JSON):", json.dumps(context, ensure_ascii=False, default=str)]
    recent = list(history)[-MAX_HISTORY:]
    if recent:
        lines.append("\nCONVERSACIÓN ANTERIOR:")
        for t in recent:
            who = "Usuario" if t.role == "usuario" else "Asistente"
            lines.append(f"{who}: {t.text.strip()[:MAX_QUESTION]}")
    lines.append(f"\nPREGUNTA NUEVA:\n{question.strip()}")
    return "\n".join(lines)


def ask(
    question: str,
    history: Sequence[ChatTurn],
    context: Mapping[str, Any],
    *,
    config: LabConfig | None = None,
    factory: ClientFactory = _default_factory,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Pregunta a Claude con el límite de gasto. Lanza ``LabUnavailableError`` si no se puede."""
    config = config or LabConfig.from_config()
    if not config.enabled:
        raise LabUnavailableError("el laboratorio de Claude está apagado (config/engine_ai: enabled: false)")
    now = now or datetime.now(UTC)
    ledger = SpendLedger.load(config.spend_path)
    client = BudgetedClient(factory(config), config, ledger, now)
    reply = client.complete(SYSTEM, build_prompt(question, history, context), max_tokens=MAX_ANSWER_TOKENS)
    text = reply.text.strip()
    if not text:
        raise LabUnavailableError("Claude no ha devuelto texto")
    return {
        "respuesta": text,
        "modelo": reply.model,
        "coste_usd": round(config.cost(reply), 6),
        "gastado_mes": round(ledger.spent(now), 4),
        "presupuesto_mes": config.monthly_budget_usd,
    }
