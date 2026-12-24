"""«¿Listo para dinero real?» (bloque S44): criterios objetivos para pasar de paper a real. Solo lee, nunca opera.

Python -m tools.listo_para_real [--diario RUTA] [--backtest RUTA] [--json]

Lee el diario del paper de IBKR (``config/engine``) y, si existen, los del paper interno
(``engine_state/paper/*/journal.jsonl``). Calcula cada criterio del plan (``docs/PLAN_DINERO_REAL.md``) y muestra
✓/✗ y qué falta. Los umbrales están en ``config/real.example.yaml`` (clave ``plan:``). Código de salida: 0 si todo ✓,
1 si falta algo (para usarlo desde scripts).

Fórmulas (Bailey y López de Prado 2012/2014; Sharpe POR PERIODO, retornos diarios):

    PSR(SR*) = Φ( (SR − SR*) · sqrt(T − 1) / sqrt(1 − γ3·SR + (γ4 − 1)/4 · SR²) )
    MinTRL   = 1 + (1 − γ3·SR + (γ4 − 1)/4 · SR²) · ( Φ⁻¹(1 − α) / (SR − SR*) )²
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import NormalDist
from typing import Any

from core.config import load_config
from core.contracts import RiskDecision
from engine.journal import MemoryJournal, read_journal
from engine.trade_ledger import TradeLedger
from validation.deflated_sharpe import probabilistic_sharpe_ratio, sample_skew_kurtosis
from validation.metrics import max_drawdown, sharpe_ratio

_NORMAL = NormalDist()
INCIDENT_WORDS = ("error", "fallo", "desconect", "caíd", "caid", "incidente", "kill", "reinici")


@dataclass(frozen=True, slots=True)
class PlanConfig:
    """Umbrales del plan (por defecto, los de ``docs/PLAN_DINERO_REAL.md``)."""

    min_days: int = 90
    min_trades: int = 100
    min_psr: float = 0.95
    min_profit_factor: float = 1.2
    max_dd_ratio: float = 1.5
    max_cost_ratio: float = 1.25  # costes reales / previstos
    quiet_days: int = 28  # sin incidentes graves en las últimas N días

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> PlanConfig:
        d = data or {}
        base = cls()
        return cls(**{k: type(getattr(base, k))(d.get(k, getattr(base, k))) for k in cls.__slots__})

    @classmethod
    def from_config(cls) -> PlanConfig:
        raw = load_config("real").get("plan") or {}
        return cls.from_dict(raw.get("criteria") if isinstance(raw, dict) else None)


# ---------------------------------------------------------------------------------------------- fórmulas


def min_track_record_length(
    sharpe: float, benchmark_sharpe: float, skew: float, kurtosis: float, alpha: float = 0.05
) -> float:
    """MinTRL (nº de observaciones) para afirmar con confianza ``1 − alpha`` que el Sharpe supera el de referencia.

    ``inf`` si el Sharpe no supera la referencia; ``nan`` si faltan datos. Unidades: por periodo (como el PSR).
    """
    if not 0 < alpha < 1:
        raise ValueError("alpha debe estar entre 0 y 1")
    if not all(math.isfinite(v) for v in (sharpe, benchmark_sharpe, skew, kurtosis)):
        return math.nan
    term = 1.0 - skew * sharpe + (kurtosis - 1.0) / 4.0 * sharpe**2
    if term <= 0:
        return math.nan
    if sharpe <= benchmark_sharpe:
        return math.inf
    return 1.0 + term * (_NORMAL.inv_cdf(1.0 - alpha) / (sharpe - benchmark_sharpe)) ** 2


def daily_returns(points: Sequence[tuple[datetime, float]]) -> list[float]:
    """Retornos simples entre cierres diarios (último valor de cada día UTC)."""
    last: dict[Any, float] = {}
    for at, equity in sorted(points):
        last[at.astimezone(UTC).date()] = equity
    values = list(last.values())
    out: list[float] = []
    for prev, cur in zip(values, values[1:], strict=False):
        if prev <= 0:
            break
        out.append(cur / prev - 1.0)
    return out


def profit_factor(pnls: Sequence[float]) -> float:
    """Ganancias netas / pérdidas netas. Sin pérdidas y con ganancias → inf; sin operaciones → nan."""
    wins = math.fsum(p for p in pnls if p > 0)
    losses = -math.fsum(p for p in pnls if p < 0)
    if not pnls:
        return math.nan
    if losses == 0:
        return math.inf if wins > 0 else math.nan
    return wins / losses


# ---------------------------------------------------------------------------------------------- criterios


@dataclass(frozen=True, slots=True)
class Criterion:
    key: str
    nombre: str
    ok: bool
    valor: str
    objetivo: str
    falta: str  # qué falta, en llano ("" si ✓)


@dataclass(slots=True)
class Report:
    fuente: str
    criterios: list[Criterion] = field(default_factory=list)
    detalle: dict[str, float] = field(default_factory=dict)

    @property
    def listo(self) -> bool:
        return bool(self.criterios) and all(c.ok for c in self.criterios)


def _num(x: float, nd: int = 2) -> str:
    return "—" if not math.isfinite(x) else f"{x:,.{nd}f}"


def evaluate(
    journal: MemoryJournal,
    *,
    source: str,
    now: datetime,
    plan: PlanConfig,
    backtest_drawdown: float | None,
) -> Report:
    rep = Report(source)
    add = rep.criterios.append
    points = [(e.at, e.equity) for e in journal.equity]

    # 1) tiempo en paper
    days = (max(a for a, _ in points) - min(a for a, _ in points)).total_seconds() / 86400 if len(points) > 1 else 0.0
    add(
        Criterion(
            "dias",
            "Tiempo en paper",
            days >= plan.min_days,
            f"{days:.0f} días",
            f"≥ {plan.min_days} días",
            "" if days >= plan.min_days else f"faltan {math.ceil(plan.min_days - days)} días",
        )
    )

    # 2) operaciones cerradas
    ledger = TradeLedger()
    for fill in journal.fills:
        ledger.on_fill(fill)
    pnls = [o.net_pnl for o in ledger.closed]
    n = len(pnls)
    add(
        Criterion(
            "operaciones",
            "Operaciones cerradas",
            n >= plan.min_trades,
            str(n),
            f"≥ {plan.min_trades}",
            "" if n >= plan.min_trades else f"faltan {plan.min_trades - n} operaciones",
        )
    )

    # 3) PSR frente a Sharpe 0 (y MinTRL)
    rets = daily_returns(points)
    skew, kurt = sample_skew_kurtosis(rets)
    sr = sharpe_ratio(rets) if len(rets) > 1 else math.nan
    psr = probabilistic_sharpe_ratio(sr, 0.0, len(rets), skew, kurt)
    mintrl = min_track_record_length(sr, 0.0, skew, kurt, alpha=1.0 - plan.min_psr)
    rep.detalle.update(psr=psr, sharpe_diario=sr, mintrl_dias=mintrl, dias_con_datos=float(len(rets)))
    if math.isfinite(psr):
        falta = (
            ""
            if psr >= plan.min_psr
            else (
                "el Sharpe no supera 0 (ahora mismo no hay ventaja demostrada)"
                if not math.isfinite(mintrl) or mintrl == math.inf
                else f"hacen falta ~{math.ceil(mintrl)} días con datos (hay {len(rets)}), si el rendimiento se mantiene"
            )
        )
    else:
        falta = "faltan datos: hace falta más historial de equity"
    add(
        Criterion(
            "psr",
            "Sharpe probabilístico (PSR vs 0)",
            math.isfinite(psr) and psr >= plan.min_psr,
            _num(psr, 3),
            f"≥ {plan.min_psr:g}",
            falta,
        )
    )

    # 4) factor de beneficio neto
    pf = profit_factor(pnls)
    rep.detalle["factor_beneficio"] = pf
    ok_pf = math.isfinite(pf) and pf >= plan.min_profit_factor or pf == math.inf
    add(
        Criterion(
            "factor_beneficio",
            "Factor de beneficio neto de costes",
            bool(ok_pf) and n > 0,
            _num(pf),
            f"≥ {plan.min_profit_factor:g}",
            "" if ok_pf and n > 0 else "las ganancias netas no superan lo bastante a las pérdidas",
        )
    )

    # 5) drawdown paper vs backtest
    dd = max_drawdown(sorted(points)) if len(points) > 1 else math.nan
    rep.detalle["drawdown_paper"] = dd
    if backtest_drawdown is None or not math.isfinite(dd):
        add(
            Criterion(
                "drawdown",
                "Caída máxima paper frente a backtest",
                False,
                "—",
                f"≤ {plan.max_dd_ratio:g}× la del backtest",
                "falta el diario del backtest (--backtest) o la equity del paper",
            )
        )
    else:
        limit = backtest_drawdown * plan.max_dd_ratio
        ok = dd <= limit
        add(
            Criterion(
                "drawdown",
                "Caída máxima paper frente a backtest",
                ok,
                f"{dd:.1%} (backtest {backtest_drawdown:.1%})",
                f"≤ {limit:.1%}",
                "" if ok else "el paper cae más de lo que decía el backtest: el modelo es demasiado optimista",
            )
        )

    # 6) costes reales dentro de lo previsto
    real_costs = math.fsum(f.costs for f in journal.fills)
    expected = math.fsum(
        d.verdict.estimated_costs
        for d in journal.decisions
        if d.verdict.decision is not RiskDecision.BLOCK and d.verdict.approved_quantity > 0
    )
    if expected > 0 and journal.fills:
        ratio = real_costs / expected
        ok = ratio <= plan.max_cost_ratio
        rep.detalle["costes_real_sobre_previsto"] = ratio
        add(
            Criterion(
                "costes",
                "Costes y deslizamiento reales vs previstos",
                ok,
                f"{ratio:.2f}× lo previsto",
                f"≤ {plan.max_cost_ratio:g}×",
                "" if ok else "pagas más costes de los previstos: revisa spread/slippage del modelo",
            )
        )
    else:
        add(
            Criterion(
                "costes",
                "Costes y deslizamiento reales vs previstos",
                False,
                "—",
                f"≤ {plan.max_cost_ratio:g}×",
                "no hay operaciones con costes previstos para comparar",
            )
        )

    # 7) sin incidentes graves las últimas N semanas
    since = now - timedelta(days=plan.quiet_days)
    kill = [e.at for e in journal.equity if e.kill_switch_active and e.at >= since]
    notes = [n_.at for n_ in journal.notes if n_.at >= since and any(w in n_.message.lower() for w in INCIDENT_WORDS)]
    bad = len(kill) + len(notes)
    covered = bool(points) and (now - min(a for a, _ in points)).days >= plan.quiet_days
    ok = bad == 0 and covered
    add(
        Criterion(
            "incidentes",
            f"Sin incidentes graves ({plan.quiet_days} días)",
            ok,
            f"{bad} incidente(s)" if covered else "sin historial suficiente",
            "0",
            "" if ok else ("hubo kill-switch, errores o desconexiones" if bad else "aún no hay historial suficiente"),
        )
    )
    return rep


# ---------------------------------------------------------------------------------------------- lectura


def _backtest_drawdown(path: Path | None) -> float | None:
    if path is None:  # el último: ``backtest-*`` si se lanzó por consola y ``api-*`` si se lanzó desde la app
        runs = [p for name in ("backtest-*", "api-*") for p in Path("runs").glob(f"{name}/journal.jsonl")]
        path = max(runs, key=lambda p: p.stat().st_mtime, default=None)
    if path is None or not path.exists():
        return None
    pts = sorted((e.at, e.equity) for e in read_journal(path).equity)
    return max_drawdown(pts) if len(pts) > 1 else None


def default_sources() -> list[tuple[str, Path]]:
    main = Path(str(load_config("engine").get("journal_path") or "engine_state/journal.jsonl"))
    out = [("paper IBKR", main)]
    out += [(f"paper interno {p.parent.name}", p) for p in sorted(Path("engine_state/paper").glob("*/journal.jsonl"))]
    return out


def evaluate_all(
    sources: Sequence[tuple[str, Path]] | None = None,
    *,
    backtest: Path | None = None,
    now: datetime | None = None,
    plan: PlanConfig | None = None,
) -> list[Report]:
    """Un informe por diario existente. El primero es el principal (el que decide ``is_ready``)."""
    now = now or datetime.now(UTC)
    plan = plan or PlanConfig.from_config()
    bt = _backtest_drawdown(backtest)
    reports = [
        evaluate(read_journal(path), source=name, now=now, plan=plan, backtest_drawdown=bt)
        for name, path in (sources if sources is not None else default_sources())
        if path.exists()
    ]
    return reports


def is_ready(reports: Sequence[Report]) -> bool:
    """Decide el diario principal: el del paper de IBKR si existe; si no, el paper interno con más operaciones.

    Elegir «el mejor de varios» sería probar muchas veces hasta acertar (sesgo), por eso no se hace.
    """
    if not reports:
        return False
    primary = reports[0]
    if not primary.fuente.startswith("paper IBKR"):
        primary = max(reports, key=lambda r: next((int(c.valor) for c in r.criterios if c.key == "operaciones"), 0))
    return primary.listo


def check_default() -> tuple[bool, str]:
    """Para la puerta de S33: (¿todo ✓?, motivo). Cualquier fallo al leer cuenta como «no listo»."""
    try:
        reports = evaluate_all()
    except Exception as exc:  # noqa: BLE001 - cerrado ante dudas
        return False, f"no se pudo evaluar listo_para_real: {exc}"
    if is_ready(reports):
        return True, "listo para dinero real"
    return False, "listo_para_real no da todo ✓ (mira «¿Listo para dinero real?» en la app)"


def to_dict(reports: Sequence[Report]) -> dict[str, Any]:
    return {
        "listo": is_ready(reports),
        "fuentes": [
            {
                "fuente": r.fuente,
                "listo": r.listo,
                "criterios": [asdict(c) for c in r.criterios],
                "detalle": {k: (v if math.isfinite(v) else None) for k, v in r.detalle.items()},
            }
            for r in reports
        ],
        "aviso": "" if reports else "no hay diario de paper todavía: arranca el bot en paper",
    }


def render(reports: Sequence[Report]) -> str:
    if not reports:
        return "¿Listo para dinero real? NO. No hay diario de paper todavía: arranca el bot en paper."
    lines = [f"¿Listo para dinero real? {'SÍ' if is_ready(reports) else 'NO'}"]
    for r in reports:
        lines.append(f"\n{r.fuente}: {'todo ✓' if r.listo else 'falta algo'}")
        for c in r.criterios:
            lines.append(
                f"  {'✓' if c.ok else '✗'} {c.nombre}: {c.valor} (objetivo {c.objetivo})"
                + (f" — {c.falta}" if c.falta else "")
            )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="¿Listo para dinero real? (solo lectura)")
    p.add_argument("--diario", type=Path, default=None, help="journal.jsonl del paper (por defecto, el de engine)")
    p.add_argument("--backtest", type=Path, default=None, help="journal.jsonl del backtest de referencia")
    p.add_argument("--json", action="store_true", help="salida JSON (para la app)")
    args = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sources = [("paper IBKR", args.diario)] if args.diario else None
    reports = evaluate_all(sources, backtest=args.backtest)
    print(json.dumps(to_dict(reports), ensure_ascii=False, indent=2) if args.json else render(reports))
    return 0 if is_ready(reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
