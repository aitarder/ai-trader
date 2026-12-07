"""Sharpe probabilístico (PSR) y Sharpe deflactado (DSR).

Referencias:
- Bailey y López de Prado (2012), "The Sharpe Ratio Efficient Frontier", Journal of Risk 15(2): PSR.
- Bailey y López de Prado (2014), "The Deflated Sharpe Ratio: Correcting for Selection Bias, Backtest
  Overfitting and Non-Normality", Journal of Portfolio Management 40(5): DSR.

Idea: si se prueban muchas variantes, la mejor tendrá un Sharpe alto por pura suerte. El DSR es la probabilidad
de que el Sharpe real sea mayor que el máximo que cabría esperar de ``n_trials`` pruebas SIN ventaja.

    PSR(SR*) = Φ( (SR − SR*) · sqrt(T − 1) / sqrt(1 − γ3·SR + (γ4 − 1)/4 · SR²) )
    SR0      = sqrt(V) · ((1 − γ) · Φ⁻¹(1 − 1/N) + γ · Φ⁻¹(1 − 1/(N·e)))      γ = 0,5772… (Euler-Mascheroni)
    DSR      = PSR(SR0)

Unidades (importante): TODO va POR PERIODO, sin anualizar. ``sharpe`` es el Sharpe de los retornos tal cual
(``metrics.sharpe_ratio(returns)``), ``trials_sharpe_variance`` es la varianza de los Sharpe POR PERIODO de todas
las pruebas (la da el registro de pruebas de C6), ``n_obs`` = T = nº de retornos, ``skew`` = γ3 y ``kurtosis`` = γ4
NO en exceso (normal = 3). Con una sola prueba SR0 = 0 y el DSR coincide con el PSR contra 0.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from statistics import NormalDist

from validation.metrics import sharpe_ratio

EULER_MASCHERONI = 0.5772156649015329
_NORMAL = NormalDist()


def sample_skew_kurtosis(returns: Sequence[float]) -> tuple[float, float]:
    """Asimetría y curtosis (NO en exceso; normal = 3) con momentos poblacionales, como en el artículo.

    ``nan`` si hay menos de 2 retornos o varianza 0.
    """
    n = len(returns)
    if n < 2:
        return math.nan, math.nan
    mean = math.fsum(returns) / n
    m2 = math.fsum((r - mean) ** 2 for r in returns) / n
    if m2 <= (1e-12 * max(1.0, abs(mean))) ** 2:
        return math.nan, math.nan
    m3 = math.fsum((r - mean) ** 3 for r in returns) / n
    m4 = math.fsum((r - mean) ** 4 for r in returns) / n
    return m3 / m2**1.5, m4 / m2**2


def probabilistic_sharpe_ratio(
    sharpe: float, benchmark_sharpe: float, n_obs: int, skew: float, kurtosis: float
) -> float:
    """Probabilidad de que el Sharpe real supere ``benchmark_sharpe`` (ambos por periodo). ``nan`` si no se puede."""
    values = (sharpe, benchmark_sharpe, skew, kurtosis)
    if n_obs < 2 or not all(math.isfinite(v) for v in values):
        return math.nan
    variance_term = 1.0 - skew * sharpe + (kurtosis - 1.0) / 4.0 * sharpe**2
    if variance_term <= 0:  # solo con momentos imposibles (γ4 < γ3² + 1)
        return math.nan
    z = (sharpe - benchmark_sharpe) * math.sqrt(n_obs - 1) / math.sqrt(variance_term)
    return _NORMAL.cdf(z)


def expected_max_sharpe(n_trials: int, trials_sharpe_variance: float) -> float:
    """SR0: Sharpe máximo esperado (por periodo) entre ``n_trials`` pruebas sin ventaja. 1 prueba → 0."""
    if n_trials < 1:
        raise ValueError("n_trials debe ser >= 1")
    if not trials_sharpe_variance >= 0 or not math.isfinite(trials_sharpe_variance):
        raise ValueError("trials_sharpe_variance debe ser >= 0 y finita")
    if n_trials == 1:
        return 0.0
    g = EULER_MASCHERONI
    z1 = _NORMAL.inv_cdf(1.0 - 1.0 / n_trials)
    z2 = _NORMAL.inv_cdf(1.0 - 1.0 / (n_trials * math.e))
    return math.sqrt(trials_sharpe_variance) * ((1.0 - g) * z1 + g * z2)


def deflated_sharpe_ratio(
    sharpe: float,
    n_trials: int,
    trials_sharpe_variance: float,
    n_obs: int,
    skew: float,
    kurtosis: float,
) -> float:
    """DSR = PSR contra SR0. Probabilidad (0..1); ``nan`` si el Sharpe o los momentos no están definidos."""
    return probabilistic_sharpe_ratio(
        sharpe, expected_max_sharpe(n_trials, trials_sharpe_variance), n_obs, skew, kurtosis
    )


def deflated_sharpe_from_returns(
    returns: Sequence[float], n_trials: int = 1, trials_sharpe_variance: float | None = None
) -> float:
    """DSR de una serie de retornos por periodo. Con ``n_trials > 1`` hace falta ``trials_sharpe_variance``."""
    if n_trials > 1 and trials_sharpe_variance is None:
        raise ValueError("con más de una prueba hay que dar trials_sharpe_variance (registro de pruebas)")
    skew, kurtosis = sample_skew_kurtosis(returns)
    return deflated_sharpe_ratio(
        sharpe_ratio(returns), n_trials, trials_sharpe_variance or 0.0, len(returns), skew, kurtosis
    )
