"""Robustez: meseta de parámetros (±20 %) y Monte Carlo de drawdowns remezclando operaciones.

**Meseta de parámetros.** Una estrategia buena no depende de un valor exacto: si al mover sus parámetros un 10–20 %
el resultado se hunde, lo que se encontró es un pico (ruido), no una ventaja. Se evalúa:
- *uno a uno*: cada parámetro por separado a ``base × (1 + paso)`` para cada paso (por defecto −20, −10, +10, +20 %);
- *conjunto*: ``n_joint`` combinaciones donde **todos** los parámetros se mueven a la vez al azar dentro de ±20 %
  (semilla fija, reproducible), porque dos cambios pequeños juntos pueden romper lo que uno solo no rompe.
Una variante está "bien" si su puntuación ``>= (1 − max_drop) × base``. Aprueba si la base tiene ventaja
(puntuación > 0), las variantes bien son al menos ``min_fraction_ok`` de las válidas y no más de la mitad son
inválidas. Una puntuación no finita (p. ej. Sharpe indefinido porque no opera) cuenta como mal. Una variante es
inválida si ``evaluate`` lanza ``ValueError`` (parámetros incoherentes, p. ej. media rápida >= lenta): se informa y no
cuenta. Los parámetros enteros (ventanas en velas) se redondean (mitad hacia arriba) y nunca bajan de 1.

**Monte Carlo de drawdowns.** El drawdown máximo de un backtest depende del orden en que llegaron las operaciones.
Remezclando el orden (permutación: mismo resultado final, otro camino) o remuestreando con reemplazo (bootstrap) se
obtiene el rango de drawdowns posibles con las mismas operaciones. Los resultados de las operaciones se suman al
capital inicial (los tamaños se calculan sobre el capital asignado, no se reinvierten). Si el capital llega a 0 o
menos, el drawdown es 1 (ruina).
"""

from __future__ import annotations

import math
import random
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from statistics import fmean, median


@dataclass(frozen=True, slots=True)
class Variant:
    """Una variante de parámetros evaluada."""

    kind: str  # "one_at_a_time" o "joint"
    params: Mapping[str, float]
    changed: tuple[str, ...]  # parámetros distintos de la base
    score: float | None  # None si es inválida
    error: str = ""  # motivo si es inválida
    ok: bool = False


@dataclass(frozen=True, slots=True)
class PlateauResult:
    """Resultado de la prueba de meseta."""

    base_params: Mapping[str, float]
    base_score: float
    variants: tuple[Variant, ...]
    n_valid: int
    n_invalid: int
    fraction_ok: float  # variantes bien / variantes válidas (0 si no hay válidas)
    worst_score: float  # peor puntuación entre las válidas (−inf si alguna no es finita; nan si no hay válidas)
    median_score: float
    passed: bool
    reason: str
    max_drop: float = math.nan  # umbrales con los que se calculó (para comprobarlos contra la config)
    min_fraction_ok: float = math.nan


