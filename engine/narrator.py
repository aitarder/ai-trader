"""Avisos en lenguaje llano: el bot cuenta lo que hace y por qué, sin pedir confirmación.

Lee el diario del motor (``journal.jsonl``, la fuente de verdad) y lo convierte en frases cortas para una persona:

- "Compro 128 XOM a ~155,58 (≈19.914 $). Por qué: momentum + tendencia a favor; Monte Carlo 58 %. Stop a 3,7 %."
- "No abro GLD corto: kill-switch activo (prueba): no se abren posiciones."
- "XOM: stop trailing ejecutado en el broker: -135 a 150,84."

Los avisos se añaden a ``avisos.jsonl`` (una línea JSON por aviso: ``at``, ``symbol``, ``kind``, ``text``) junto al
diario. Es el canal que leen la app o las notificaciones al móvil (S28) para enseñarlo. :func:`sync_notices` es
incremental: guarda hasta qué línea del diario ha leído (``avisos_estado.json``) y nunca repite un aviso.

:func:`daily_summary` hace el resumen del día (entradas, salidas, descartes y por qué, resultado y posiciones).

Uso: ``python -m engine.narrator [--diario engine_state/journal.jsonl] [--resumen AAAA-MM-DD]``.
``engine.paper_twin.TwinSession.run_once`` lo llama solo tras cada paso.
"""

from __future__ import annotations

import argparse
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from core.config import load_config
from core.files import append_lines, utf8_output, write_text

NOTICES_NAME = "avisos.jsonl"
CURSOR_NAME = "avisos_estado.json"

_SIDE_VERB = {"long": "Compro", "short": "Vendo en corto"}
_SIDE_NAME = {"long": "largo", "short": "corto"}
_PRICE = re.compile(r"@ ~([0-9.eE+-]+)")
_IMPORTANT_NOTES = (
    "stop ",
    "pausa tras",
    "kill-switch",
    "salida parcial",
    "ejecución sin orden",
    "posición abierta",
    "sistema detenido",
    "el stop saltó",
    "la orden se ejecutó",
    "no se pudo dejar puesto el stop",
    "el stop vuelve",
)


def _num(value: float, decimals: int = 2) -> str:
    """Número a la española: 19.914,50."""
    text = f"{value:,.{decimals}f}"
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


def count(n: int, one: str, many: str) -> str:
    """«1 operación», «12 operaciones»."""
    return f"{n} {one if n == 1 else many}"


def _symbol(entry: Mapping[str, Any]) -> str:
    inst = entry.get("instrument") or entry.get("verdict", {}).get("proposal", {}).get("instrument") or {}
    return str(inst.get("symbol", "")) if isinstance(inst, Mapping) else ""


def _why(reason: str) -> str:
    """Del motivo técnico del director, lo esencial: quién vota y qué dice Monte Carlo."""
    parts = [p.strip() for p in reason.split(";")]
    vote = next((p for p in parts if "votación" in p), "")
    monte = next((p for p in parts if p.startswith("Monte Carlo")), "")
    who = re.search(r"\[([^\]=]+)=", vote)
    out = []
    if who:
        names = who.group(1).replace("_v1", "").replace("_v2", " v2").replace("_", " ").replace("+", " + ")
        out.append(f"{names} a favor")
    prob = re.search(r"p=([0-9.]+)", monte)
    if prob:
        out.append(f"Monte Carlo {_num(float(prob.group(1)) * 100, 0)} %")
    return "; ".join(out) if out else reason


def short_why(reason: str) -> str:
    """Porqué corto de una entrada a partir del motivo técnico del director (quién vota y Monte Carlo)."""
    return _why(reason)


def explain(entry: Mapping[str, Any]) -> str | None:
    """Frase en lenguaje llano para una línea del diario, o ``None`` si no merece aviso (curva, ejecuciones)."""
    kind = entry.get("type")
    if kind == "note":
        message = str(entry.get("message", ""))
        if not message.startswith(_IMPORTANT_NOTES):
            return None
        sym = _symbol(entry)
        return f"{sym}: {message}" if sym else message
    if kind != "decision":
        return None
    verdict = entry.get("verdict") or {}
    proposal = verdict.get("proposal") or {}
    sym = _symbol(entry)
    side = str(proposal.get("direction", ""))
    decision = str(verdict.get("decision", ""))
    reasons = [str(r) for r in verdict.get("reasons") or []]
    reason = str(proposal.get("reason", ""))
    qty = float(verdict.get("approved_quantity") or 0.0)
    found = _PRICE.search(str(entry.get("notes", "")))
    price = float(found.group(1)) if found else None
    if decision == "block":
        what = f"No abro {sym} {_SIDE_NAME.get(side, side)}" if side in _SIDE_NAME else f"No cierro {sym}"
        return f"{what}: {'; '.join(reasons) or reason}."
    if side == "flat":
        return f"Cierro {sym} ({_num(qty, 0)}): {reason}."
    text = f"{_SIDE_VERB.get(side, side)} {_num(qty, 0)} {sym}"
    if price is not None:
        text += f" a ~{_num(price)} (≈{_num(qty * price, 0)} $)"
    text += f". Por qué: {_why(reason)}."
    stop = proposal.get("stop_distance")
    if isinstance(stop, int | float) and stop > 0:
        text += f" Stop a {_num(stop * 100, 1)} %."
    cut = [r for r in reasons if r.startswith(("reducida", "racha", "exposición", "riesgo por"))]
    if decision == "reduce" and cut:
        text += " Riesgo: " + "; ".join(cut) + "."
    return text


