"""Tests de robustez: meseta de parámetros (±20 %) y Monte Carlo de drawdowns remezclando operaciones."""

from __future__ import annotations

import math
import random
from collections.abc import Mapping
from statistics import quantiles

import pytest

from validation.robustness import (
    MirrorGrid,
    ShuffleMethod,
    drawdown_monte_carlo,
    format_plateau_report,
    max_drawdown_from_pnls,
    parameter_plateau,
    quantile,
)

BASE = {"fast_ma": 20.0, "slow_ma": 50.0, "min_gap": 0.002}


def smooth(params: Mapping[str, float]) -> float:
    """Meseta: la puntuación cambia poco cerca de la base."""
    return 1.0 - 0.1 * abs(params["fast_ma"] / 20 - 1) - 0.1 * abs(params["slow_ma"] / 50 - 1)


def spiky(params: Mapping[str, float]) -> float:
    """Pico: solo funciona con los valores exactos."""
    return 1.0 if params["fast_ma"] == 20 and params["slow_ma"] == 50 else -0.2


# --- meseta ---


def test_plateau_passes_on_smooth_surface() -> None:
    result = parameter_plateau(BASE, smooth, integer_params=("fast_ma", "slow_ma"))
    assert result.passed, result.reason
    assert result.base_score == 1.0
    assert result.fraction_ok == 1.0
    assert result.n_invalid == 0
    one = [v for v in result.variants if v.kind == "one_at_a_time"]
    assert len(one) == 12  # 3 parámetros × 4 pasos, ninguno repetido
    assert {v.params["fast_ma"] for v in one if v.changed == ("fast_ma",)} == {16.0, 18.0, 22.0, 24.0}
    assert any(len(v.changed) > 1 for v in result.variants if v.kind == "joint")


def test_plateau_fails_on_spike() -> None:
    result = parameter_plateau(BASE, spiky, integer_params=("fast_ma", "slow_ma"))
    assert not result.passed
    assert "pico" in result.reason
    assert result.worst_score == -0.2


def test_integer_params_are_rounded_half_up_and_never_below_one() -> None:
    seen: list[Mapping[str, float]] = []

    def record(params: Mapping[str, float]) -> float:
        seen.append(dict(params))
        return 1.0

    parameter_plateau({"w": 2.0, "x": 1.0}, record, integer_params=("w", "x"), n_joint=0)
    # w=2: ×0,8=1,6→2 (= base, se salta), ×0,9=1,8→2, ×1,1=2,2→2, ×1,2=2,4→2 → nada nuevo para w
    # x=1: ×0,8=0,8→1 (mínimo 1), … → nada nuevo
    assert seen == [{"w": 2.0, "x": 1.0}]
    result = parameter_plateau({"w": 5.0}, lambda p: 1.0, integer_params=("w",), n_joint=0)
    # 5 × 0,9 = 4,5 → 5 (mitad hacia arriba: igual a la base); 5 × 1,1 = 5,5 → 6
    assert sorted(v.params["w"] for v in result.variants) == [4.0, 6.0]


def test_no_new_variants_fails() -> None:
    result = parameter_plateau({"w": 1.0}, lambda p: 1.0, integer_params=("w",), n_joint=5)
    assert not result.passed and "ninguna variante" in result.reason


def test_vary_subset_keeps_others_fixed() -> None:
    result = parameter_plateau(BASE, smooth, vary=("fast_ma",), integer_params=("fast_ma", "slow_ma"))
    for v in result.variants:
        assert v.params["slow_ma"] == 50.0 and v.params["min_gap"] == 0.002
        assert v.changed == ("fast_ma",)


