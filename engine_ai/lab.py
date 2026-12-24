"""Laboratorio con Claude (S21): revisa el diario, propone variantes y explica decisiones. **Nunca opera.**

- ``review``: resume el diario (operaciones cerradas netas de costes, por estrategia) y los parámetros actuales, y
  pide a Claude hasta ``MAX_PROPOSALS`` variantes de parámetros. Cada propuesta se comprueba (estrategia y parámetro
  existen, número finito, como mucho ±``MAX_CHANGE`` del valor actual) y se guarda en ``proposals_path`` con estado
  ``pendiente_validacion``. No cambia ninguna configuración: entra en juego solo si pasa ``validation/`` y Carlos y
  Sebastián la aceptan (ARQUITECTURA: "la IA propone, la validación decide").
- ``explain``: explica en lenguaje claro una decisión del diario (por qué entró, redujo o se quedó fuera).

Uso: ``python -m engine_ai.lab --revisar`` · ``python -m engine_ai.lab --explicar 3`` (la 3.ª decisión más reciente).
Si Claude no está disponible (sin clave, sin presupuesto, error), lo dice y termina: el motor no depende de esto.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.config import load_config
from core.contracts import DecisionRecord, Fill
from engine_ai.client import (
    BudgetedClient,
    ClaudeClient,
    LabConfig,
    LabUnavailableError,
    SpendLedger,
    make_client,
)
from portfolio.ml_weights import trades_from_journal

MAX_PROPOSALS = 5
MAX_CHANGE = 0.5  # una variante, no otra estrategia: como mucho ±50 % de cada parámetro

SYSTEM = (
    "Eres el laboratorio de investigación de un sistema de trading algorítmico. Tu papel es proponer variantes de "
    "parámetros que luego se validarán fuera de muestra (walk-forward con purga, Sharpe deflactado, robustez); tú no "
    "decides ni ejecutas operaciones. Sé escéptico: con pocas operaciones casi todo es ruido, y cada prueba extra "
    "penaliza el Sharpe deflactado, así que propón pocas variantes y solo si hay un motivo. Busca mesetas, no picos. "
    "Responde en español."
)


@dataclass(frozen=True, slots=True)
class Proposal:
    strategy_id: str
    params: Mapping[str, float]
    rationale: str


def journal_summary(decisions: Sequence[DecisionRecord], fills: Sequence[Fill]) -> dict[str, Any]:
    """Resumen por estrategia de las operaciones cerradas (a favor = la estrategia votaba en su sentido)."""
    trades = trades_from_journal(decisions, fills)
    per: dict[str, dict[str, float]] = {}
    for t in trades:
        for sid, vote in t.votes.items():
            if vote <= 0:
                continue
            s = per.setdefault(sid, {"operaciones_a_favor": 0, "ganadoras": 0, "resultado_neto": 0.0})
            s["operaciones_a_favor"] += 1
            s["ganadoras"] += 1 if t.won else 0
            s["resultado_neto"] = round(s["resultado_neto"] + t.net_pnl, 2)
    return {
        "operaciones_cerradas": len(trades),
        "resultado_neto_total": round(sum(t.net_pnl for t in trades), 2),
        "decisiones": len(decisions),
        "por_estrategia": per,
    }


def _prompt(summary: Mapping[str, Any], params: Mapping[str, Any]) -> str:
    return (
        "Resumen del diario (resultados netos de comisión, spread y slippage):\n"
        f"{json.dumps(summary, ensure_ascii=False, indent=2)}\n\n"
        "Parámetros actuales de las estrategias:\n"
        f"{json.dumps(params, ensure_ascii=False, indent=2)}\n\n"
        f"Propón como mucho {MAX_PROPOSALS} variantes (cada valor como mucho ±{int(MAX_CHANGE * 100)} % del actual), "
        "o ninguna si los datos no lo justifican. Responde SOLO con un objeto JSON, sin texto alrededor:\n"
        '{"resumen": "<2-4 frases>", "propuestas": [{"strategy_id": "...", "params": {"<nombre>": <número>}, '
        '"motivo": "<1-2 frases>"}]}'
    )


def _extract_json(text: str) -> dict[str, Any]:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("la respuesta no trae JSON")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict):
        raise ValueError("la respuesta no es un objeto JSON")
    return data


def check_proposals(raw: Any, current: Mapping[str, Any]) -> tuple[list[Proposal], list[str]]:
    """Propuestas válidas y motivos de las descartadas."""
    ok: list[Proposal] = []
    rejected: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        if len(ok) >= MAX_PROPOSALS:
            rejected.append("demasiadas propuestas: se ignoran las siguientes")
            break
        if not isinstance(item, dict):
            rejected.append(f"no es un objeto: {item!r}")
            continue
        sid = str(item.get("strategy_id", ""))
        base = current.get(sid)
        params = item.get("params")
        if not isinstance(base, Mapping) or not isinstance(params, dict) or not params:
            rejected.append(f"{sid or '?'}: estrategia desconocida o sin parámetros")
            continue
        problems = []
        clean: dict[str, float] = {}
        for name, value in params.items():
            old = base.get(name)
            if isinstance(old, bool) or not isinstance(old, int | float):
                problems.append(f"{name} no es un parámetro numérico de {sid}")
            elif isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
                problems.append(f"{name}={value!r} no es un número")
            elif old != 0 and abs(value - old) > MAX_CHANGE * abs(old) + 1e-12:
                problems.append(f"{name}: {value} se aleja más de ±{int(MAX_CHANGE * 100)} % de {old}")
            else:
                clean[str(name)] = float(value)
        if problems:
            rejected.append(f"{sid}: " + "; ".join(problems))
            continue
        ok.append(Proposal(sid, clean, str(item.get("motivo") or item.get("rationale") or "")))
    return ok, rejected


@dataclass(frozen=True, slots=True)
class ReviewResult:
    summary: str
    proposals: tuple[Proposal, ...]
    rejected: tuple[str, ...]


def review(
    client: ClaudeClient,
    config: LabConfig,
    decisions: Sequence[DecisionRecord],
    fills: Sequence[Fill],
    now: datetime,
    *,
    strategy_params: Mapping[str, Any] | None = None,
) -> ReviewResult:
    """Pide variantes a Claude y guarda las válidas como ``pendiente_validacion``. No toca ninguna configuración."""
    current = dict(strategy_params if strategy_params is not None else load_config("strategies"))
    reply = client.complete(SYSTEM, _prompt(journal_summary(decisions, fills), current), max_tokens=config.max_tokens)
    try:
        data = _extract_json(reply.text)
    except ValueError as exc:
        raise LabUnavailableError(f"respuesta de Claude no válida: {exc}") from exc
    proposals, rejected = check_proposals(data.get("propuestas"), current)
    if proposals:
        config.proposals_path.parent.mkdir(parents=True, exist_ok=True)
        with config.proposals_path.open("a", encoding="utf-8") as fh:
            for p in proposals:
                fh.write(
                    json.dumps(
                        {
                            "created_at": now.isoformat(),
                            "model": reply.model,
                            "strategy_id": p.strategy_id,
                            "params": dict(p.params),
                            "motivo": p.rationale,
                            "status": "pendiente_validacion",
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
    return ReviewResult(str(data.get("resumen", "")), tuple(proposals), tuple(rejected))


def explain(client: ClaudeClient, config: LabConfig, record: DecisionRecord) -> str:
    """Explicación en lenguaje claro de una decisión del diario (no cambia nada)."""
    v = record.verdict
    p = v.proposal
    facts = {
        "activo": p.instrument.symbol,
        "fecha": record.decided_at.isoformat(timespec="minutes"),
        "direccion_propuesta": p.direction.value,
        "probabilidad": round(p.probability, 3),
        "riesgo_propuesto": p.proposed_fraction,
        "distancia_stop": p.stop_distance,
        "motivo_director": p.reason,
        "votos": [
            {
                "estrategia": s.strategy_id,
                "voto": s.direction.value,
                "fuerza": s.strength,
                "confianza": s.confidence,
                "motivo": s.reason,
            }
            for s in p.contributing_signals
        ],
        "veredicto_riesgo": v.decision.value,
        "cantidad_aprobada": v.approved_quantity,
        "motivos_riesgo": list(v.reasons),
        "costes_estimados": v.estimated_costs,
    }
    prompt = (
        "Explica en 3-5 frases, para alguien que empieza, por qué el sistema tomó esta decisión y qué papel tuvo el "
        "control de riesgo. No inventes datos que no estén aquí.\n" + json.dumps(facts, ensure_ascii=False, indent=2)
    )
    text = client.complete(SYSTEM, prompt, max_tokens=config.answer_tokens).text.strip()
    if not text:
        raise LabUnavailableError("Claude no ha devuelto texto")
    return text


def main(argv: Sequence[str] | None = None, *, client: ClaudeClient | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m engine_ai.lab", description="Laboratorio con Claude (S21)")
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument("--revisar", action="store_true", help="revisar el diario y proponer variantes")
    what.add_argument(
        "--explicar", type=int, metavar="N", help="explicar la N-ésima decisión más reciente (1 = última)"
    )
    parser.add_argument("--diario", type=Path, default=None, help="diario JSONL (por defecto, el de config/engine)")
    args = parser.parse_args(argv)

    from engine.journal import read_journal
    from engine.runner import EngineConfig

    config = LabConfig.from_config()
    if not config.enabled:
        print("El laboratorio está apagado (config/engine_ai: enabled: false).")
        return 0
    path = args.diario or EngineConfig.from_config().journal_path
    if path is None or not path.exists():
        print(f"No hay diario en {path}: el motor aún no ha operado.", file=sys.stderr)
        return 2
    journal = read_journal(path)
    now = datetime.now(UTC)
    try:
        inner = client if client is not None else make_client(config)
        budgeted = BudgetedClient(inner, config, SpendLedger.load(config.spend_path), now)
        if args.revisar:
            result = review(budgeted, config, journal.decisions, journal.fills, now)
            print(result.summary or "(sin resumen)")
            for p in result.proposals:
                print(f"- {p.strategy_id} {dict(p.params)}: {p.rationale}")
            for r in result.rejected:
                print(f"  descartada: {r}")
            if result.proposals:
                print(f"Guardadas en {config.proposals_path} (pendientes de validación; no se aplican solas).")
        else:
            if not 1 <= args.explicar <= len(journal.decisions):
                print(f"El diario tiene {len(journal.decisions)} decisiones.", file=sys.stderr)
                return 2
            print(explain(budgeted, config, journal.decisions[-args.explicar]))
    except LabUnavailableError as exc:
        print(f"Claude no disponible: {exc}. El motor sigue igual.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