def read_entries(journal_path: Path, start_line: int = 0) -> tuple[list[dict[str, Any]], int]:
    """Líneas del diario desde ``start_line`` (una línea incompleta al final se deja para la próxima vez)."""
    if not journal_path.exists():
        return [], start_line
    entries: list[dict[str, Any]] = []
    line_no = start_line
    with journal_path.open(encoding="utf-8") as fh:
        for i, raw in enumerate(fh):
            if i < start_line:
                continue
            if not raw.endswith("\n"):
                break
            line_no = i + 1
            if raw.strip():
                entries.append(json.loads(raw))
    return entries, line_no


def append_notices(lines: Iterable[str], at: datetime, path: Path | None = None, symbol: str = "") -> None:
    """Añade avisos sueltos (p. ej. de la validación) a ``avisos.jsonl``."""
    target = path or notices_path()
    rows = [{"at": at.isoformat(), "symbol": symbol, "kind": "aviso", "text": t} for t in lines]
    append_lines(target, (json.dumps(row, ensure_ascii=False) for row in rows))


def notices_path() -> Path:
    """``avisos.jsonl`` junto al diario de ``config/engine``."""
    journal = Path(str(load_config("engine").get("journal_path") or "engine_state/journal.jsonl"))
    return journal.parent / NOTICES_NAME


def sync_notices(journal_path: Path, folder: Path | None = None) -> list[str]:
    """Convierte en avisos lo nuevo del diario desde la última vez y los añade a ``avisos.jsonl``."""
    folder = folder or journal_path.parent
    cursor_path = folder / CURSOR_NAME
    cursor = json.loads(cursor_path.read_text(encoding="utf-8")) if cursor_path.exists() else {}
    start = int(cursor.get("line", 0)) if cursor.get("journal") == str(journal_path) else 0
    entries, line = read_entries(journal_path, start)
    texts: list[str] = []
    rows: list[dict[str, Any]] = []
    for entry in entries:
        text = explain(entry)
        if text is None:
            continue
        texts.append(text)
        rows.append({"at": entry.get("at"), "symbol": _symbol(entry), "kind": entry.get("type"), "text": text})
    append_lines(folder / NOTICES_NAME, (json.dumps(row, ensure_ascii=False) for row in rows))
    write_text(cursor_path, json.dumps({"journal": str(journal_path), "line": line}))
    return texts


def daily_summary(entries: Sequence[Mapping[str, Any]], day: date) -> str:
    """Resumen del día (UTC) en Markdown: qué hizo, qué descartó y por qué, y cómo acaba la cuenta."""
    today = [e for e in entries if str(e.get("at", "")).startswith(day.isoformat())]
    decisions = [e for e in today if e.get("type") == "decision"]
    done = [e for e in decisions if e["verdict"]["decision"] != "block"]
    blocked = [e for e in decisions if e["verdict"]["decision"] == "block"]
    equity = [e for e in entries if e.get("type") == "equity" and str(e.get("at", "")) <= day.isoformat() + "T99"]
    lines = [f"# Resumen del {day.isoformat()}", ""]
    if equity:
        last = equity[-1]
        before = [e for e in equity if str(e.get("at", "")) < day.isoformat()]
        start = float(before[-1]["equity"]) if before else float(equity[0]["equity"])
        end = float(last["equity"])
        lines.append(f"Cuenta: {_num(end)} $ ({end / start - 1:+.2%} en el día).")
    lines.append(f"Operaciones: {len(done)} hechas, {len(blocked)} descartadas.")
    lines.append("")
    if done:
        lines.append("## Lo que hice")
        lines += [f"- {explain(e)}" for e in done]
        lines.append("")
    if blocked:
        lines.append("## Lo que descarté")
        lines += [f"- {explain(e)}" for e in blocked]
        lines.append("")
    notes = [t for t in (explain(e) for e in today if e.get("type") == "note") if t]
    if notes:
        lines.append("## Avisos del motor")
        lines += [f"- {t}" for t in notes]
        lines.append("")
    if not decisions and not notes:
        lines.append("Sin decisiones hoy: ninguna señal pasó los filtros (o el mercado estaba cerrado).")
    return "\n".join(lines).rstrip() + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    utf8_output()
    parser = argparse.ArgumentParser(description="Avisos en lenguaje llano y resumen diario del bot")
    parser.add_argument("--diario", type=Path, default=None, help="journal.jsonl (por defecto, el de config/engine)")
    parser.add_argument("--resumen", help="día (AAAA-MM-DD, UTC) del que hacer el resumen; por defecto, hoy")
    parser.add_argument("--salida", type=Path, default=None, help="carpeta del resumen (por defecto, informes/)")
    args = parser.parse_args(argv)
    journal = args.diario or Path(str(load_config("engine").get("journal_path") or "engine_state/journal.jsonl"))
    for text in sync_notices(journal):
        print(text)
    day = date.fromisoformat(args.resumen) if args.resumen else datetime.now(UTC).date()
    entries, _ = read_entries(journal)
    summary = daily_summary(entries, day)
    out_dir = args.salida or journal.parent / "informes"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"resumen_{day.isoformat()}.md"
    path.write_text(summary, encoding="utf-8")
    print(f"\nResumen: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