def test_invalid_variants_are_reported_not_scored() -> None:
    def evaluate(params: Mapping[str, float]) -> float:
        if params["fast_ma"] >= params["slow_ma"]:
            raise ValueError("media rápida >= lenta")
        return 1.0

    result = parameter_plateau({"fast_ma": 45.0, "slow_ma": 50.0}, evaluate, integer_params=("fast_ma", "slow_ma"))
    invalid = [v for v in result.variants if v.score is None]
    assert invalid and all("rápida" in v.error for v in invalid)
    assert result.n_invalid == len(invalid)
    assert result.n_valid == len(result.variants) - len(invalid)


def test_too_many_invalid_variants_fail() -> None:
    def evaluate(params: Mapping[str, float]) -> float:
        if params != {"a": 1.0}:
            raise ValueError("no")
        return 1.0

    result = parameter_plateau({"a": 1.0}, evaluate)
    assert not result.passed and "inválidas" in result.reason


def test_base_without_edge_fails_even_if_flat() -> None:
    result = parameter_plateau(BASE, lambda p: -0.1)
    assert not result.passed and "no tiene ventaja" in result.reason
    result = parameter_plateau(BASE, lambda p: math.nan)
    assert not result.passed


def test_non_finite_variant_score_is_not_ok() -> None:
    def evaluate(params: Mapping[str, float]) -> float:
        return math.nan if params["fast_ma"] > 22 else 1.0

    result = parameter_plateau(BASE, evaluate, integer_params=("fast_ma", "slow_ma"), min_fraction_ok=1.0)
    assert not result.passed
    assert result.worst_score == -math.inf


def test_threshold_is_relative_to_base() -> None:
    # Variantes al 75 % de la base: pasan con max_drop 0,3 y fallan con 0,2.
    def evaluate(params: Mapping[str, float]) -> float:
        return 2.0 if params == BASE else 1.5

    assert parameter_plateau(BASE, evaluate, max_drop=0.3).passed
    assert not parameter_plateau(BASE, evaluate, max_drop=0.2).passed


def test_plateau_is_deterministic_with_seed() -> None:
    a = parameter_plateau(BASE, smooth, seed=1)
    b = parameter_plateau(BASE, smooth, seed=1)
    c = parameter_plateau(BASE, smooth, seed=2)
    assert a == b
    assert a.variants != c.variants


def test_joint_variants_stay_within_max_change() -> None:
    result = parameter_plateau(BASE, smooth, n_joint=200, max_change=0.2)
    for v in result.variants:
        for key, value in v.params.items():
            assert 0.8 * BASE[key] - 1e-12 <= value <= 1.2 * BASE[key] + 1e-12