def parameter_plateau(
    base_params: Mapping[str, float],
    evaluate: Callable[[Mapping[str, float]], float],
    *,
    vary: Collection[str] | None = None,
    integer_params: Collection[str] = (),
    steps: Sequence[float] = (-0.2, -0.1, 0.1, 0.2),
    n_joint: int = 20,
    max_change: float = 0.2,
    max_drop: float = 0.3,
    min_fraction_ok: float = 0.9,
    seed: int = 42,
) -> PlateauResult:
    """Mueve los parámetros alrededor de ``base_params`` y comprueba que la puntuación no se hunda.

    ``evaluate(params)`` devuelve una puntuación donde más es mejor (p. ej. Sharpe fuera de muestra neto de
    costes); debe ser determinista. ``vary`` = parámetros a mover (por defecto todos); los demás quedan fijos.
    """
    names = list(base_params) if vary is None else list(vary)
    unknown = set(names) - set(base_params)
    if unknown:
        raise ValueError(f"parámetros a variar que no existen: {sorted(unknown)}")
    if not set(integer_params) <= set(base_params):
        raise ValueError(f"integer_params desconocidos: {sorted(set(integer_params) - set(base_params))}")
    if not names:
        raise ValueError("no hay parámetros que variar")
    if not 0 < max_change < 1 or any(not -1 < s < 1 or s == 0 for s in steps):
        raise ValueError("los cambios relativos deben estar en (−1, 1) y no ser 0")
    if not 0 <= max_drop < 1 or not 0 < min_fraction_ok <= 1 or n_joint < 0:
        raise ValueError("max_drop en [0, 1), min_fraction_ok en (0, 1] y n_joint >= 0")
    base = {k: float(v) for k, v in base_params.items()}
    for key, value in base.items():
        if not math.isfinite(value):
            raise ValueError(f"el parámetro {key} no es finito")
        if key in integer_params and (value != int(value) or value < 1):
            raise ValueError(f"el parámetro entero {key} debe ser >= 1 y entero, es {value}")
    integers = set(integer_params)

    def perturb(key: str, factor: float) -> float:
        value = base[key] * factor
        return float(max(1, math.floor(value + 0.5))) if key in integers else value

    candidates: list[tuple[str, dict[str, float]]] = []
    for key in names:
        for step in steps:
            params = dict(base)
            params[key] = perturb(key, 1.0 + step)
            candidates.append(("one_at_a_time", params))
    rng = random.Random(seed)
    for _ in range(n_joint):
        params = dict(base)
        for key in names:
            params[key] = perturb(key, 1.0 + rng.uniform(-max_change, max_change))
        candidates.append(("joint", params))

    base_score = float(evaluate(dict(base)))
    threshold = (1.0 - max_drop) * base_score
    seen: set[tuple[tuple[str, float], ...]] = {tuple(sorted(base.items()))}
    variants: list[Variant] = []
    for kind, params in candidates:
        key_tuple = tuple(sorted(params.items()))
        if key_tuple in seen:  # redondeo de enteros o parámetro 0: no es una variante nueva
            continue
        seen.add(key_tuple)
        changed = tuple(k for k in names if params[k] != base[k])
        try:
            score = float(evaluate(dict(params)))
        except ValueError as exc:
            variants.append(Variant(kind, params, changed, None, str(exc)))
            continue
        ok = math.isfinite(score) and math.isfinite(base_score) and score >= threshold
        variants.append(Variant(kind, params, changed, score, ok=ok))

    valid = [v for v in variants if v.score is not None]
    scores = [v.score if v.score is not None and math.isfinite(v.score) else -math.inf for v in valid]
    n_ok = sum(1 for v in valid if v.ok)
    fraction_ok = n_ok / len(valid) if valid else 0.0
    n_invalid = len(variants) - len(valid)
    if not math.isfinite(base_score) or base_score <= 0:
        passed, reason = False, f"la configuración base no tiene ventaja (puntuación {base_score:.4g})"
    elif not variants:
        passed, reason = False, "ninguna variante distinta de la base (¿parámetros a 0 o enteros muy pequeños?)"
    elif n_invalid * 2 > len(variants):
        passed, reason = False, f"{n_invalid} de {len(variants)} variantes son inválidas"
    elif fraction_ok < min_fraction_ok:
        passed = False
        reason = (
            f"pico, no meseta: solo {n_ok} de {len(valid)} variantes conservan >= {1 - max_drop:.0%} de la "
            f"puntuación base ({base_score:.4g})"
        )
    else:
        passed = True
        reason = f"meseta: {n_ok} de {len(valid)} variantes conservan >= {1 - max_drop:.0%} de la puntuación base"
    return PlateauResult(
        base_params=base,
        base_score=base_score,
        variants=tuple(variants),
        n_valid=len(valid),
        n_invalid=n_invalid,
        fraction_ok=fraction_ok,
        worst_score=min(scores) if scores else math.nan,
        median_score=median(scores) if scores else math.nan,
        passed=passed,
        reason=reason,
        max_drop=max_drop,
        min_fraction_ok=min_fraction_ok,
    )


