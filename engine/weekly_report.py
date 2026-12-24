"""Informe semanal «presente frente a backtest» (bloque S32).

Compara, para la semana que termina en ``hasta``, cada paper en marcha (IBKR paper y los paper internos de
``engine.paper_twin``) con lo que prometía el backtest:

- Operaciones cerradas, % de aciertos, R medio y resultado neto de costes (con ``engine.trade_ledger``: el riesgo de
  cada operación sale del stop con el que se abrió).
- Rentabilidad y caída máxima de la semana (curva de capital del diario).
- Ahorro de ejecución de S31 (notas ``ejecución:`` del diario, ``execution.order_style.summarize``).
- Frente al backtest: R medio, % de aciertos y operaciones por semana del backtest entero. Si el presente va
  claramente peor (``r_gap`` R por debajo con al menos ``min_trades`` operaciones) se avisa. Solo informa: no cambia
  nada del motor.

Uso: ``python -m engine.weekly_report --fuente ibkr=engine_state/journal.jsonl
--fuente interno=engine_state/paper/base/journal.jsonl --backtest runs/backtest-X/journal.jsonl``.
Guarda ``reports/semanal-<fecha>.md`` y ``.json``.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.contracts import Direction, Instrument
from core.files import utf8_output, write_text
from engine.journal import MemoryJournal, read_journal
from engine.narrator import count
from engine.trade_ledger import TradeLedger
from execution.order_style import parse_execution_note, summarize

WEEK = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class PeriodStats:
    """Resumen de un diario en un periodo."""

    trades: int
    win_rate: float | None
    avg_r: float | None
    net_pnl: float
    return_pct: float | None
    max_drawdown: float | None
    trades_per_week: float
    execution: dict[str, Any]


def _stop_hints(journal: MemoryJournal) -> list[tuple[datetime, Instrument, float]]:
    """Stop de cada entrada aprobada (momento, activo, distancia) para medir el riesgo de cada operación."""
    out = []
    for d in journal.decisions:
        p = d.verdict.proposal
        if p.direction is not Direction.FLAT and d.verdict.approved_quantity > 0 and p.stop_distance > 0:
            out.append((d.decided_at, p.instrument, p.stop_distance))
    return out


def period_stats(journal: MemoryJournal, start: datetime | None, end: datetime) -> PeriodStats:
    """Estadísticas de las operaciones CERRADAS en ``[start, end)`` (``start=None``: desde el principio)."""
    hints = _stop_hints(journal)
    ledger = TradeLedger()
    outcomes = []
    for fill in sorted(journal.fills, key=lambda f: f.filled_at):
        if fill.filled_at >= end:
            break
        hint = next((s for at, inst, s in reversed(hints) if inst == fill.instrument and at <= fill.filled_at), None)
        for o in ledger.on_fill(fill, hint):
            if start is None or o.closed_at >= start:
                outcomes.append(o)
    rs = [o.r_multiple for o in outcomes]
    equity = [e for e in journal.equity if (start is None or e.at >= start) and e.at < end]
    ret = dd = None
    if len(equity) >= 2 and equity[0].equity > 0:
        ret = equity[-1].equity / equity[0].equity - 1
        peak, dd = equity[0].equity, 0.0
        for e in equity:
            peak = max(peak, e.equity)
            dd = max(dd, 1 - e.equity / peak if peak > 0 else 0.0)
    first = start if start is not None else (journal.fills[0].filled_at if journal.fills else end)
    weeks = max((end - first) / WEEK, 1e-9)
    records = []
    for n in journal.notes:
        if (start is None or n.at >= start) and n.at < end:
            rec = parse_execution_note(n.message, n.at, n.instrument)
            if rec is not None:
                records.append(rec)
    return PeriodStats(
        trades=len(outcomes),
        win_rate=None if not rs else sum(1 for r in rs if r > 0) / len(rs),
        avg_r=None if not rs else sum(rs) / len(rs),
        net_pnl=sum(o.net_pnl for o in outcomes),
        return_pct=ret,
        max_drawdown=dd,
        trades_per_week=len(outcomes) / weeks,
        execution=summarize(records),
    )


def compare(
    present: PeriodStats, backtest: PeriodStats | None, *, r_gap: float = 0.5, min_trades: int = 5
) -> list[str]:
    """Avisos del presente frente al backtest (vacío = nada raro o pocos datos)."""
    if backtest is None:
        return ["sin backtest de referencia"]
    warnings: list[str] = []
    if present.trades < min_trades:
        closed = count(present.trades, "operación cerrada", "operaciones cerradas")
        warnings.append(f"solo {closed}: aún no se puede comparar")
        return warnings
    if present.avg_r is not None and backtest.avg_r is not None and present.avg_r < backtest.avg_r - r_gap:
        warnings.append(
            f"R medio {present.avg_r:+.2f} frente a {backtest.avg_r:+.2f} del backtest: va peor de lo esperado"
        )
    if backtest.trades_per_week > 0:
        ratio = present.trades_per_week / backtest.trades_per_week
        if ratio < 0.5 or ratio > 2:
            warnings.append(
                f"{present.trades_per_week:.1f} operaciones/semana frente a {backtest.trades_per_week:.1f} del "
                "backtest: el motor no se comporta como en el backtest"
            )
    return warnings


def _fmt(value: float | None, pattern: str) -> str:
    return "—" if value is None else format(value, pattern)


def weekly_report(
    sources: Mapping[str, MemoryJournal], backtest: MemoryJournal | None, end: datetime
) -> tuple[str, dict[str, Any]]:
    """Informe de la semana que termina en ``end``: texto en Markdown y datos en JSON."""
    start = end - WEEK
    bt = period_stats(backtest, None, end) if backtest is not None else None
    lines = [f"# Informe semanal · {start.date()} a {end.date()}", ""]
    data: dict[str, Any] = {"desde": start.isoformat(), "hasta": end.isoformat(), "fuentes": {}}
    if bt is not None:
        data["backtest"] = asdict(bt)
        lines.append(
            f"**Backtest de referencia:** {bt.trades} operaciones, aciertos {_fmt(bt.win_rate, '.0%')}, "
            f"R medio {_fmt(bt.avg_r, '+.2f')}, {bt.trades_per_week:.1f} operaciones/semana."
        )
        lines.append("")
    lines += [
        "| Paper | Operaciones | Aciertos | R medio | Neto | Semana | Caída máx. | Ahorro ejecución |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    warnings: dict[str, list[str]] = {}
    for name, journal in sources.items():
        st = period_stats(journal, start, end)
        warnings[name] = compare(st, bt)
        data["fuentes"][name] = {**asdict(st), "avisos": warnings[name]}
        lines.append(
            f"| {name} | {st.trades} | {_fmt(st.win_rate, '.0%')} | {_fmt(st.avg_r, '+.2f')} | {st.net_pnl:+.2f} | "
            f"{_fmt(st.return_pct, '+.2%')} | {_fmt(st.max_drawdown, '.2%')} | "
            f"{st.execution['ahorro_total']:+.2f} ({st.execution['ahorro_bps']:+.1f} pb) |"
        )
    lines.append("")
    for name, items in warnings.items():
        for w in items:
            lines.append(f"- **{name}:** {w}")
    return "\n".join(lines) + "\n", data


def main(argv: Sequence[str] | None = None) -> int:
    utf8_output()
    parser = argparse.ArgumentParser(description="Informe semanal: presente frente a backtest (S32)")
    parser.add_argument("--fuente", action="append", default=[], help="nombre=ruta/del/journal.jsonl")
    parser.add_argument("--backtest", type=Path, help="journal.jsonl de un backtest de referencia")
    parser.add_argument("--hasta", help="fin de la semana (AAAA-MM-DD, UTC); por defecto ahora")
    parser.add_argument("--salida", type=Path, default=Path("reports"))
    args = parser.parse_args(argv)
    sources: dict[str, MemoryJournal] = {}
    for item in args.fuente:
        name, _, path = item.partition("=")
        if not name or not path:
            parser.error(f"--fuente debe ser nombre=ruta: {item!r}")
        sources[name] = read_journal(Path(path))
    if not sources:
        parser.error("hace falta al menos una --fuente")
    end = datetime.fromisoformat(args.hasta).replace(tzinfo=UTC) if args.hasta else datetime.now(UTC)
    text, data = weekly_report(sources, read_journal(args.backtest) if args.backtest else None, end)
    args.salida.mkdir(parents=True, exist_ok=True)
    stem = args.salida / f"semanal-{end.date()}"
    write_text(stem.with_suffix(".md"), text)
    write_text(stem.with_suffix(".json"), json.dumps(data, indent=2, ensure_ascii=False))
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