@pytest.mark.parametrize(
    "kwargs",
    [
        {"vary": ("nope",)},
        {"integer_params": ("nope",)},
        {"vary": ()},
        {"steps": (0.0,)},
        {"steps": (1.5,)},
        {"max_change": 0.0},
        {"max_drop": 1.0},
        {"min_fraction_ok": 0.0},
        {"n_joint": -1},
        {"integer_params": ("min_gap",)},  # 0,002 no es entero
    ],
)
def test_plateau_invalid_arguments(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        parameter_plateau(BASE, smooth, **kwargs)  # type: ignore[arg-type]


# --- rejilla ampliada (C7) ---

RSI = {"rsi_oversold": 30.0, "rsi_overbought": 70.0, "min_gap": 0.002, "min_universe": 3.0}


def test_absolute_values_are_tested_alone_including_zero() -> None:
    result = parameter_plateau(
        RSI, lambda p: 1.0, vary=("rsi_oversold",), steps=(), n_joint=0, absolute_values={"min_gap": [0.0, 0.005, 0.01]}
    )
    absolute = [v for v in result.variants if v.kind == "absolute"]
    assert [v.params["min_gap"] for v in absolute] == [0.0, 0.005, 0.01]
    assert all(v.changed == ("min_gap",) for v in absolute)


def test_mirror_grid_moves_pair_together() -> None:
    grid = MirrorGrid("rsi_oversold", "rsi_overbought", ((25, 75), (35, 65), (30, 70)))
    result = parameter_plateau(RSI, lambda p: 1.0, steps=(), n_joint=0, mirror_grids=[grid])
    mirror = [v for v in result.variants if v.kind == "mirror"]
    assert [(v.params["rsi_oversold"], v.params["rsi_overbought"]) for v in mirror] == [
        (25, 75),
        (35, 65),
    ]  # 30/70 = base
    assert all(v.changed == ("rsi_oversold", "rsi_overbought") for v in mirror)


def test_excluded_params_never_move() -> None:
    seen: list[Mapping[str, float]] = []

    def record(params: Mapping[str, float]) -> float:
        seen.append(dict(params))
        return 1.0

    parameter_plateau(RSI, record, exclude=("min_universe",), integer_params=("min_universe",), n_joint=10)
    assert len(seen) > 10 and {p["min_universe"] for p in seen} == {3.0}
    with pytest.raises(ValueError):
        parameter_plateau(RSI, record, exclude=("nope",))
    with pytest.raises(ValueError):
        parameter_plateau(RSI, record, exclude=("min_gap",), absolute_values={"min_gap": [0.0]})


def test_trade_counts_reported_per_variant() -> None:
    def trades(params: Mapping[str, float]) -> int:
        return int(100 / params["rsi_oversold"] * 10)

    result = parameter_plateau(
        RSI,
        lambda p: 1.0,
        vary=("rsi_oversold",),
        n_joint=0,
        count_trades=trades,
        absolute_values={"rsi_oversold": [25]},
    )
    assert result.base_n_trades == 33
    assert all(v.n_trades == int(1000 / v.params["rsi_oversold"]) for v in result.variants)
    text = format_plateau_report(result)
    assert "operaciones 33" in text and "[absolute] rsi_oversold=25" in text


def test_trade_counts_none_by_default_and_invalid_variants_have_none() -> None:
    def evaluate(params: Mapping[str, float]) -> float:
        if params["rsi_oversold"] > 33:
            raise ValueError("incoherente")
        return 1.0

    result = parameter_plateau(RSI, evaluate, vary=("rsi_oversold",), n_joint=0, count_trades=lambda p: 7)
    assert result.base_n_trades == 7
    assert any(v.score is None and v.n_trades is None for v in result.variants)
    assert parameter_plateau(RSI, lambda p: 1.0, n_joint=0).base_n_trades is None
    assert "INVÁLIDA" in format_plateau_report(result)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"absolute_values": {"nope": [1.0]}},
        {"absolute_values": {"min_gap": []}},
        {"absolute_values": {"min_gap": [math.nan]}},
        {"integer_params": ("min_universe",), "absolute_values": {"min_universe": [2.5]}},
        {"mirror_grids": [MirrorGrid("rsi_oversold", "rsi_oversold", ((1, 2),))]},
        {"mirror_grids": [MirrorGrid("rsi_oversold", "nope", ((1, 2),))]},
        {"mirror_grids": [MirrorGrid("rsi_oversold", "rsi_overbought", ())]},
    ],
)
def test_extended_grid_invalid_arguments(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        parameter_plateau(RSI, lambda p: 1.0, **kwargs)  # type: ignore[arg-type]


# --- Monte Carlo de drawdowns ---


def test_max_drawdown_known_series() -> None:
    assert max_drawdown_from_pnls([10, -20, 5], 100) == pytest.approx(20 / 110)
    assert max_drawdown_from_pnls([5, 5, 5], 100) == 0.0
    assert max_drawdown_from_pnls([-10], 100) == pytest.approx(0.1)  # el pico incluye el capital inicial
    assert max_drawdown_from_pnls([-50, 40, -100], 100) == 1.0  # ruina
    assert max_drawdown_from_pnls([], 100) == 0.0
    with pytest.raises(ValueError):
        max_drawdown_from_pnls([1.0], 0)


def test_permutation_bounds_and_worst_order() -> None:
    pnls = [30.0, -10.0, 25.0, -15.0, -5.0, 40.0, -20.0, 10.0]
    result = drawdown_monte_carlo(pnls, 1000.0, n_sims=3000, seed=1)
    worst_possible = max_drawdown_from_pnls(sorted(pnls), 1000.0)  # todas las pérdidas primero
    assert result.n_trades == 8 and result.n_sims == 3000
    assert result.original_max_drawdown == pytest.approx(max_drawdown_from_pnls(pnls, 1000.0))
    assert 0 <= result.p50 <= result.p90 <= result.p95 <= result.p99 <= worst_possible + 1e-12
    assert result.p99 > result.original_max_drawdown  # el orden real no era el peor
    assert result.ruin_probability == 0.0
    assert result.limit is None and result.prob_exceeds_limit is None


def test_monte_carlo_is_reproducible() -> None:
    rng = random.Random(4)
    pnls = [rng.gauss(5, 50) for _ in range(100)]
    a = drawdown_monte_carlo(pnls, 10_000.0, n_sims=500, seed=9)
    b = drawdown_monte_carlo(pnls, 10_000.0, n_sims=500, seed=9)
    c = drawdown_monte_carlo(pnls, 10_000.0, n_sims=500, seed=10)
    assert a == b and a != c


def test_limit_probability_and_ruin() -> None:
    pnls = [-400.0, -400.0, 300.0, 300.0, 300.0]
    result = drawdown_monte_carlo(pnls, 1000.0, n_sims=2000, seed=0, limit=0.5)
    assert result.prob_exceeds_limit is not None and 0 < result.prob_exceeds_limit <= 1
    assert result.ruin_probability == 0.0  # -800 de 1000 nunca llega a 0
    ruin = drawdown_monte_carlo([-600.0, -600.0, 2000.0], 1000.0, n_sims=500, seed=0, method=ShuffleMethod.PERMUTATION)
    # La ruina llega si las dos pérdidas van antes de la ganancia: 1 de 3 órdenes.
    assert ruin.ruin_probability == pytest.approx(1 / 3, abs=0.06)


def test_bootstrap_changes_final_result_permutation_does_not() -> None:
    pnls = [100.0, -50.0, 20.0, -10.0]
    perm = drawdown_monte_carlo(pnls, 1000.0, n_sims=200, seed=3)
    boot = drawdown_monte_carlo(pnls, 1000.0, n_sims=200, seed=3, method=ShuffleMethod.BOOTSTRAP)
    assert perm.method is ShuffleMethod.PERMUTATION and boot.method is ShuffleMethod.BOOTSTRAP
    assert boot.p99 >= perm.p99  # con reemplazo puede repetir la pérdida grande


def test_single_trade() -> None:
    result = drawdown_monte_carlo([-100.0], 1000.0, n_sims=10)
    assert result.p50 == result.p99 == result.original_max_drawdown == pytest.approx(0.1)


@pytest.mark.parametrize(
    ("pnls", "kwargs"),
    [
        ([], {}),
        ([1.0, math.nan], {}),
        ([1.0], {"n_sims": 0}),
        ([1.0], {"limit": 0.0}),
        ([1.0], {"limit": 1.5}),
    ],
)
def test_monte_carlo_invalid_inputs(pnls: list[float], kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        drawdown_monte_carlo(pnls, 1000.0, **kwargs)  # type: ignore[arg-type]


def test_quantile_matches_numpy_default() -> None:
    values = sorted([3.0, 1.0, 4.0, 1.5, 9.0, 2.6, 5.0])
    expected = quantiles(values, n=100, method="inclusive")  # mismo método (tipo 7)
    for q in (1, 25, 50, 90, 99):
        assert quantile(values, q / 100) == pytest.approx(expected[q - 1])
    assert quantile(values, 0.0) == 1.0 and quantile(values, 1.0) == 9.0
    with pytest.raises(ValueError):
        quantile([], 0.5)
