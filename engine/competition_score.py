"""Clasificación de la competición de bots: quién va ganando y si es de fiar o puede ser suerte.

Con pocas semanas, el primero de cuatro casi siempre lo es por azar. Por eso hay un ``veredicto`` aparte del puesto:
solo es «claro» si el primero tiene ``MIN_TRADES`` operaciones cerradas, la competición lleva ``MIN_DAYS`` sesiones y
la diferencia diaria con el segundo es grande para lo que se mueve (``t >= CLEAR_T``; más exigente que el 2 de siempre
porque el primero se elige mirando los resultados).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from statistics import fmean, stdev
from typing import Any

from engine.journal import fill_from_dict, instrument_from_dict
from engine.paper_twin import TwinProfile
from validation.metrics import build_trade_book

MIN_TRADES = 20
MIN_DAYS = 20
CLEAR_T = 2.5

Entry = tuple[TwinProfile, float, Sequence[Mapping[str, Any]], Mapping[str, Any] | None]


def _returns(capital: float, days: Sequence[Mapping[str, Any]]) -> list[float]:
    values = [capital, *(float(d["equity"]) for d in days)]
    return [b / a - 1 for a, b in zip(values, values[1:], strict=False) if a > 0]


def max_drawdown(values: Sequence[float]) -> float:
    """Mayor caída desde un máximo, como fracción."""
    peak, worst = 0.0, 0.0
    for v in values:
        peak = max(peak, v)
        worst = max(worst, 1 - v / peak if peak > 0 else 0.0)
    return worst


def _row(entry: Entry) -> dict[str, Any]:
    profile, capital, days, broker = entry
    fills = [fill_from_dict(f) for f in (broker or {}).get("fills", [])]
    closed = build_trade_book(fills).closed
    equity = float(days[-1]["equity"]) if days else capital
    return {
        "id": profile.name,
        "nombre": profile.label or profile.name,
        "que_cambia": profile.about,
        "capital": capital,
        "equity": equity,
        "rentabilidad": equity / capital - 1,
        "hoy": _returns(capital, days)[-1] if days else None,
        "caida_maxima": max_drawdown([capital, *(float(d["equity"]) for d in days)]),
        "operaciones": len(closed),
        "ganadoras": sum(1 for t in closed if t.net_pnl > 0),
        "costes": sum(f.costs for f in fills),
        "abiertas": [
            {
                "simbolo": instrument_from_dict(h["instrument"]).symbol,
                "cantidad": h["quantity"],
                "entrada": h["avg_price"],
                "precio": h["last"],
            }
            for h in (broker or {}).get("holdings", [])
        ],
        "curva": [{"dia": d["dia"], "valor": 100 * float(d["equity"]) / capital} for d in days],
    }


def _reference(values: Mapping[date, float], days: Sequence[date]) -> list[dict[str, Any]]:
    """``values`` en base 100 desde el último valor ANTERIOR al primer día de la competición."""
    before = [d for d in values if days and d < days[0]]
    if not before:
        return []
    base = values[max(before)]
    return [{"dia": d.isoformat(), "valor": 100 * values[d] / base} for d in days if d in values and base > 0]


def lead_t(first: Entry, second: Entry) -> float | None:
    """Estadístico t de la ventaja diaria del primero sobre el segundo; ``None`` si no se puede medir."""
    a = {str(d["dia"]): r for d, r in zip(first[2], _returns(first[1], first[2]), strict=True)}
    b = {str(d["dia"]): r for d, r in zip(second[2], _returns(second[1], second[2]), strict=True)}
    diff = [a[d] - b[d] for d in a if d in b]
    if len(diff) < 2:
        return None
    spread = stdev(diff)
    return fmean(diff) / (spread / math.sqrt(len(diff))) if spread > 0 else None


def _percent(x: float) -> str:
    return f"{100 * x:+.2f} %".replace(".", ",")


def _verdict(rows: Sequence[Mapping[str, Any]], ranked: Sequence[Entry], n_days: int) -> tuple[str, str]:
    if n_days == 0:
        return "sin_empezar", "La competición empieza en la próxima sesión de bolsa. Los resultados salen cada noche."
    first = rows[0]
    if not any(r["operaciones"] or r["abiertas"] for r in rows):
        return "pronto", "Todavía ninguna versión ha hecho operaciones."
    sessions = "1 sesión" if n_days == 1 else f"{n_days} sesiones"
    text = f"Tras {sessions} va primero «{first['nombre']}» ({_percent(first['rentabilidad'])})."
    if len(rows) > 1 and math.isclose(first["equity"] / first["capital"], rows[1]["equity"] / rows[1]["capital"]):
        text = f"Tras {sessions} hay empate en cabeza ({_percent(first['rentabilidad'])})."
    if first["rentabilidad"] < 0:
        text += " Es el que menos pierde: ninguno gana dinero."
    if n_days < MIN_DAYS or first["operaciones"] < MIN_TRADES:
        return "pronto", (
            f"{text} Aún es pronto: hacen falta al menos {MIN_DAYS} sesiones y {MIN_TRADES} operaciones cerradas "
            "para empezar a fiarse."
        )
    t = lead_t(ranked[0], ranked[1]) if len(ranked) > 1 else None
    if t is None or t < CLEAR_T:
        return "puede_ser_suerte", f"{text} La ventaja sobre el segundo aún puede ser suerte."
    return "claro", f"{text} Su ventaja sobre el segundo es difícil de explicar por suerte."


def scoreboard(
    entries: Sequence[Entry], *, now: datetime, benchmark: Mapping[date, float], paper: Mapping[date, float]
) -> dict[str, Any]:
    """La clasificación entera, lista para la app. Primero, el que más ha ganado en proporción a su capital."""
    pairs = sorted(((_row(e), e) for e in entries), key=lambda pair: -pair[0]["rentabilidad"])
    rows, ranked = [row for row, _ in pairs], [entry for _, entry in pairs]
    days = sorted({date.fromisoformat(str(d["dia"])) for _, _, history, _ in entries for d in history})
    verdict, text = _verdict(rows, ranked, len(days))
    return {
        "actualizado": now.isoformat(timespec="seconds"),
        "desde": days[0].isoformat() if days else None,
        "hasta": days[-1].isoformat() if days else None,
        "sesiones": len(days),
        "veredicto": verdict,
        "texto": text,
        "perfiles": rows,
        # Para comparar: no compiten.
        "referencias": [
            {"id": "sp500", "nombre": "Comprar el S&P 500 y esperar", "curva": _reference(benchmark, days)},
            {"id": "paper", "nombre": "Cuenta paper de IBKR", "curva": _reference(paper, days)},
        ],
    }