class ShuffleMethod(StrEnum):
    PERMUTATION = "permutation"  # mismo conjunto de operaciones en otro orden
    BOOTSTRAP = "bootstrap"  # operaciones sacadas con reemplazo


@dataclass(frozen=True, slots=True)
class DrawdownMonteCarloResult:
    """Distribución del drawdown máximo (fracción del pico, 0..1) al remezclar las operaciones."""

    method: ShuffleMethod
    n_sims: int
    n_trades: int
    original_max_drawdown: float  # con el orden real
    mean_max_drawdown: float
    p50: float
    p90: float
    p95: float
    p99: float
    limit: float | None
    prob_exceeds_limit: float | None  # fracción de simulaciones con drawdown > limit
    ruin_probability: float  # fracción de simulaciones donde el capital llega a 0 o menos


def max_drawdown_from_pnls(trade_pnls: Sequence[float], initial_equity: float) -> float:
    """Drawdown máximo (fracción del pico) del capital ``initial_equity + Σ pnl`` operación a operación.

    El pico incluye el capital inicial. Si el capital llega a 0 o menos devuelve 1 (ruina).
    """
    if not initial_equity > 0 or not math.isfinite(initial_equity):
        raise ValueError("el capital inicial debe ser positivo")
    equity = peak = initial_equity
    worst = 0.0
    for pnl in trade_pnls:
        equity += pnl
        if equity <= 0:
            return 1.0
        if equity > peak:
            peak = equity
        else:
            worst = max(worst, (peak - equity) / peak)
    return worst


def drawdown_monte_carlo(
    trade_pnls: Sequence[float],
    initial_equity: float,
    *,
    n_sims: int = 2000,
    seed: int = 42,
    method: ShuffleMethod = ShuffleMethod.PERMUTATION,
    limit: float | None = None,
) -> DrawdownMonteCarloResult:
    """Simula ``n_sims`` órdenes de las operaciones (resultado neto de costes en moneda) y resume los drawdowns."""
    pnls = [float(p) for p in trade_pnls]
    if not pnls:
        raise ValueError("no hay operaciones que remezclar")
    if not all(math.isfinite(p) for p in pnls):
        raise ValueError("los resultados de las operaciones deben ser finitos")
    if n_sims < 1:
        raise ValueError("n_sims debe ser >= 1")
    if limit is not None and not 0 < limit <= 1:
        raise ValueError("el límite de drawdown debe estar en (0, 1]")
    original = max_drawdown_from_pnls(pnls, initial_equity)
    rng = random.Random(seed)
    drawdowns: list[float] = []
    for _ in range(n_sims):
        if method is ShuffleMethod.PERMUTATION:
            sample = pnls[:]
            rng.shuffle(sample)
        else:
            sample = rng.choices(pnls, k=len(pnls))
        drawdowns.append(max_drawdown_from_pnls(sample, initial_equity))
    ordered = sorted(drawdowns)
    return DrawdownMonteCarloResult(
        method=method,
        n_sims=n_sims,
        n_trades=len(pnls),
        original_max_drawdown=original,
        mean_max_drawdown=fmean(drawdowns),
        p50=quantile(ordered, 0.50),
        p90=quantile(ordered, 0.90),
        p95=quantile(ordered, 0.95),
        p99=quantile(ordered, 0.99),
        limit=limit,
        prob_exceeds_limit=None if limit is None else sum(1 for d in drawdowns if d > limit) / n_sims,
        ruin_probability=sum(1 for d in drawdowns if d >= 1.0) / n_sims,
    )


def quantile(sorted_values: Sequence[float], q: float) -> float:
    """Cuantil con interpolación lineal entre puntos (el "tipo 7" de R y el de NumPy por defecto)."""
    if not sorted_values:
        raise ValueError("lista vacía")
    if not 0 <= q <= 1:
        raise ValueError("q debe estar en [0, 1]")
    pos = (len(sorted_values) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_values) - 1)
    return sorted_values[lo] + (sorted_values[hi] - sorted_values[lo]) * (pos - lo)
