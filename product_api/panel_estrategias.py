"""Panel semanal por estrategia: qué gana cada una DE VERDAD en paper, neto de costes, y cómo va su validación.

``GET /estrategias/semanal?hasta=AAAA-MM-DD``. Solo lectura: enseña, no cambia votos, pesos ni riesgo.

- **Reparto del dinero**: cada operación cerrada del diario se reparte entre las estrategias que votaron A FAVOR al
  abrirla, en proporción a su voto (fuerza × confianza; la misma regla que el banquillo y el ML). Así la suma de todas
  las filas (más «sin atribuir») es exactamente el resultado neto de la cuenta: nada se cuenta dos veces.
- **Costes**: los del diario (``Fill.costs``). En paper con IBKR es la comisión real; el spread y el deslizamiento ya
  están dentro del precio de ejecución, es decir, dentro del resultado bruto.
- **Veredicto** (sobre todas sus operaciones hasta ``hasta``, en múltiplos del riesgo R): con menos de ``MIN_TRADES``
  no se dice nada; ``t >= 2`` gana, ``t <= -2`` pierde y, entre medias, no hay ventaja clara.
- **Validación**: último resultado de ``tools.validar_todo`` por marco (``validation_results.json``), aprobación y
  veto (``strategies_approved.json``) y banquillo (``strategy_bench.json``).
- **Por marco** (15 min, 30 min, 1 h): resultado y comisiones en puntos básicos del dinero movido, con el marco que la
  config actual da a cada símbolo (el reparto por símbolo es fijo; el diario no guarda el marco).
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from core.contracts import Direction, Instrument, RiskDecision
from engine.journal import read_journal
from engine.strategy_roster import (
    BUILDERS,
    CORE_IDS,
    active_ids,
    read_approvals,
    read_validation_results,
    roster_settings,
    validation_results_path,
)
from portfolio.voting import signal_vote
from product_api.stats import _entry_decision, _num
from validation.metrics import Trade, build_trade_book

MIN_TRADES = 20  # con menos operaciones, el resultado de una estrategia es casi todo suerte
CLEAR_T = 2.0
DEFAULT_WEEKS = 8
UNATTRIBUTED = "sin_atribuir"

FrameOf = Callable[[Instrument], str | None]


@dataclass(slots=True)
class _Tally:
    """Suma de la parte que le toca a una estrategia (o a un marco) de cada operación."""

    trades: int = 0
    wins: int = 0
    gross: float = 0.0
    costs: float = 0.0
    notional: float = 0.0
    rs: list[float] = field(default_factory=list)

    def add(self, trade: Trade, share: float, r: float | None) -> None:
        self.trades += 1
        self.wins += int(trade.net_pnl > 0)
        self.gross += trade.gross_pnl * share
        self.costs += trade.costs * share
        self.notional += trade.entry_notional * share
        if r is not None:
            self.rs.append(r)

    def to_dict(self) -> dict[str, Any]:
        return {
            "operaciones": self.trades,
            "ganadoras": self.wins,
            "bruto": _num(self.gross),
            "costes": _num(self.costs),
            "neto": _num(self.gross - self.costs),
            "costes_pb": _num(self.costs / self.notional * 1e4) if self.notional > 0 else None,
        }


@dataclass(frozen=True, slots=True)
class PanelInputs:
    """De dónde salen el estado de cada estrategia y el marco de cada símbolo (los tests ponen los suyos)."""

    approvals_path: Path
    veto_hours: float
    bench_path: Path
    frame_of: FrameOf = lambda _instrument: None

    @classmethod
    def from_config(cls) -> PanelInputs:
        from portfolio.strategy_bench import BenchConfig

        approvals, hours = roster_settings()
        return cls(approvals, hours, BenchConfig.from_config().state_path, frame_from_config())


def frame_from_config() -> FrameOf:
    """Marco (``15m``, ``30m``, ``1h``) de cada símbolo según ``config/live``; sin config legible, ninguno."""
    from engine.live import LiveConfig
    from engine.timeframes import scanner_source_for, source_frame

    try:
        live = LiveConfig.from_config()
    except (OSError, ValueError, KeyError):
        return lambda _instrument: None
    fixed = {a.instrument.symbol: a.source for a in live.assets}

    def frame(instrument: Instrument) -> str | None:
        source = fixed.get(instrument.symbol)
        if source is None:
            source = scanner_source_for(instrument, live.realtime.scanner_source, live.realtime.scanner_timeframes)
        return source_frame(source)

    return frame


def _shares(trade: Trade, decisions: Sequence[Any]) -> tuple[dict[str, float], float | None]:
    """``({estrategia: parte de la operación}, R neto)``; sin decisión reconocible, ``({}, None)``."""
    entry = _entry_decision(decisions, trade)
    if entry is None:
        return {}, None
    proposal = entry.verdict.proposal
    favor = {
        s.strategy_id: abs(signal_vote(s))
        for s in proposal.contributing_signals
        if s.direction is trade.direction and abs(signal_vote(s)) > 0
    }
    total = math.fsum(favor.values())
    risked = trade.entry_notional * proposal.stop_distance
    r = trade.net_pnl / risked if risked > 0 else None
    return ({k: v / total for k, v in favor.items()} if total > 0 else {}), r


def _verdict(rs: Sequence[float], trades: int) -> tuple[str, float | None, float | None]:
    """``(veredicto, R medio, t)``."""
    n = len(rs)
    mean = math.fsum(rs) / n if n else None
    t: float | None = None
    if mean is not None and n >= 2:
        var = math.fsum((r - mean) ** 2 for r in rs) / (n - 1)
        t = mean * math.sqrt(n / var) if var > 1e-18 else None
    if trades < MIN_TRADES or t is None:
        return "pocos_datos", mean, t
    return ("gana" if t >= CLEAR_T else "pierde" if t <= -CLEAR_T else "sin_ventaja_clara"), mean, t


def _read_bench(path: Path) -> dict[str, str]:
    """``{estrategia: motivo}`` del banquillo; archivo ausente o roto → nadie."""
    try:
        benched = json.loads(path.read_text(encoding="utf-8")).get("benched", {})
        return {str(k): str(v.get("reason", "")) for k, v in benched.items()}
    except (OSError, ValueError, AttributeError):
        return {}


def _status(
    sid: str,
    active: Sequence[str],
    approvals: Mapping[str, Mapping[str, Any]],
    benched: Mapping[str, str],
) -> tuple[str, bool]:
    """``(estado, vota)``: ``base`` (★, vota siempre), ``aprobada``, ``plazo_veto``, ``vetada``, ``banquillo`` o
    ``no_vota``."""
    if sid in benched:
        return "banquillo", False
    if sid in CORE_IDS:
        return "base", True
    entry = approvals.get(sid)
    if entry is None:
        return "no_vota", False
    if entry.get("vetoed"):
        return "vetada", False
    return ("aprobada", True) if sid in active else ("plazo_veto", False)


def _approvals(path: Path) -> dict[str, dict[str, Any]]:
    try:
        return read_approvals(path)
    except (OSError, ValueError):
        return {}


def weekly_panel(
    journal_path: Path, until: date, inputs: PanelInputs, *, weeks: int = DEFAULT_WEEKS, now: datetime | None = None
) -> dict[str, Any]:
    """Panel de los 7 días que acaban en ``until`` (incluido), con lo acumulado y las ``weeks`` últimas semanas."""
    since = until - timedelta(days=6)
    journal = read_journal(journal_path) if journal_path.exists() else None
    trades = [t for t in (build_trade_book(journal.fills).closed if journal else []) if t.closed_at.date() <= until]
    by_asset: dict[Instrument, list[Any]] = {}
    for d in journal.decisions if journal else []:
        if d.verdict.decision is not RiskDecision.BLOCK and d.verdict.proposal.direction is not Direction.FLAT:
            by_asset.setdefault(d.verdict.proposal.instrument, []).append(d)

    ends = [until - timedelta(days=7 * k) for k in reversed(range(weeks))]
    week: dict[str, _Tally] = {}
    total: dict[str, _Tally] = {}
    history: dict[str, list[float]] = {}
    frames: dict[str, _Tally] = {}
    all_week, all_time = _Tally(), _Tally()
    for t in trades:
        shares, r = _shares(t, by_asset.get(t.instrument, []))
        closed = t.closed_at.date()
        this_week = closed >= since
        all_time.add(t, 1.0, r)
        if this_week:
            all_week.add(t, 1.0, r)
        frames.setdefault(inputs.frame_of(t.instrument) or "otro", _Tally()).add(t, 1.0, r)
        age = (until - closed).days // 7
        for sid, share in (shares or {UNATTRIBUTED: 1.0}).items():
            total.setdefault(sid, _Tally()).add(t, share, r)
            if this_week:
                week.setdefault(sid, _Tally()).add(t, share, r)
            if age < weeks:
                history.setdefault(sid, [0.0] * weeks)[weeks - 1 - age] += t.net_pnl * share

    # El estado (vota, vetada...) es el de AHORA aunque se mire una semana pasada: el archivo no guarda su historia.
    now = now or datetime.now(UTC)
    approvals = _approvals(inputs.approvals_path)
    active = active_ids(inputs.approvals_path, now, inputs.veto_hours) if approvals else []
    benched = _read_bench(inputs.bench_path)
    results = read_validation_results(validation_results_path(inputs.approvals_path))
    rows: list[dict[str, Any]] = []
    for sid in dict.fromkeys([*CORE_IDS, *BUILDERS, *sorted(k for k in total if k != UNATTRIBUTED)]):
        tally = total.get(sid, _Tally())
        verdict, mean_r, t_stat = _verdict(tally.rs, tally.trades)
        state, votes = _status(sid, active, approvals, benched)
        rows.append(
            {
                "id": sid,
                "vota": votes,
                "estado": state,
                "motivo_banquillo": benched.get(sid),
                "validacion": [
                    {"marco": frame, "aprobada": bool(v["passed"]), "fecha": v["at"], "motivo": v["reason"]}
                    for frame, v in sorted(results.get(sid, {}).items())
                ],
                "semana": week.get(sid, _Tally()).to_dict(),
                "total": tally.to_dict() | {"r_medio": _opt(mean_r), "t": _opt(t_stat)},
                "semanas": [
                    {"hasta": e.isoformat(), "neto": _num(n)}
                    for e, n in zip(ends, history.get(sid, [0.0] * weeks), strict=True)
                ],
                "veredicto": verdict,
            }
        )
    order = {sid: i for i, sid in enumerate(r["id"] for r in rows)}
    rows.sort(key=lambda r: (not r["vota"], r["total"]["operaciones"] == 0, -(r["total"]["neto"] or 0), order[r["id"]]))
    lost = total.get(UNATTRIBUTED)
    return {
        "desde": since.isoformat(),
        "hasta": until.isoformat(),
        "minimo_operaciones": MIN_TRADES,
        "semana": all_week.to_dict(),
        "total": all_time.to_dict(),
        "estrategias": rows,
        "sin_atribuir": lost.to_dict() if lost else None,
        "por_marco": [{"marco": k} | v.to_dict() for k, v in sorted(frames.items(), key=lambda kv: _frame_key(kv[0]))],
        "texto": _text(rows, all_week, all_time),
    }


def _opt(x: float | None) -> float | None:
    return None if x is None else _num(x)


def _frame_key(frame: str) -> tuple[int, str]:
    order = ("15m", "30m", "1h")
    return (order.index(frame) if frame in order else len(order), frame)


def _names(rows: Sequence[Mapping[str, Any]]) -> str:
    """Nombres como los enseña la app: ``pullback_trend_v1`` → ``Pullback trend · v1``."""
    out = []
    for r in rows:
        base, _, version = str(r["id"]).rpartition("_v")
        name = (base or str(r["id"])).replace("_", " ").capitalize()
        out.append(f"{name} · v{version}" if base else name)
    return ", ".join(out)


def _text(rows: Sequence[Mapping[str, Any]], week: _Tally, total: _Tally) -> str:
    """La conclusión en una o dos frases, sin prometer nada que los datos no digan."""
    if total.trades == 0:
        return "Aún no hay operaciones cerradas: el panel se llena solo cuando el bot cierre la primera."
    parts = []
    winning = [r for r in rows if r["veredicto"] == "gana"]
    losing = [r for r in rows if r["veredicto"] == "pierde"]
    if winning:
        parts.append(f"Ganan de verdad: {_names(winning)}.")
    if losing:
        parts.append(f"Pierden de verdad: {_names(losing)}.")
    if not winning and not losing:
        parts.append(
            f"Todavía no se puede decir qué estrategia gana: hacen falta al menos {MIN_TRADES} operaciones cerradas "
            f"por estrategia y una diferencia clara (hay {total.trades} en total)."
        )
    if week.trades == 0:
        parts.append("Esta semana no se cerró ninguna operación.")
    return " ".join(parts)


def default_until(now: datetime | None = None) -> date:
    return (now or datetime.now(UTC)).date()


__all__ = ["PanelInputs", "weekly_panel", "frame_from_config", "default_until", "MIN_TRADES"]
