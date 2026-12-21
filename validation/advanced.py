"""Integra C6 (CPCV, PBO, registro de pruebas, robustez y Monte Carlo) en el ``ValidationReport`` de C4.

Uso típico (lo hará el motor, S5, al validar una estrategia):

1. Cada backtest de investigación se registra en ``TrialRegistry`` (también los malos).
2. Con la configuración elegida se hace el walk-forward (C4), CPCV (``run_cpcv``), la meseta de parámetros
   (``parameter_plateau``) y, si hay retornos guardados de todas las variantes, la PBO.
3. ``build_advanced_report`` junta todo: el nº de pruebas y la varianza de Sharpes salen del registro (Sharpe
   deflactado), y CPCV, PBO, meseta y Monte Carlo de drawdowns se añaden como ``ValidationCheck``.

Regla de C4 que se mantiene: lo que falta suspende. Si un filtro es obligatorio (``require`` en la config) y no se
ha hecho, su check sale en rojo con "no se ha hecho": nunca se aprueba por falta de datos.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from core.config import CONFIG_DIR, load_config
from core.paths import project_root
from validation.config import ValidationThresholds
from validation.cpcv import CpcvResult, CpcvSplit, PboResult, Span, probability_of_backtest_overfitting, run_cpcv
from validation.metrics import EquityCurve
from validation.report import ValidationCheck, ValidationReport, build_walk_forward_report
from validation.robustness import (
    DrawdownMonteCarloResult,
    MirrorGrid,
    PlateauResult,
    ShuffleMethod,
    drawdown_monte_carlo,
    parameter_plateau,
)
from validation.trial_registry import TrialRegistry
from validation.walk_forward import WalkForwardResult

REPO_ROOT = project_root()  # S22: la carpeta del repo, o AI_TRADER_HOME si está definida
CHECK_NAMES = ("cpcv_paths", "pbo", "robustness_plateau", "mc_drawdown")


@dataclass(frozen=True, slots=True)
class CpcvSettings:
    n_groups: int
    k_test: int
    embargo: timedelta  # en la config, null = el embargo de config/data (splits)
    min_positive_paths: float


@dataclass(frozen=True, slots=True)
class PboSettings:
    n_groups: int
    max_pbo: float


@dataclass(frozen=True, slots=True)
class RobustnessSettings:
    steps: tuple[float, ...]
    n_joint: int
    max_change: float
    max_drop: float
    min_fraction_ok: float
    seed: int


@dataclass(frozen=True, slots=True)
class MonteCarloSettings:
    n_sims: int
    seed: int
    method: ShuffleMethod
    max_drawdown_p95: float


@dataclass(frozen=True, slots=True)
class AdvancedSettings:
    """Sección ``advanced`` de ``config/validation.example.yaml`` ya validada (umbrales PROVISIONAL)."""

    registry_path: Path
    deflate_all_strategies: bool
    require: Mapping[str, bool]  # nombre de check → obligatorio
    cpcv: CpcvSettings
    pbo: PboSettings
    robustness: RobustnessSettings
    monte_carlo: MonteCarloSettings


def parse_advanced_config(
    raw: Mapping[str, Any], *, default_embargo: timedelta, root: Path = REPO_ROOT
) -> AdvancedSettings:
    """Convierte la sección ``advanced`` del YAML. Exige todas las claves y rechaza las desconocidas.

    ``default_embargo`` se usa si ``cpcv.embargo_days`` es null; ``registry_path`` relativo cuelga de ``root``.
    """
    adv = _mapping(raw, "advanced", "config de validación")
    _exact_keys(
        adv,
        {"registry_path", "deflate_all_strategies", "require", "cpcv", "pbo", "robustness", "monte_carlo"},
        "advanced",
    )
    require_raw = _mapping(adv, "require", "advanced")
    _exact_keys(require_raw, set(CHECK_NAMES), "advanced.require")
    require = {k: _bool(require_raw, k, "advanced.require") for k in CHECK_NAMES}

    c = _mapping(adv, "cpcv", "advanced")
    _exact_keys(c, {"n_groups", "k_test", "embargo_days", "min_positive_paths"}, "advanced.cpcv")
    n_groups, k_test = _int(c, "n_groups", "advanced.cpcv", 2), _int(c, "k_test", "advanced.cpcv", 1)
    if k_test >= n_groups:
        raise ValueError("advanced.cpcv: k_test debe ser menor que n_groups")
    embargo_raw = c["embargo_days"]
    embargo = default_embargo if embargo_raw is None else timedelta(days=_number(c, "embargo_days", "advanced.cpcv", 0))
    cpcv = CpcvSettings(n_groups, k_test, embargo, _fraction(c, "min_positive_paths", "advanced.cpcv"))

    p = _mapping(adv, "pbo", "advanced")
    _exact_keys(p, {"n_groups", "max_pbo"}, "advanced.pbo")
    pbo_groups = _int(p, "n_groups", "advanced.pbo", 2)
    if pbo_groups % 2:
        raise ValueError("advanced.pbo.n_groups debe ser par (se prueba con la mitad de los grupos)")
    pbo = PboSettings(pbo_groups, _fraction(p, "max_pbo", "advanced.pbo"))

    r = _mapping(adv, "robustness", "advanced")
    _exact_keys(r, {"steps", "n_joint", "max_change", "max_drop", "min_fraction_ok", "seed"}, "advanced.robustness")
    steps_raw = r["steps"]
    if not isinstance(steps_raw, list) or not steps_raw:
        raise ValueError("advanced.robustness.steps: lista de cambios relativos (p. ej. [-0.2, -0.1, 0.1, 0.2])")
    steps = tuple(_as_float(s, "advanced.robustness.steps") for s in steps_raw)
    if any(not -1 < s < 1 or s == 0 for s in steps):
        raise ValueError("advanced.robustness.steps: cada cambio en (−1, 1) y distinto de 0")
    max_change = _number(r, "max_change", "advanced.robustness", 0)
    if not 0 < max_change < 1:
        raise ValueError("advanced.robustness.max_change debe estar en (0, 1)")
    max_drop = _fraction(r, "max_drop", "advanced.robustness")
    min_ok = _fraction(r, "min_fraction_ok", "advanced.robustness")
    if max_drop >= 1 or min_ok <= 0:
        raise ValueError("advanced.robustness: max_drop < 1 y min_fraction_ok > 0")
    robustness = RobustnessSettings(
        steps,
        _int(r, "n_joint", "advanced.robustness", 0),
        max_change,
        max_drop,
        min_ok,
        _int(r, "seed", "advanced.robustness", 0),
    )

    m = _mapping(adv, "monte_carlo", "advanced")
    _exact_keys(m, {"n_sims", "seed", "method", "max_drawdown_p95"}, "advanced.monte_carlo")
    method_raw = m["method"]
    if method_raw not in {s.value for s in ShuffleMethod}:
        raise ValueError(f"advanced.monte_carlo.method: {sorted(s.value for s in ShuffleMethod)}")
    max_dd = _fraction(m, "max_drawdown_p95", "advanced.monte_carlo")
    if max_dd <= 0:
        raise ValueError("advanced.monte_carlo.max_drawdown_p95 debe ser > 0")
    monte_carlo = MonteCarloSettings(
        _int(m, "n_sims", "advanced.monte_carlo", 1),
        _int(m, "seed", "advanced.monte_carlo", 0),
        ShuffleMethod(method_raw),
        max_dd,
    )

    path_raw = adv["registry_path"]
    if not isinstance(path_raw, str) or not path_raw:
        raise ValueError("advanced.registry_path: ruta del registro de pruebas")
    path = Path(path_raw)
    return AdvancedSettings(
        registry_path=path if path.is_absolute() else root / path,
        deflate_all_strategies=_bool(adv, "deflate_all_strategies", "advanced"),
        require=require,
        cpcv=cpcv,
        pbo=pbo,
        robustness=robustness,
        monte_carlo=monte_carlo,
    )


def load_advanced_settings(
    *, default_embargo: timedelta | None = None, config_dir: Path = CONFIG_DIR
) -> AdvancedSettings:
    """Lee la sección ``advanced`` de ``config/validation.yaml`` (o del ejemplo). Sin ``default_embargo`` usa el
    de ``config/data``, igual que el walk-forward de C4."""
    if default_embargo is None:
        from data.config import load_data_config  # import tardío: solo hace falta si no se da el embargo

        default_embargo = load_data_config().split.embargo
    return parse_advanced_config(load_config("validation", config_dir), default_embargo=default_embargo)


# --------------------------------------------------------------------------------------------------- checks


def cpcv_check(result: CpcvResult | None, settings: CpcvSettings, *, required: bool = True) -> ValidationCheck:
    """Fracción de caminos CPCV con Sharpe > 0 frente al mínimo."""
    threshold = settings.min_positive_paths
    if result is None:
        return _missing("cpcv_paths", "CPCV", threshold, required)
    value = result.fraction_positive
    return ValidationCheck(
        "cpcv_paths",
        value >= threshold,
        value,
        threshold,
        f"CPCV: {value:.0%} de {result.n_paths} caminos con Sharpe > 0 (mínimo {threshold:.0%}; "
        f"N={result.n_groups}, k={result.k_test})",
    )


def pbo_check(result: PboResult | None, settings: PboSettings, *, required: bool = True) -> ValidationCheck:
    """Probabilidad de sobreajuste frente al máximo."""
    threshold = settings.max_pbo
    if result is None:
        return _missing("pbo", "Probabilidad de sobreajuste (PBO)", threshold, required)
    return ValidationCheck(
        "pbo",
        result.pbo <= threshold,
        result.pbo,
        threshold,
        f"Probabilidad de sobreajuste: {result.pbo:.0%} entre {result.n_trials} pruebas en {result.n_splits} "
        f"particiones (máximo {threshold:.0%})",
    )


def plateau_check(
    result: PlateauResult | None, settings: RobustnessSettings, *, required: bool = True
) -> ValidationCheck:
    """Meseta de parámetros. Suspende si ``result`` se calculó con umbrales más laxos que los de la config."""
    threshold = settings.min_fraction_ok
    if result is None:
        return _missing("robustness_plateau", "Robustez de parámetros (±20 %)", threshold, required)
    lax = not (result.max_drop <= settings.max_drop and result.min_fraction_ok >= settings.min_fraction_ok)
    detail = f"Robustez de parámetros: {result.reason}"
    if lax:
        detail += " (calculada con umbrales más laxos que la config: usa plateau_with_settings)"
    return ValidationCheck("robustness_plateau", result.passed and not lax, result.fraction_ok, threshold, detail)


def mc_drawdown_check(
    result: DrawdownMonteCarloResult | None, settings: MonteCarloSettings, *, required: bool = True
) -> ValidationCheck:
    """Drawdown del percentil 95 al remezclar operaciones frente al máximo."""
    threshold = settings.max_drawdown_p95
    if result is None:
        return _missing("mc_drawdown", "Monte Carlo de drawdowns (sin operaciones cerradas)", threshold, required)
    return ValidationCheck(
        "mc_drawdown",
        result.p95 <= threshold,
        result.p95,
        threshold,
        f"Monte Carlo de drawdowns ({result.n_sims} órdenes de {result.n_trades} operaciones): p95 {result.p95:.1%}"
        f" (real {result.original_max_drawdown:.1%}, máximo {threshold:.0%})",
    )


def equity_return_spans(curve: EquityCurve) -> list[Span]:
    """Intervalo de cada retorno de la curva: ``(t_{i−1}, t_i)``. Sirve como ``spans`` de CPCV/PBO para retornos."""
    return [(a[0], b[0]) for a, b in zip(curve[:-1], curve[1:], strict=True)]


# ------------------------------------------------------------------------------------- ejecutar con la config


def run_cpcv_with_settings(
    n_obs: int,
    evaluate: Callable[[CpcvSplit], Sequence[float]],
    settings: CpcvSettings,
    *,
    spans: Sequence[Span],
    periods_per_year: float = 1.0,
) -> CpcvResult:
    """``run_cpcv`` con N, k y embargo de la config. Los ``spans`` son obligatorios: sin ellos no hay purga."""
    return run_cpcv(
        n_obs,
        settings.n_groups,
        settings.k_test,
        evaluate,
        spans=spans,
        embargo=settings.embargo,
        periods_per_year=periods_per_year,
    )


def pbo_from_registry(
    registry: TrialRegistry,
    strategy_id: str,
    settings: PboSettings,
    *,
    spans: Sequence[Span] | None = None,
    embargo: timedelta = timedelta(0),
) -> PboResult:
    """PBO entre TODAS las variantes únicas de ``strategy_id`` del registro (deben haber guardado sus retornos)."""
    _, matrix = registry.returns_matrix(strategy_id)
    return probability_of_backtest_overfitting(matrix, settings.n_groups, spans=spans, embargo=embargo)


def plateau_with_settings(
    base_params: Mapping[str, float],
    evaluate: Callable[[Mapping[str, float]], float],
    settings: RobustnessSettings,
    *,
    vary: Collection[str] | None = None,
    integer_params: Collection[str] = (),
    absolute_values: Mapping[str, Sequence[float]] | None = None,
    mirror_grids: Sequence[MirrorGrid] = (),
    exclude: Collection[str] = (),
    count_trades: Callable[[Mapping[str, float]], int] | None = None,
) -> PlateauResult:
    """``parameter_plateau`` con pasos, umbrales y semilla de la config (más la rejilla extra del bloque C7)."""
    return parameter_plateau(
        base_params,
        evaluate,
        vary=vary,
        integer_params=integer_params,
        steps=settings.steps,
        n_joint=settings.n_joint,
        max_change=settings.max_change,
        max_drop=settings.max_drop,
        min_fraction_ok=settings.min_fraction_ok,
        seed=settings.seed,
        absolute_values=absolute_values,
        mirror_grids=mirror_grids,
        exclude=exclude,
        count_trades=count_trades,
    )


# --------------------------------------------------------------------------------------------------- informe


def build_advanced_report(
    walk_forward: WalkForwardResult,
    *,
    strategy_id: str,
    registry: TrialRegistry,
    periods_per_year: float,
    thresholds: ValidationThresholds,
    settings: AdvancedSettings,
    cpcv: CpcvResult | None = None,
    pbo: PboResult | None = None,
    plateau: PlateauResult | None = None,
    initial_equity: float | None = None,
) -> ValidationReport:
    """``ValidationReport`` del walk-forward con todos los filtros de C6.

    - Nº de pruebas y varianza de Sharpes: del registro (``strategy_id`` o todas si ``deflate_all_strategies``).
      Tiene que haber al menos una prueba registrada en ese ámbito con la misma frecuencia.
    - Monte Carlo de drawdowns: se calcula aquí con las operaciones cerradas del walk-forward (netas de costes)
      sobre ``initial_equity`` (por defecto, la equity inicial de la primera ventana de prueba).
    """
    scope = None if settings.deflate_all_strategies else strategy_id
    if registry.n_trials(scope) == 0:
        raise ValueError(f"no hay pruebas de {strategy_id} en el registro: registra cada backtest antes de validar")
    if not any(t.periods_per_year == float(periods_per_year) for t in registry.unique_trials(scope)):
        raise ValueError(
            f"ninguna prueba de {strategy_id} en el registro usa {periods_per_year:g} periodos/año como el informe"
        )
    stats = registry.stats(scope, periods_per_year=periods_per_year)
    if stats.periods_per_year != periods_per_year:
        raise ValueError(
            f"las pruebas del registro usan {stats.periods_per_year:g} periodos/año y el informe {periods_per_year:g}"
        )

    mc: DrawdownMonteCarloResult | None = None
    pnls = [t.net_pnl for t in walk_forward.trades]
    if pnls:
        if initial_equity is None:
            if not walk_forward.folds or not walk_forward.folds[0].equity_curve:
                raise ValueError("sin ventanas no hay equity inicial: pasa initial_equity")
            initial_equity = walk_forward.folds[0].equity_curve[0][1]
        mc = drawdown_monte_carlo(
            pnls,
            initial_equity,
            n_sims=settings.monte_carlo.n_sims,
            seed=settings.monte_carlo.seed,
            method=settings.monte_carlo.method,
            limit=settings.monte_carlo.max_drawdown_p95,
        )

    req = settings.require
    checks = [
        cpcv_check(cpcv, settings.cpcv, required=req["cpcv_paths"]),
        pbo_check(pbo, settings.pbo, required=req["pbo"]),
        plateau_check(plateau, settings.robustness, required=req["robustness_plateau"]),
        mc_drawdown_check(mc, settings.monte_carlo, required=req["mc_drawdown"]),
    ]
    return build_walk_forward_report(
        walk_forward,
        periods_per_year=periods_per_year,
        thresholds=thresholds,
        n_trials=stats.n_trials,
        trials_sharpe_variance=stats.sharpe_variance,
        pbo=None if pbo is None else pbo.pbo,
        extra_checks=checks,
    )


# --------------------------------------------------------------------------------------------------- ayudas


def _missing(name: str, label: str, threshold: float, required: bool) -> ValidationCheck:
    detail = f"{label}: no se ha hecho" + (" (obligatorio)" if required else " (opcional en la config)")
    return ValidationCheck(name, not required, math.nan, threshold, detail)


def _mapping(raw: Mapping[str, Any], key: str, where: str) -> Mapping[str, Any]:
    value = raw.get(key)
    if not isinstance(value, Mapping):
        raise ValueError(f"{where}: falta la sección '{key}'")
    return value


def _exact_keys(raw: Mapping[str, Any], expected: set[str], where: str) -> None:
    missing, unknown = expected - raw.keys(), raw.keys() - expected
    if missing or unknown:
        raise ValueError(f"{where}: faltan {sorted(missing)} / sobran {sorted(map(str, unknown))}")


def _as_float(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{where}: debe ser un número finito")
    return float(value)


def _number(raw: Mapping[str, Any], key: str, where: str, minimum: float) -> float:
    value = _as_float(raw[key], f"{where}.{key}")
    if value < minimum:
        raise ValueError(f"{where}.{key}: debe ser >= {minimum:g}")
    return value


def _int(raw: Mapping[str, Any], key: str, where: str, minimum: int) -> int:
    value = _number(raw, key, where, minimum)
    if value != int(value):
        raise ValueError(f"{where}.{key}: debe ser un entero")
    return int(value)


def _fraction(raw: Mapping[str, Any], key: str, where: str) -> float:
    value = _number(raw, key, where, 0)
    if value > 1:
        raise ValueError(f"{where}.{key}: debe estar entre 0 y 1")
    return value


def _bool(raw: Mapping[str, Any], key: str, where: str) -> bool:
    value = raw.get(key)
    if not isinstance(value, bool):
        raise ValueError(f"{where}.{key}: debe ser true o false")
    return value
