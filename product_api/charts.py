"""Datos para los gráficos avanzados de la app (bloque S7c): velas con operaciones y stops, y Monte Carlo.

- ``candles``: velas del almacén de ``data/`` (las mismas que usa el motor) con las ejecuciones, las operaciones
  (entrada, salida y stop inicial, tomado de la decisión que la abrió) y las decisiones con el voto de cada estrategia.
  Los indicadores de cada estrategia (medias, Donchian, Bollinger, RSI) los dibuja la app con los parámetros de
  ``/estrategias``, para que cuadren con lo que ve el motor.
- ``trades_monte_carlo``: remezcla las operaciones cerradas (netas de costes) para ver el abanico de caminos de la
  cuenta y la distribución de la caída máxima (``validation/robustness.drawdown_monte_carlo``).
- ``asset_monte_carlo``: el Monte Carlo que usa el director (``portfolio/monte_carlo.simulate``: bootstrap de los
  retornos recientes del activo con stop y costes) más el abanico de precios.

Todo determinista (semilla fija): la misma petición da el mismo dibujo.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from core.contracts import Bar, DecisionRecord, Direction, Fill, Instrument, RiskDecision
from portfolio.monte_carlo import simple_returns, simulate
from validation.metrics import build_trade_book
from validation.robustness import ShuffleMethod, drawdown_monte_carlo, quantile

PERCENTILES = (0.05, 0.25, 0.5, 0.75, 0.95)


def _ts(at: datetime) -> int:
    return int(at.timestamp())


def _finite(x: float) -> float | None:
    return x if math.isfinite(x) else None


def candles(
    instrument: Instrument,
    bars: Sequence[Bar],
    decisions: Sequence[DecisionRecord],
    fills: Sequence[Fill],
    current_stop: float | None,
    limit: int,
) -> dict[str, Any]:
    bars = sorted(bars, key=lambda b: b.timestamp)[-limit:]
    own_fills = sorted((f for f in fills if f.instrument == instrument), key=lambda f: f.filled_at)
    own_decisions = sorted(
        (d for d in decisions if d.verdict.proposal.instrument == instrument), key=lambda d: d.decided_at
    )
    book = build_trade_book(own_fills)

    def entry_decision(direction: Direction, opened: datetime) -> DecisionRecord | None:
        best = None
        for d in own_decisions:
            p = d.verdict.proposal
            if d.decided_at > opened:
                break
            if p.direction is direction and d.verdict.decision is not RiskDecision.BLOCK:
                best = d
        return best

    trades = []
    for t in book.closed:
        entry_price = t.entry_notional / max(1e-12, _entry_qty(own_fills, t.opened_at, t.closed_at))
        d = entry_decision(t.direction, t.opened_at)
        stop = None
        if d is not None:
            dist = d.verdict.proposal.stop_distance
            stop = entry_price * (1 - dist) if t.direction is Direction.LONG else entry_price * (1 + dist)
        trades.append(
            {
                "direccion": t.direction.value,
                "entrada": _ts(t.opened_at),
                "salida": _ts(t.closed_at),
                "precio_entrada": entry_price,
                "resultado_neto": _finite(t.net_pnl),
                "stop_inicial": stop,
                "tipo_stop": d.verdict.proposal.stop_kind.value if d else None,
            }
        )

    return {
        "simbolo": instrument.symbol,
        "clase": instrument.asset_class.value,
        "velas": [
            {"t": _ts(b.timestamp), "o": b.open, "h": b.high, "l": b.low, "c": b.close, "v": b.volume} for b in bars
        ],
        "ejecuciones": [
            {"t": _ts(f.filled_at), "cantidad": f.quantity, "precio": f.price, "costes": f.costs} for f in own_fills
        ],
        "operaciones": trades,
        "abierta": bool(book.open_instruments),
        "stop_actual": current_stop,
        "decisiones": [
            {
                "t": _ts(d.decided_at),
                "direccion": d.verdict.proposal.direction.value,
                "veredicto": d.verdict.decision.value,
                "probabilidad": d.verdict.proposal.probability,
                "motivo": d.verdict.proposal.reason,
                "votos": [
                    {"estrategia": s.strategy_id, "voto": s.direction.value, "fuerza": s.strength}
                    for s in d.verdict.proposal.contributing_signals
                ],
            }
            for d in own_decisions
        ],
    }


def _entry_qty(fills: Sequence[Fill], opened: datetime, closed: datetime) -> float:
    """Cantidad que abrió o amplió la operación (para el precio medio de entrada)."""
    qty = 0.0
    position = 0.0
    for f in fills:
        if f.filled_at < opened or f.filled_at > closed:
            continue
        if position == 0 or (f.quantity > 0) == (position > 0):
            qty += abs(f.quantity)
        position += f.quantity
    return qty


def _fan(paths: list[list[float]]) -> list[dict[str, float]]:
    steps = len(paths[0]) if paths else 0
    out = []
    for i in range(steps):
        col = sorted(p[i] for p in paths)
        out.append({f"p{int(q * 100)}": quantile(col, q) for q in PERCENTILES} | {"paso": float(i)})
    return out


def trades_monte_carlo(
    pnls: Sequence[float],
    capital: float,
    *,
    n_sims: int,
    future_trades: int,
    drawdown_limit: float | None,
    seed: int = 42,
) -> dict[str, Any]:
    """Abanico de la cuenta en las próximas ``future_trades`` operaciones (bootstrap) y caída máxima remezclada."""
    if not pnls:
        return {"operaciones": 0}
    dd = drawdown_monte_carlo(
        pnls, capital, n_sims=n_sims, seed=seed, method=ShuffleMethod.PERMUTATION, limit=drawdown_limit
    )
    rng = random.Random(seed)
    paths: list[list[float]] = []
    finals: list[float] = []
    for _ in range(n_sims):
        eq = capital
        path = [eq]
        for pnl in rng.choices(list(pnls), k=future_trades):
            eq += pnl
            path.append(eq)
        paths.append(path)
        finals.append(eq)
    ordered = sorted(finals)
    lo, hi = ordered[0], ordered[-1]
    nbins = 30
    width = (hi - lo) / nbins or 1.0
    hist = [0] * nbins
    for v in finals:
        hist[min(nbins - 1, int((v - lo) / width))] += 1
    sample = [paths[i] for i in range(0, n_sims, max(1, n_sims // 40))][:40]
    return {
        "operaciones": len(pnls),
        "simulaciones": n_sims,
        "capital": capital,
        "futuras": future_trades,
        "abanico": _fan(paths),
        "caminos": sample,
        "final": {f"p{int(q * 100)}": quantile(ordered, q) for q in PERCENTILES}
        | {"prob_perder": sum(1 for v in finals if v < capital) / n_sims},
        "histograma": [{"desde": lo + i * width, "hasta": lo + (i + 1) * width, "n": n} for i, n in enumerate(hist)],
        "drawdown": {
            "real": dd.original_max_drawdown,
            "media": dd.mean_max_drawdown,
            "p50": dd.p50,
            "p90": dd.p90,
            "p95": dd.p95,
            "p99": dd.p99,
            "limite": dd.limit,
            "prob_superar_limite": dd.prob_exceeds_limit,
            "prob_ruina": dd.ruin_probability,
        },
    }


def asset_monte_carlo(
    bars: Sequence[Bar],
    *,
    direction: Direction,
    horizon: int,
    stop_distance: float,
    cost_fraction: float,
    lookback: int,
    n_sims: int,
    seed: int = 7,
) -> dict[str, Any]:
    """El Monte Carlo del director para este activo y el abanico de precios de los próximos ``horizon`` periodos."""
    bars = sorted(bars, key=lambda b: b.timestamp)[-(lookback + 1) :]
    returns = simple_returns(bars)
    if len(returns) < 20:
        return {"retornos": len(returns)}
    result = simulate(
        returns,
        direction=direction,
        horizon=horizon,
        stop_distance=stop_distance,
        cost_fraction=cost_fraction,
        n_paths=n_sims,
        seed=seed,
    )
    rng = random.Random(seed)
    last = bars[-1].close
    paths = []
    for _ in range(n_sims):
        price = last
        path = [price]
        for r in rng.choices(returns, k=horizon):
            price *= 1 + r
            path.append(price)
        paths.append(path)
    sign = 1 if direction is Direction.LONG else -1
    return {
        "retornos": len(returns),
        "ultimo": last,
        "ultimo_t": _ts(bars[-1].timestamp),
        "horizonte": horizon,
        "stop": last * (1 - sign * stop_distance),
        "probabilidad": result.probability,
        "resultado_medio": result.mean_return,
        "prob_stop": result.stop_rate,
        "simulaciones": result.n_paths,
        "abanico": _fan(paths),
        "caminos": [paths[i] for i in range(0, n_sims, max(1, n_sims // 30))][:30],
    }
