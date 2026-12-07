"""``ValidationReport``: aprobado o rechazado, con motivos y métricas. Lo usan el motor (S5) y la API (S6).

Reglas:
- ``passed`` = TODOS los ``checks`` en verde. Cada check guarda su valor, su umbral y una explicación.
- Métrica no definida (``nan``) = suspenso de ese check: nunca se aprueba por falta de datos.
- Sin walk-forward no se aprueba (``require_walk_forward``): un backtest de un solo tramo es dentro de muestra.
- El Sharpe deflactado se calcula sobre los retornos POR PERIODO de lo que se juzga (la unión fuera de muestra
  del walk-forward, o la curva dada). Con varias pruebas hace falta la varianza de sus Sharpe (registro de C6).
- C6 (CPCV, robustez, Monte Carlo) añade sus propios ``ValidationCheck`` con ``extra_checks`` y la probabilidad de
  sobreajuste con ``pbo``: no hace falta cambiar esta clase.
- ``warnings`` avisa de cosas que no suspenden pero hay que mirar (anualización dudosa, posiciones abiertas).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from core.contracts import Fill
from validation.config import ValidationThresholds
from validation.deflated_sharpe import deflated_sharpe_from_returns
from validation.metrics import (
    EquityCurve,
    PerformanceMetrics,
    compute_metrics,
    observed_periods_per_year,
    simple_returns,
)
from validation.walk_forward import WalkForwardResult

# Si la curva tiene más o menos puntos por año que ``periods_per_year`` en más de este margen, se avisa.
_PPY_TOLERANCE = 0.25


@dataclass(frozen=True, slots=True)
class ValidationCheck:
    """Un filtro del informe. ``value``/``threshold`` pueden ser ``nan`` si no aplican."""

    name: str
    passed: bool
    value: float
    threshold: float
    detail: str


@dataclass(frozen=True, slots=True)
class WalkForwardSummary:
    """Lo esencial del walk-forward para el informe y la app."""

    n_folds: int
    positive_fold_fraction: float
    fold_test_starts: tuple[datetime, ...]
    fold_returns: tuple[float, ...]
    fold_sharpes: tuple[float, ...]

    @classmethod
    def from_result(cls, result: WalkForwardResult) -> WalkForwardSummary:
        return cls(
            n_folds=result.n_folds,
            positive_fold_fraction=result.positive_fold_fraction,
            fold_test_starts=tuple(f.window.test_start for f in result.folds),
            fold_returns=tuple(m.total_return for m in result.fold_metrics),
            fold_sharpes=tuple(m.sharpe for m in result.fold_metrics),
        )


@dataclass(frozen=True, slots=True)
class ValidationReport:
    """Veredicto de la validación. ``reasons`` explica por qué suspende (o que aprueba)."""

    passed: bool
    reasons: tuple[str, ...]
    metrics: PerformanceMetrics
    checks: tuple[ValidationCheck, ...]
    deflated_sharpe: float
    n_trials: int
    periods_per_year: float
    walk_forward: WalkForwardSummary | None = None
    pbo: float | None = None  # probabilidad de sobreajuste (CPCV, C6)
    warnings: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.checks:
            raise ValueError("un informe sin checks no puede aprobar ni suspender")
        if self.passed != all(c.passed for c in self.checks):
            raise ValueError("passed debe coincidir con que todos los checks estén en verde")
        if not self.reasons:
            raise ValueError("el informe siempre explica su veredicto")

    def to_dict(self) -> dict[str, Any]:
        """Diccionario listo para JSON (API). Valores no definidos o infinitos → ``None``."""
        wf = self.walk_forward
        return {
            "passed": self.passed,
            "reasons": list(self.reasons),
            "warnings": list(self.warnings),
            "start": self.metrics.start.isoformat(),
            "end": self.metrics.end.isoformat(),
            "metrics": {k: _json_float(v) for k, v in self.metrics.as_dict().items()},
            "deflated_sharpe": _json_float(self.deflated_sharpe),
            "n_trials": self.n_trials,
            "periods_per_year": self.periods_per_year,
            "pbo": None if self.pbo is None else _json_float(self.pbo),
            "checks": [
                {
                    "name": c.name,
                    "passed": c.passed,
                    "value": _json_float(c.value),
                    "threshold": _json_float(c.threshold),
                    "detail": c.detail,
                }
                for c in self.checks
            ],
            "walk_forward": None
            if wf is None
            else {
                "n_folds": wf.n_folds,
                "positive_fold_fraction": _json_float(wf.positive_fold_fraction),
                "fold_test_starts": [d.isoformat() for d in wf.fold_test_starts],
                "fold_returns": [_json_float(v) for v in wf.fold_returns],
                "fold_sharpes": [_json_float(v) for v in wf.fold_sharpes],
            },
        }

    def summary(self) -> str:
        """Resumen legible para la consola."""
        m = self.metrics
        lines = [
            f"Validación: {'APROBADA' if self.passed else 'RECHAZADA'} ({m.start.date()} → {m.end.date()})",
            f"Sharpe {_fmt(m.sharpe)} · Sortino {_fmt(m.sortino)} · Sharpe deflactado {_fmt(self.deflated_sharpe)}"
            f" ({self.n_trials} prueba(s))",
            f"Rentabilidad {_pct(m.total_return)} · anual {_pct(m.cagr)} · drawdown máx. {_pct(m.max_drawdown)}",
            f"Operaciones {m.n_trades} · acierto {_pct(m.win_rate)} · Profit Factor {_fmt(m.profit_factor)} · "
            f"expectancy {_fmt(m.expectancy)} · exposición {_pct(m.exposure)} · costes {m.total_costs:,.2f}",
        ]
        if self.walk_forward is not None:
            wf = self.walk_forward
            lines.append(f"Walk-forward: {wf.n_folds} ventanas, {_pct(wf.positive_fold_fraction)} positivas")
        lines += [f"{'✓' if c.passed else '✗'} {c.detail}" for c in self.checks]
        lines += [f"Aviso: {w}" for w in self.warnings]
        return "\n".join(lines)


def _json_float(value: float) -> float | None:
    return float(value) if math.isfinite(value) else None


def _fmt(value: float) -> str:
    return f"{value:.2f}" if math.isfinite(value) else ("∞" if value > 0 else "n/d")


def _pct(value: float) -> str:
    return f"{value:.1%}" if math.isfinite(value) else "n/d"


def _at_least(name: str, label: str, value: float, threshold: float, *, strict: bool = False) -> ValidationCheck:
    passed = value > threshold if strict else value >= threshold
    sign = ">" if strict else "≥"
    return ValidationCheck(
        name, bool(passed), value, threshold, f"{label}: {_fmt(value)} (mínimo {sign} {threshold:g})"
    )


def _at_most(name: str, label: str, value: float, threshold: float) -> ValidationCheck:
    return ValidationCheck(
        name, bool(value <= threshold), value, threshold, f"{label}: {_pct(value)} (máximo {threshold:.0%})"
    )


def _assemble(
    *,
    metrics: PerformanceMetrics,
    returns: Sequence[float],
    curve: EquityCurve,
    thresholds: ValidationThresholds,
    periods_per_year: float,
    walk_forward: WalkForwardResult | None,
    n_trials: int,
    trials_sharpe_variance: float | None,
    pbo: float | None,
    extra_checks: Sequence[ValidationCheck],
) -> ValidationReport:
    if n_trials < 1:
        raise ValueError("n_trials debe ser >= 1 (cada variante probada cuenta: registro de pruebas de C6)")
    dsr = deflated_sharpe_from_returns(returns, n_trials, trials_sharpe_variance)
    t = thresholds
    checks: list[ValidationCheck] = []
    if walk_forward is None:
        checks.append(
            ValidationCheck(
                "walk_forward",
                not t.require_walk_forward,
                math.nan,
                float(t.min_folds),
                "Walk-forward: no se ha hecho"
                + (" (obligatorio: un solo tramo es dentro de muestra)" if t.require_walk_forward else ""),
            )
        )
    else:
        n = walk_forward.n_folds
        checks.append(
            ValidationCheck(
                "walk_forward",
                n >= t.min_folds,
                float(n),
                float(t.min_folds),
                f"Walk-forward: {n} ventanas (mínimo {t.min_folds})",
            )
        )
        checks.append(
            _at_least(
                "positive_folds",
                "Ventanas de prueba positivas",
                walk_forward.positive_fold_fraction,
                t.min_positive_folds,
            )
        )
    checks += [
        _at_least("min_trades", "Operaciones cerradas", float(metrics.n_trades), float(t.min_trades)),
        _at_least("sharpe", "Sharpe anualizado (neto)", metrics.sharpe, t.min_sharpe),
        _at_most("max_drawdown", "Drawdown máximo", metrics.max_drawdown, t.max_drawdown),
        _at_least("profit_factor", "Profit Factor", metrics.profit_factor, t.min_profit_factor),
        _at_least("expectancy", "Expectancy por operación", metrics.expectancy, t.min_expectancy, strict=True),
        _at_least("deflated_sharpe", f"Sharpe deflactado ({n_trials} prueba(s))", dsr, t.min_deflated_sharpe),
    ]
    names = {c.name for c in checks}
    for extra in extra_checks:
        if extra.name in names:
            raise ValueError(f"check repetido: {extra.name}")
        names.add(extra.name)
        checks.append(extra)

    warnings: list[str] = []
    observed = observed_periods_per_year(curve)
    if math.isfinite(observed) and abs(observed / periods_per_year - 1) > _PPY_TOLERANCE:
        warnings.append(
            f"la curva tiene ~{observed:.0f} puntos/año y se anualiza con {periods_per_year:g}: "
            "revisa la frecuencia de la equity (Sharpe y Sortino dependen de ella)"
        )
    if metrics.open_trades:
        warnings.append(
            f"{metrics.open_trades} posición(es) abierta(s) al final: están en la equity pero no en las operaciones"
        )

    passed = all(c.passed for c in checks)
    failed = tuple(c.detail for c in checks if not c.passed)
    reasons = failed if failed else (f"Supera los {len(checks)} filtros de validación",)
    return ValidationReport(
        passed=passed,
        reasons=reasons,
        metrics=metrics,
        checks=tuple(checks),
        deflated_sharpe=dsr,
        n_trials=n_trials,
        periods_per_year=periods_per_year,
        walk_forward=None if walk_forward is None else WalkForwardSummary.from_result(walk_forward),
        pbo=pbo,
        warnings=tuple(warnings),
    )


def build_report(
    equity_curve: EquityCurve,
    fills: Sequence[Fill],
    *,
    periods_per_year: float,
    thresholds: ValidationThresholds,
    n_trials: int = 1,
    trials_sharpe_variance: float | None = None,
    pbo: float | None = None,
    extra_checks: Sequence[ValidationCheck] = (),
) -> ValidationReport:
    """Informe de UN backtest (curva neta + ejecuciones). Sin walk-forward: suspende si es obligatorio."""
    metrics = compute_metrics(equity_curve, fills, periods_per_year)
    return _assemble(
        metrics=metrics,
        returns=simple_returns(equity_curve),
        curve=equity_curve,
        thresholds=thresholds,
        periods_per_year=periods_per_year,
        walk_forward=None,
        n_trials=n_trials,
        trials_sharpe_variance=trials_sharpe_variance,
        pbo=pbo,
        extra_checks=extra_checks,
    )


def build_walk_forward_report(
    result: WalkForwardResult,
    *,
    periods_per_year: float,
    thresholds: ValidationThresholds,
    n_trials: int = 1,
    trials_sharpe_variance: float | None = None,
    pbo: float | None = None,
    extra_checks: Sequence[ValidationCheck] = (),
) -> ValidationReport:
    """Informe del walk-forward: juzga la unión de todas las ventanas de prueba (fuera de muestra)."""
    if result.n_folds == 0:
        raise ValueError("walk-forward sin ventanas: amplía el periodo o reduce train/test")
    return _assemble(
        metrics=result.metrics(periods_per_year),
        returns=result.stitched_returns,
        curve=result.stitched_curve,
        thresholds=thresholds,
        periods_per_year=periods_per_year,
        walk_forward=result,
        n_trials=n_trials,
        trials_sharpe_variance=trials_sharpe_variance,
        pbo=pbo,
        extra_checks=extra_checks,
    )
