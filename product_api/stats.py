"""Estadísticas del agente para la app (bloque S7b): aciertos, ganancias y pérdidas, por estrategia, activo y mes.

Todo sale del diario del motor (decisiones, ejecuciones y curva de equity) y es **neto de costes**. Reutiliza las
reglas de ``validation/metrics.py`` (una operación va de posición 0 a posición 0; si una ejecución da la vuelta se
parte en dos) para que la app y los informes de validación cuenten igual.

Atribución a estrategias: cada operación cerrada se asocia a la última decisión no bloqueada de ese activo, en el
mismo sentido, tomada antes de abrirla (la que la originó). Una estrategia "votó a favor" si su señal iba en el sentido
de la operación, "en contra" si iba en el contrario y "neutral" si votó FLAT. Su acierto es: a favor y ganó, o en
contra y perdió. Operaciones sin decisión reconocible (p. ej. posición adoptada de IBKR) cuentan en el total pero no se
atribuyen a ninguna estrategia.

Números no definidos (sin operaciones, sin pérdidas…) salen como ``null`` en el JSON: la app muestra "—".
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import date, datetime
from typing import Any

from core.contracts import DecisionRecord, Direction, Fill, Instrument, RiskDecision
from engine.journal import EquityPoint
from product_api.velas import FrameAt
from validation.metrics import (
    Trade,
    build_trade_book,
    expectancy,
    max_drawdown,
    observed_periods_per_year,
    profit_factor,
    sharpe_ratio,
    simple_returns,
    sortino_ratio,
    win_rate,
)

MAX_TRADES_LISTED = 300


def _num(x: float) -> float | None:
    """``nan``/``inf`` → ``None`` (JSON válido); el resto, redondeado para no mandar ruido de coma flotante."""
    return round(x, 10) if math.isfinite(x) else None


def _pf(trades: Sequence[Trade]) -> float | None | str:
    v = profit_factor(trades)
    return "inf" if v == math.inf else _num(v)


def _group(trades: Sequence[Trade]) -> dict[str, Any]:
    wins = [t.net_pnl for t in trades if t.net_pnl > 0]
    losses = [t.net_pnl for t in trades if t.net_pnl < 0]
    return {
        "operaciones": len(trades),
        "ganadoras": len(wins),
        "perdedoras": len(losses),
        "acierto": _num(win_rate(trades)),
        "resultado_neto": _num(math.fsum(t.net_pnl for t in trades)),
        "ganancias": _num(math.fsum(wins)),
        "perdidas": _num(math.fsum(losses)),
        "profit_factor": _pf(trades),
        "esperanza": _num(expectancy(trades)),
        "costes": _num(math.fsum(t.costs for t in trades)),
    }


def _streaks(trades: Sequence[Trade]) -> tuple[int, int]:
    best_w = best_l = cur_w = cur_l = 0
    for t in trades:
        if t.net_pnl > 0:
            cur_w, cur_l = cur_w + 1, 0
        elif t.net_pnl < 0:
            cur_w, cur_l = 0, cur_l + 1
        else:
            cur_w = cur_l = 0
        best_w, best_l = max(best_w, cur_w), max(best_l, cur_l)
    return best_w, best_l


class EntryDecisions:
    """La decisión que originó cada operación (ver «Atribución» arriba), sin recorrer el diario entero por cada una."""

    def __init__(self, decisions: Iterable[DecisionRecord]) -> None:
        self._rows: dict[tuple[Instrument, Direction], list[DecisionRecord]] = defaultdict(list)
        for d in decisions:
            if d.verdict.decision is not RiskDecision.BLOCK:
                self._rows[d.verdict.proposal.instrument, d.verdict.proposal.direction].append(d)
        for rows in self._rows.values():
            rows.sort(key=lambda d: d.decided_at)  # estable: a igual fecha manda la última apuntada

    def origin(self, trade: Trade) -> DecisionRecord | None:
        rows = self._rows.get((trade.instrument, trade.direction), [])
        i = bisect_right(rows, trade.opened_at, key=lambda d: d.decided_at)
        return rows[i - 1] if i else None


def _equity_metrics(points: Sequence[EquityPoint]) -> dict[str, Any]:
    curve = [(p.at, p.equity) for p in points]
    out: dict[str, Any] = {
        "rentabilidad": None,
        "max_drawdown": None,
        "sharpe": None,
        "sortino": None,
        "periodos_por_anio": None,
        "desde": curve[0][0].isoformat() if curve else None,
        "hasta": curve[-1][0].isoformat() if curve else None,
    }
    if len(curve) < 2 or curve[0][1] <= 0:
        return out
    ppy = observed_periods_per_year(curve)
    returns = simple_returns(curve)
    ppy_ok = math.isfinite(ppy) and ppy > 0
    out.update(
        rentabilidad=_num(curve[-1][1] / curve[0][1] - 1),
        max_drawdown=_num(max_drawdown(curve)),
        sharpe=_num(sharpe_ratio(returns, ppy)) if ppy_ok else None,
        sortino=_num(sortino_ratio(returns, ppy)) if ppy_ok else None,
        periodos_por_anio=_num(ppy) if ppy_ok else None,
    )
    return out


def _dedupe_curve(points: Iterable[EquityPoint]) -> list[EquityPoint]:
    """Curva ordenada con fechas estrictamente crecientes (si se repite una fecha, vale la última foto)."""
    by_time: dict[datetime, EquityPoint] = {}
    for p in sorted(points, key=lambda e: e.at):
        by_time[p.at] = p
    return list(by_time.values())


def agent_stats(
    decisions: Sequence[DecisionRecord],
    fills: Sequence[Fill],
    equity: Sequence[EquityPoint],
    since: date | None = None,
    frame_at: FrameAt | None = None,
) -> dict[str, Any]:
    """Estadísticas completas del agente desde ``since`` (incluido) o desde el principio.

    ``frame_at`` dice con qué velas se abrió cada operación (``product_api.velas``)."""

    def keep(at: datetime) -> bool:
        return since is None or at.date() >= since

    # Las operaciones y la decisión que las originó salen del diario entero. Con solo las ejecuciones desde ``since``,
    # el cierre de una posición abierta antes parecía una entrada al revés, inventaba una posición abierta y
    # descuadraba todas las operaciones siguientes de ese activo.
    book = build_trade_book(fills)
    trades = [t for t in book.closed if keep(t.closed_at)]
    entries = EntryDecisions(decisions)
    decisions = [d for d in decisions if keep(d.decided_at)]
    fills = [f for f in fills if keep(f.filled_at)]
    curve = _dedupe_curve(e for e in equity if keep(e.at))

    wins = [t for t in trades if t.net_pnl > 0]
    losses = [t for t in trades if t.net_pnl < 0]
    avg_win = math.fsum(t.net_pnl for t in wins) / len(wins) if wins else math.nan
    avg_loss = math.fsum(t.net_pnl for t in losses) / len(losses) if losses else math.nan
    best_streak, worst_streak = _streaks(trades)
    hold_hours = [(t.closed_at - t.opened_at).total_seconds() / 3600 for t in trades]

    summary = _group(trades) | {
        "abiertas": len(book.open_instruments),
        "ganancia_media": _num(avg_win),
        "perdida_media": _num(avg_loss),
        "ratio_ganancia_perdida": _num(avg_win / -avg_loss) if wins and losses else None,
        "mejor": _num(max((t.net_pnl for t in trades), default=math.nan)),
        "peor": _num(min((t.net_pnl for t in trades), default=math.nan)),
        "racha_ganadora": best_streak,
        "racha_perdedora": worst_streak,
        "duracion_media_horas": _num(math.fsum(hold_hours) / len(hold_hours)) if hold_hours else None,
        "costes_totales": _num(math.fsum(f.costs for f in fills)),
        "ejecuciones": len(fills),
    }

    verdicts = {v.value: 0 for v in RiskDecision}
    for d in decisions:
        verdicts[d.verdict.decision.value] += 1

    by_asset: dict[str, list[Trade]] = defaultdict(list)
    by_month: dict[str, list[Trade]] = defaultdict(list)
    by_direction: dict[str, list[Trade]] = defaultdict(list)
    for t in trades:
        by_asset[t.instrument.symbol].append(t)
        by_month[f"{t.closed_at:%Y-%m}"].append(t)
        by_direction[t.direction.value].append(t)

    strat: dict[str, dict[str, Any]] = {}
    attributed = 0
    listed: list[dict[str, Any]] = []
    for t in trades:
        entry = entries.origin(t)
        votes: dict[str, str] = {}
        if entry is not None:
            attributed += 1
            for s in entry.verdict.proposal.contributing_signals:
                if s.direction is Direction.FLAT:
                    stance = "neutral"
                else:
                    stance = "a_favor" if s.direction is t.direction else "en_contra"
                votes[s.strategy_id] = stance
                row = strat.setdefault(
                    s.strategy_id,
                    {"a_favor": [], "en_contra": 0, "en_contra_acertadas": 0, "neutral": 0},
                )
                if stance == "a_favor":
                    row["a_favor"].append(t)
                elif stance == "en_contra":
                    row["en_contra"] += 1
                    row["en_contra_acertadas"] += int(t.net_pnl < 0)
                else:
                    row["neutral"] += 1
        listed.append(
            {
                "simbolo": t.instrument.symbol,
                "direccion": t.direction.value,
                "abierta": t.opened_at.isoformat(),
                "cerrada": t.closed_at.isoformat(),
                "resultado_neto": _num(t.net_pnl),
                "resultado_bruto": _num(t.gross_pnl),
                "costes": _num(t.costs),
                "rentabilidad": _num(t.return_on_notional),
                "votos": votes,
                "velas": frame_at(t.instrument, t.opened_at) if frame_at else None,
            }
        )

    strategies = []
    for sid, row in sorted(strat.items()):
        favor: list[Trade] = row["a_favor"]
        right = sum(1 for t in favor if t.net_pnl > 0) + row["en_contra_acertadas"]
        judged = len(favor) + row["en_contra"]
        strategies.append(
            {
                "id": sid,
                "a_favor": _group(favor),
                "en_contra": row["en_contra"],
                "neutral": row["neutral"],
                "acierto_voto": _num(right / judged) if judged else None,
                "votos_juzgados": judged,
            }
        )

    return {
        "desde": since.isoformat() if since else None,
        "resumen": summary,
        "cuenta": _equity_metrics(curve),
        "decisiones": {"total": len(decisions), **verdicts},
        "por_activo": [{"simbolo": k} | _group(v) for k, v in sorted(by_asset.items())],
        "por_mes": [{"mes": k} | _group(v) for k, v in sorted(by_month.items())],
        "por_direccion": [{"direccion": k} | _group(v) for k, v in sorted(by_direction.items())],
        "por_estrategia": strategies,
        "atribuidas": attributed,
        "operaciones": list(reversed(listed))[:MAX_TRADES_LISTED],
    }
