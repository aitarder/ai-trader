"""Pantallas nuevas (bloque S30): Mercado en vivo, Escáner, Riesgo y Paper frente a real.

Solo lectura de lo que el motor deja en disco (diario, foto de estado, ``realtime_universe.json`` de S29, perfiles
de paper de S32). Nada de aquí decide ni toca el broker. La lógica va sin FastAPI para probarla sola; las rutas están
en ``add_routes`` al final.

- ``GET /mercado``: por activo, precio, último voto de cada estrategia, decisión del director y de ``risk/`` y motivo.
- ``GET /escaner``: universo del día del motor en tiempo real (qué entró, por qué y qué se quedó fuera).
- ``GET /riesgo``: «cuánto podría perder en un mal día» (todos los stops a la vez y el peor día histórico) y cada
  límite de ``risk/`` con lo que se está usando.
- ``GET /paper-real``: resultados netos del paper de IBKR, de cada perfil de paper interno (S32) y del dinero real
  (S33, apagado hasta que los dos lo activen) uno al lado del otro.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from core.contracts import DecisionRecord
from engine.journal import EquityPoint
from product_api.diario import read_journal
from product_api.stats import agent_stats
from product_api.velas import frame_label
from risk.limits import RiskLimits

BAD_DAY_QUANTILE = 0.05  # «un mal día» = el 5 % de días peores de la curva de la cuenta
MIN_DAYS_FOR_HISTORY = 20
REAL_OFF = "Apagado: la cuenta real sigue bloqueada hasta que Carlos y Sebastián lo activen."


def _num(x: float | None) -> float | None:
    return None if x is None or not math.isfinite(x) else float(x)


# ------------------------------------------------------------------------------------------------ mercado


def market_view(
    decisions: Sequence[DecisionRecord],
    status: Mapping[str, Any],
    last_closes: Callable[[Collection[str]], Mapping[str, float]],
) -> list[dict[str, Any]]:
    """Una fila por activo con su última decisión (la más reciente primero en el tiempo de decisión).

    ``last_closes`` da el último cierre guardado de los activos sin precio en la foto del motor, todos de una vez."""
    latest: dict[str, DecisionRecord] = {}
    for d in decisions:
        symbol = d.verdict.proposal.instrument.symbol
        if symbol not in latest or d.decided_at >= latest[symbol].decided_at:
            latest[symbol] = d
    positions = {p["symbol"]: p for p in status.get("positions", []) if isinstance(p, Mapping)}
    prices = {symbol: p["last_price"] for symbol, p in positions.items() if p.get("last_price") is not None}
    symbols = sorted(set(latest) | set(positions))
    prices |= last_closes([s for s in symbols if s not in prices])
    rows: list[dict[str, Any]] = []
    for symbol in symbols:
        record = latest.get(symbol)
        pos = positions.get(symbol)
        row: dict[str, Any] = {
            "simbolo": symbol,
            "precio": _num(prices.get(symbol)),
            "posicion": pos.get("quantity") if pos else 0.0,
            "decidido": None,
            "direccion": None,
            "probabilidad": None,
            "veredicto": None,
            "motivo": None,
            "motivos_riesgo": [],
            "votos": [],
        }
        if record is not None:
            proposal = record.verdict.proposal
            row.update(
                decidido=record.decided_at.isoformat(),
                direccion=proposal.direction.value,
                probabilidad=_num(proposal.probability),
                veredicto=record.verdict.decision.value,
                motivo=proposal.reason,
                motivos_riesgo=list(record.verdict.reasons),
                votos=[
                    {
                        "estrategia": s.strategy_id,
                        "direccion": s.direction.value,
                        "fuerza": _num(s.strength),
                        "confianza": _num(s.confidence),
                        "motivo": s.reason,
                    }
                    for s in proposal.contributing_signals
                ],
            )
        rows.append(row)
    return rows


# ------------------------------------------------------------------------------------------------ escáner


def _frame_label(source: object) -> str | None:
    """Marco de las velas de un activo para la app (``yahoo:15m`` → ``15 min``); ``None`` si no se sabe."""
    if not isinstance(source, str):
        return None
    from engine.timeframes import bar_frame

    return frame_label(bar_frame(source))


def scanner_view(record_path: Path) -> dict[str, Any]:
    """El registro de S29 (``realtime_universe.json``) o una explicación de por qué aún no hay."""
    if not record_path.exists():
        return {
            "activo": False,
            "explicacion": "El motor en tiempo real (S29) está apagado o aún no ha montado la lista de hoy.",
            "activos": [],
            "fuera": [],
            "avisos": [],
        }
    try:
        data = json.loads(record_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("la lista del día no es un objeto JSON")
    except (OSError, ValueError):
        return {
            "activo": False,
            "explicacion": "No se pudo leer la lista del día.",
            "activos": [],
            "fuera": [],
            "avisos": [],
        }
    return {
        "activo": True,
        "sesion": data.get("session"),
        "actualizado": data.get("at"),
        "lineas_usadas": data.get("lines_used"),
        "lineas_max": data.get("max_lines"),
        "activos": [
            {
                "simbolo": a.get("symbol"),
                "clase": a.get("asset_class"),
                "motivo": a.get("why"),
                "marco": _frame_label(a.get("source")),
            }
            for a in data.get("assets", [])
        ],
        "fuera": list(data.get("left_out", [])),
        "avisos": list(data.get("warnings", [])),
    }


# ------------------------------------------------------------------------------------------------ riesgo


def _daily_returns(points: Sequence[EquityPoint]) -> list[float]:
    by_day: dict[str, float] = {}
    for p in sorted(points, key=lambda e: e.at):
        by_day[p.at.date().isoformat()] = p.equity  # el último valor del día
    values = list(by_day.values())
    return [b / a - 1 for a, b in zip(values, values[1:], strict=False) if a > 0]


def _quantile(values: Sequence[float], q: float) -> float:
    ordered = sorted(values)
    pos = q * (len(ordered) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def risk_view(status: Mapping[str, Any], limits: RiskLimits, equity: Sequence[EquityPoint]) -> dict[str, Any]:
    """Cuánto podría perder la cuenta en un mal día y cómo va cada límite. Todo sobre el capital asignado."""
    capital = float(status.get("allocated_capital") or limits.allocated_capital)
    equity_now = float(status.get("equity") or capital)
    positions = [p for p in status.get("positions", []) if isinstance(p, Mapping)]
    per_position: list[dict[str, Any]] = []
    stop_total = 0.0
    gross = 0.0
    unprotected: list[str] = []
    caps: list[float] = []  # tope de cada posición: cambia según la clase (los ETF admiten más)
    for p in positions:
        qty = float(p.get("quantity") or 0.0)
        price = float(p.get("last_price") or p.get("avg_price") or 0.0)
        value = abs(qty) * price
        gross += value
        stop = p.get("stop")
        if stop is None:
            loss = None
            unprotected.append(str(p.get("symbol")))
        else:
            # Largo: pierde si baja hasta el stop; corto: si sube. Si el precio ya pasó el stop, 0 (sale ya).
            loss = max(0.0, (price - float(stop)) * qty)
            stop_total += loss
        per_position.append(
            {
                "simbolo": p.get("symbol"),
                "valor": value,
                "peso": value / capital if capital > 0 else None,
                "stop": stop,
                "perdida_si_salta_el_stop": loss,
            }
        )
        caps.append(limits.exposure_cap(str(p.get("asset_class") or "")))
    returns = _daily_returns(equity)
    historical: float | None = None
    if len(returns) >= MIN_DAYS_FOR_HISTORY:
        historical = max(0.0, -_quantile(returns, BAD_DAY_QUANTILE) * equity_now)
    daily_pnl = float(status.get("daily_pnl") or 0.0)
    drawdown = float(status.get("drawdown") or 0.0)
    weights = [(r["peso"] or 0.0, cap) for r, cap in zip(per_position, caps, strict=True)]
    biggest, biggest_cap = max(weights, key=lambda x: x[0] / x[1], default=(0.0, limits.max_exposure_per_asset))
    limites = [
        {
            "nombre": "Pérdida máxima del día",
            "limite": limits.max_daily_loss,
            "usado": max(0.0, -daily_pnl / capital) if capital > 0 else 0.0,
            "explicacion": "Si se alcanza, no entra nada nuevo hasta mañana.",
        },
        {
            "nombre": "Caída máxima total",
            "limite": limits.max_total_drawdown,
            "usado": drawdown,
            "explicacion": (
                "Si se alcanza, salta el kill-switch."
                if limits.kill_switch_auto
                else "Si se alcanza, el bot NO se para solo: el kill-switch es manual («Parar todo»)."
            ),
        },
        {
            "nombre": "Exposición total",
            "limite": limits.max_gross_exposure,
            "usado": gross / capital if capital > 0 else 0.0,
            "explicacion": "Suma de todas las posiciones frente al capital asignado "
            + ("(usa margen de la cuenta)." if limits.leverage > 1 else "(sin apalancamiento)."),
        },
        {
            "nombre": "Mayor posición",
            "limite": biggest_cap,
            "usado": biggest,
            "explicacion": "La posición más cerca de su tope. Ninguna entrada nueva puede pesar más que esto.",
        },
        {
            "nombre": "Riesgo por operación",
            "limite": limits.risk_per_trade,
            "usado": None,
            "explicacion": "Lo máximo que se pierde en una operación si salta su stop.",
        },
    ]
    return {
        "capital_asignado": capital,
        "equity": equity_now,
        "mal_dia": {
            "si_saltan_todos_los_stops": stop_total,
            "peor_dia_historico_5pct": historical,
            "sin_stop": unprotected,
            "explicacion": (
                "Si todos los stops saltaran a la vez, la cuenta perdería como mucho la primera cifra (sin contar "
                "huecos de apertura). La segunda es la pérdida de un día malo de los que ya han pasado (1 de cada 20)."
            ),
        },
        "posiciones": per_position,
        "limites": limites,
        "cortos_permitidos": limits.allow_short,
        "operaciones_max_dia": limits.max_trades_per_day,
    }


# ------------------------------------------------------------------------------------------------ paper / real


def _summary(journal_path: Path) -> dict[str, Any] | None:
    if not journal_path.exists():
        return None
    journal = read_journal(journal_path)
    stats = agent_stats(journal.decisions, journal.fills, journal.equity)
    return {"resumen": stats["resumen"], "cuenta": stats["cuenta"], "decisiones": stats["decisiones"]}


def paper_vs_real(state_dir: Path, journal_path: Path) -> list[dict[str, Any]]:
    """Columnas: paper de IBKR, perfiles de paper interno (S32) y dinero real (S33, apagado si no existe)."""
    out: list[dict[str, Any]] = [
        {"nombre": "Paper IBKR", "tipo": "paper", "datos": _summary(journal_path), "nota": None},
    ]
    paper_dir = state_dir / "paper"
    if paper_dir.is_dir():
        # Los perfiles de la competición tienen su propia pantalla (product_api.competicion).
        folders = (p for p in paper_dir.iterdir() if p.is_dir() and not p.name.startswith("_"))
        for profile in sorted(p for p in folders if not (p / "punto.json").exists()):
            out.append(
                {
                    "nombre": f"Paper interno · {profile.name}",
                    "tipo": "paper_interno",
                    "datos": _summary(profile / "journal.jsonl"),
                    "nota": "Simulador con los mismos precios reales; nunca envía órdenes a IBKR.",
                }
            )
    real = _summary(state_dir / "real" / "journal.jsonl")
    out.append(
        {
            "nombre": "Dinero real",
            "tipo": "real",
            "datos": real,
            "nota": None if real else REAL_OFF,
        }
    )
    return out


# ------------------------------------------------------------------------------------------------ rutas


def add_routes(
    app: FastAPI,
    deps: Sequence[Any],
    *,
    state_dir: Path,
    journal_path: Path,
    status: Callable[[], Mapping[str, Any]],
    limits: Callable[[], RiskLimits],
    last_closes: Callable[[Collection[str]], Mapping[str, float]],
    record_path: Path | None = None,
) -> None:
    """Registra ``/mercado``, ``/escaner``, ``/riesgo`` y ``/paper-real``."""
    guard = list(deps)
    record = record_path or state_dir / "realtime_universe.json"

    def journal() -> Any:
        return read_journal(journal_path) if journal_path.exists() else None

    @app.get("/mercado", dependencies=guard)
    def mercado() -> dict[str, Any]:
        j = journal()
        rows = market_view(j.decisions if j else [], status(), last_closes)
        return {"actualizado": datetime.now().astimezone().isoformat(timespec="seconds"), "activos": rows}

    @app.get("/escaner", dependencies=guard)
    def escaner() -> dict[str, Any]:
        return scanner_view(record)

    @app.get("/riesgo", dependencies=guard)
    def riesgo() -> dict[str, Any]:
        j = journal()
        return risk_view(status(), limits(), j.equity if j else [])

    @app.get("/paper-real", dependencies=guard)
    def paper_real() -> dict[str, Any]:
        return {"columnas": paper_vs_real(state_dir, journal_path)}
