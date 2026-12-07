"""Tests del Sharpe probabilístico y deflactado contra los valores publicados por Bailey y López de Prado."""

from __future__ import annotations

import math
import random
import statistics

import pytest

from tests.helpers_validation import gauss_returns
from validation.deflated_sharpe import (
    deflated_sharpe_from_returns,
    deflated_sharpe_ratio,
    expected_max_sharpe,
    probabilistic_sharpe_ratio,
    sample_skew_kurtosis,
)
from validation.metrics import sharpe_ratio

# Ejemplo numérico de Bailey y López de Prado (2014), "The Deflated Sharpe Ratio", sección 7:
# SR anualizado 2,5 con 5 años de datos diarios (T = 1250, 250 días/año), N = 100 pruebas, V[SR] anualizada 0,5,
# asimetría -3 y curtosis 10 → SR0 ≈ 0,1132 por periodo y DSR ≈ 0,9004.
PAPER_SR = 2.5 / math.sqrt(250)
PAPER_VAR = 0.5 / 250


def test_paper_expected_max_sharpe() -> None:
    assert expected_max_sharpe(100, PAPER_VAR) == pytest.approx(0.1132, abs=5e-5)


def test_paper_deflated_sharpe() -> None:
    assert deflated_sharpe_ratio(PAPER_SR, 100, PAPER_VAR, 1250, -3.0, 10.0) == pytest.approx(0.9004, abs=5e-4)


def test_psr_reference_values() -> None:
    assert probabilistic_sharpe_ratio(0.1, 0.1, 100, 0.0, 3.0) == pytest.approx(0.5)
    # Normal (γ3 = 0, γ4 = 3): z = SR·sqrt(T-1)/sqrt(1 + SR²/2)
    z = 0.1 * math.sqrt(251) / math.sqrt(1 + 0.1**2 / 2)
    assert probabilistic_sharpe_ratio(0.1, 0.0, 252, 0.0, 3.0) == pytest.approx(statistics.NormalDist().cdf(z))


def test_psr_grows_with_more_data_and_penalises_fat_left_tails() -> None:
    short = probabilistic_sharpe_ratio(0.05, 0.0, 100, 0.0, 3.0)
    long = probabilistic_sharpe_ratio(0.05, 0.0, 1000, 0.0, 3.0)
    assert 0.5 < short < long < 1
    fat_left = probabilistic_sharpe_ratio(0.05, 0.0, 1000, -2.0, 12.0)
    assert fat_left < long


@pytest.mark.parametrize(
    ("sr", "bench", "n", "skew", "kurt"),
    [(math.nan, 0.0, 100, 0.0, 3.0), (0.1, 0.0, 1, 0.0, 3.0), (0.1, 0.0, 100, math.nan, 3.0)],
)
def test_psr_undefined_is_nan(sr: float, bench: float, n: int, skew: float, kurt: float) -> None:
    assert math.isnan(probabilistic_sharpe_ratio(sr, bench, n, skew, kurt))


def test_psr_impossible_moments_is_nan() -> None:
    # γ4 < γ3² + 1 no existe en ninguna distribución: el denominador se haría negativo
    assert math.isnan(probabilistic_sharpe_ratio(2.0, 0.0, 100, 3.0, 1.0))


def test_one_trial_has_zero_benchmark_and_dsr_equals_psr() -> None:
    assert expected_max_sharpe(1, 0.5) == 0.0
    assert deflated_sharpe_ratio(0.08, 1, 0.0, 500, -0.5, 5.0) == pytest.approx(
        probabilistic_sharpe_ratio(0.08, 0.0, 500, -0.5, 5.0)
    )


def test_more_trials_deflate_more() -> None:
    values = [deflated_sharpe_ratio(0.1, n, 0.002, 1000, 0.0, 3.0) for n in (1, 2, 10, 100, 1000)]
    assert values == sorted(values, reverse=True)
    assert values[0] > 0.99 and values[-1] < values[0]


def test_expected_max_sharpe_matches_simulation() -> None:
    """La fórmula aproxima E[max] de N Sharpe sin ventaja ~ Normal(0, V). Se contrasta con Monte Carlo."""
    rng = random.Random(123)
    n_trials, std, reps = 50, 0.05, 4000
    simulated = statistics.fmean(max(rng.gauss(0.0, std) for _ in range(n_trials)) for _ in range(reps))
    assert expected_max_sharpe(n_trials, std**2) == pytest.approx(simulated, rel=0.03)


def test_expected_max_sharpe_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        expected_max_sharpe(0, 0.1)
    with pytest.raises(ValueError):
        expected_max_sharpe(10, -0.1)
    with pytest.raises(ValueError):
        expected_max_sharpe(10, math.inf)


def test_sample_moments_known_values() -> None:
    skew, kurt = sample_skew_kurtosis([-1.0, 1.0] * 50)  # dos puntos simétricos: γ3 = 0, γ4 = 1
    assert skew == pytest.approx(0.0, abs=1e-12)
    assert kurt == pytest.approx(1.0)
    skew, kurt = sample_skew_kurtosis([0.0, 0.0, 0.0, 4.0])
    # media 1; m2 = (1+1+1+9)/4 = 3; m3 = (-1-1-1+27)/4 = 6; m4 = (1+1+1+81)/4 = 21
    assert skew == pytest.approx(6 / 3**1.5)
    assert kurt == pytest.approx(21 / 9)


def test_sample_moments_of_normal_sample() -> None:
    skew, kurt = sample_skew_kurtosis(gauss_returns(20_000, 0.0, 1.0, seed=1))
    assert skew == pytest.approx(0.0, abs=0.05)
    assert kurt == pytest.approx(3.0, abs=0.1)


def test_sample_moments_undefined() -> None:
    assert all(math.isnan(v) for v in sample_skew_kurtosis([0.01] * 10))
    assert all(math.isnan(v) for v in sample_skew_kurtosis([0.01]))


def test_dsr_from_returns_uses_per_period_units() -> None:
    rets = gauss_returns(1000, 0.0008, 0.01, seed=3)
    skew, kurt = sample_skew_kurtosis(rets)
    expected = deflated_sharpe_ratio(sharpe_ratio(rets), 20, 0.001, len(rets), skew, kurt)
    assert deflated_sharpe_from_returns(rets, 20, 0.001) == pytest.approx(expected)
    # Con el Sharpe anualizado por error el resultado sería otro: protegemos las unidades.
    wrong = deflated_sharpe_ratio(sharpe_ratio(rets, 252), 20, 0.001, len(rets), skew, kurt)
    assert wrong != pytest.approx(expected)


def test_dsr_from_returns_needs_variance_with_several_trials() -> None:
    with pytest.raises(ValueError, match="trials_sharpe_variance"):
        deflated_sharpe_from_returns(gauss_returns(100, 0.0, 0.01), n_trials=5)


def test_dsr_of_noise_is_not_significant() -> None:
    rets = gauss_returns(750, 0.0, 0.01, seed=11)
    assert deflated_sharpe_from_returns(rets, 50, 0.004) < 0.5
    assert math.isnan(deflated_sharpe_from_returns([0.0] * 100))
