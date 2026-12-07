"""Tests de CPCV (purga, embargo, caminos) y de la probabilidad de sobreajuste (PBO)."""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta
from itertools import combinations
from statistics import fmean
from zoneinfo import ZoneInfo

import pytest

from validation.cpcv import (
    CpcvSplit,
    cpcv_splits,
    group_bounds,
    n_paths,
    n_splits,
    path_assignment,
    probability_of_backtest_overfitting,
    run_cpcv,
)
from validation.metrics import sharpe_ratio

T0 = datetime(2020, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)


def daily_spans(n: int, horizon_days: int) -> list[tuple[datetime, datetime]]:
    """Observación i: decide el día i y su etiqueta se conoce el día i + horizon_days."""
    return [(T0 + i * DAY, T0 + (i + horizon_days) * DAY) for i in range(n)]


# --- combinatoria (López de Prado, AFML cap. 12) ---


@pytest.mark.parametrize(
    ("n", "k", "splits", "paths"),
    [(6, 2, 15, 5), (10, 2, 45, 9), (6, 3, 20, 10), (16, 8, 12870, 6435), (5, 1, 5, 1), (2, 1, 2, 1)],
)
def test_counts_match_lopez_de_prado(n: int, k: int, splits: int, paths: int) -> None:
    assert n_splits(n, k) == splits == math.comb(n, k)
    assert n_paths(n, k) == paths
    assert paths * n == k * splits  # φ = k/N · C(N, k)


def test_group_bounds_are_contiguous_and_balanced() -> None:
    assert group_bounds(10, 3) == ((0, 4), (4, 7), (7, 10))
    assert group_bounds(6, 6) == tuple((i, i + 1) for i in range(6))
    with pytest.raises(ValueError):
        group_bounds(3, 4)
    with pytest.raises(ValueError):
        group_bounds(10, 1)


@pytest.mark.parametrize(("n", "k"), [(6, 2), (7, 3), (8, 4), (5, 1), (5, 4)])
def test_path_assignment_covers_every_group_and_uses_each_prediction_once(n: int, k: int) -> None:
    splits = list(combinations(range(n), k))
    assignment = path_assignment(n, k)
    assert len(assignment) == n_paths(n, k)
    used: set[tuple[int, int]] = set()
    for path in assignment:
        assert len(path) == n
        for group, split_index in enumerate(path):
            assert group in splits[split_index]  # el grupo es de prueba en esa partición
            used.add((split_index, group))
    # cada par (partición, grupo de prueba) aparece en exactamente un camino
    assert used == {(s, g) for s, groups in enumerate(splits) for g in groups}


def test_splits_without_spans_partition_all_observations() -> None:
    splits = cpcv_splits(23, 5, 2)
    assert len(splits) == 10
    for split in splits:
        assert set(split.train_indices).isdisjoint(split.test_indices)
        assert sorted(split.train_indices + split.test_indices) == list(range(23))
        assert split.purged == split.embargoed == 0
    assert splits[0].test_groups == (0, 1)
    assert splits[-1].test_groups == (3, 4)


# --- purga y embargo ---


def test_purge_removes_overlapping_labels_on_both_sides() -> None:
    # 30 días, 6 grupos de 5, etiquetas de 3 días. Prueba = grupo 2 (días 10..14).
    spans = daily_spans(30, 3)
    split = next(s for s in cpcv_splits(30, 6, 1, spans=spans) if s.test_groups == (2,))
    assert split.test_indices == (10, 11, 12, 13, 14)
    # Antes: i con i + 3 >= 10 → 7, 8, 9. Después: inicio <= 14 + 3 = 17 → 15, 16, 17.
    removed = set(range(30)) - set(split.train_indices) - set(split.test_indices)
    assert removed == {7, 8, 9, 15, 16, 17}
    assert split.purged == 6 and split.embargoed == 0


def test_embargo_only_after_the_test_block() -> None:
    spans = daily_spans(30, 3)
    split = next(s for s in cpcv_splits(30, 6, 1, spans=spans, embargo=2 * DAY) if s.test_groups == (2,))
    removed = set(range(30)) - set(split.train_indices) - set(split.test_indices)
    # Embargo: inicio en (día 17, día 19] → 18, 19. Antes del bloque no hay embargo (6 sigue entrenando).
    assert removed == {7, 8, 9, 15, 16, 17, 18, 19}
    assert split.purged == 6 and split.embargoed == 2
    assert 6 in split.train_indices and 20 in split.train_indices


def test_instant_labels_need_no_purge_but_embargo_still_applies() -> None:
    spans = daily_spans(20, 0)
    split = next(s for s in cpcv_splits(20, 4, 1, spans=spans, embargo=3 * DAY) if s.test_groups == (1,))
    removed = set(range(20)) - set(split.train_indices) - set(split.test_indices)
    assert removed == {10, 11, 12}
    assert split.purged == 0 and split.embargoed == 3


def test_adjacent_test_groups_form_one_block() -> None:
    spans = daily_spans(30, 2)
    split = next(s for s in cpcv_splits(30, 6, 2, spans=spans, embargo=DAY) if s.test_groups == (2, 3))
    removed = set(range(30)) - set(split.train_indices) - set(split.test_indices)
    # Bloque días 10..19 (fin de etiquetas: día 21). Purga 8, 9 y 20, 21; embargo 22.
    assert removed == {8, 9, 20, 21, 22}


def test_purge_uses_the_longest_label_in_the_block() -> None:
    # La primera observación de prueba tiene una etiqueta larguísima: purga todo lo que empieza antes de su fin.
    spans = daily_spans(20, 1)
    spans[10] = (spans[10][0], T0 + 16 * DAY)
    split = next(s for s in cpcv_splits(20, 4, 1, spans=spans) if s.test_groups == (2,))
    removed = set(range(20)) - set(split.train_indices) - set(split.test_indices)
    assert removed == {9, 15, 16}


def test_no_leak_property_on_random_spans() -> None:
    rng = random.Random(7)
    starts = sorted(T0 + timedelta(hours=rng.randint(0, 2000)) for _ in range(120))
    spans = [(s, s + timedelta(hours=rng.randint(0, 72))) for s in starts]
    embargo = timedelta(hours=30)
    for split in cpcv_splits(120, 8, 3, spans=spans, embargo=embargo):
        test = [spans[j] for j in split.test_indices]
        for i in split.train_indices:
            start_i, end_i = spans[i]
            for start_j, end_j in test:
                assert end_i < start_j or start_i > end_j, "solape entre entrenamiento y prueba"
                assert not end_j < start_i <= end_j + embargo, "observación dentro del embargo"
        assert len(split.train_indices) + len(split.test_indices) + split.purged + split.embargoed == 120


def test_split_without_training_is_an_error() -> None:
    spans = [(T0 + i * DAY, T0 + 100 * DAY) for i in range(10)]  # todas las etiquetas se solapan
    with pytest.raises(ValueError, match="sin entrenamiento"):
        cpcv_splits(10, 2, 1, spans=spans)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"n_groups": 5, "k_test": 0},
        {"n_groups": 5, "k_test": 5},
        {"n_groups": 1, "k_test": 1},
        {"n_groups": 5, "k_test": 1, "embargo": DAY},  # embargo sin spans
        {"n_groups": 5, "k_test": 1, "embargo": -DAY},
    ],
)
def test_invalid_arguments(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        cpcv_splits(20, **kwargs)  # type: ignore[arg-type]


def test_invalid_spans() -> None:
    spans = daily_spans(10, 1)
    with pytest.raises(ValueError, match="ordenadas"):
        cpcv_splits(10, 2, 1, spans=list(reversed(spans)))
    with pytest.raises(ValueError, match="antes de empezar"):
        cpcv_splits(10, 2, 1, spans=[(e, s) for s, e in spans])
    with pytest.raises(ValueError, match="zona horaria"):
        cpcv_splits(10, 2, 1, spans=[(s.replace(tzinfo=None), e) for s, e in spans])
    with pytest.raises(ValueError, match="intervalos"):
        cpcv_splits(11, 2, 1, spans=spans)


# --- caminos ---


def test_run_cpcv_assembles_full_paths_in_time_order() -> None:
    seen_train: list[tuple[int, ...]] = []

    def evaluate(split: CpcvSplit) -> list[float]:
        assert set(split.train_indices).isdisjoint(split.test_indices)
        seen_train.append(split.train_indices)
        return [float(i) for i in split.test_indices]

    result = run_cpcv(24, 6, 2, evaluate)
    assert result.n_paths == 5
    assert len(seen_train) == 15
    for path in result.paths:
        assert path == tuple(float(i) for i in range(24))


def test_run_cpcv_each_path_takes_the_assigned_split() -> None:
    n = 12
    bounds = group_bounds(n, 6)

    def evaluate(split: CpcvSplit) -> list[float]:
        return [split.index * 1000.0 + i for i in split.test_indices]

    result = run_cpcv(n, 6, 2, evaluate)
    for path, assignment in zip(result.paths, path_assignment(6, 2), strict=True):
        for g, split_index in enumerate(assignment):
            lo, hi = bounds[g]
            assert path[lo:hi] == tuple(split_index * 1000.0 + i for i in range(lo, hi))


def test_run_cpcv_sharpe_summary() -> None:
    rng = random.Random(3)
    data = [0.001 + rng.gauss(0, 0.01) for _ in range(300)]
    result = run_cpcv(300, 6, 2, lambda s: [data[i] for i in s.test_indices])
    # Todos los caminos son la misma serie → mismo Sharpe.
    assert len(set(result.path_sharpes)) == 1
    assert result.mean_sharpe == pytest.approx(result.path_sharpes[0])
    assert result.fraction_positive in (0.0, 1.0)


def test_run_cpcv_rejects_wrong_length_and_non_finite() -> None:
    with pytest.raises(ValueError, match="devolvió"):
        run_cpcv(12, 3, 1, lambda s: [0.0])
    with pytest.raises(ValueError, match="no finitos"):
        run_cpcv(12, 3, 1, lambda s: [math.nan] * len(s.test_indices))


def test_run_cpcv_undefined_sharpe_counts_as_not_positive() -> None:
    result = run_cpcv(12, 3, 1, lambda s: [0.0] * len(s.test_indices))
    assert result.fraction_positive == 0.0
    assert math.isnan(result.mean_sharpe)


# --- PBO ---


def test_pbo_hand_computed_example() -> None:
    a = [0.01, 0.03, -0.03, -0.01]
    b = [0.00, 0.02, 0.01, 0.03]
    c = [-0.01, 0.01, 0.00, 0.02]
    result = probability_of_backtest_overfitting([a, b, c], n_groups=2)
    # Partición 0 (prueba = 1ª mitad): elige B dentro de muestra, fuera queda 2ª de 3 → ω = 0,5 → λ = 0.
    # Partición 1 (prueba = 2ª mitad): elige A, fuera es la peor → ω = 0,25 → λ = ln(1/3).
    assert result.logits == pytest.approx((0.0, math.log(1 / 3)))
    assert result.pbo == 1.0
    assert result.prob_oos_loss == 0.5
    assert result.n_splits == 2 and result.n_trials == 3


def test_pbo_of_pure_noise_is_around_one_half() -> None:
    rng = random.Random(11)
    trials = [[rng.gauss(0, 0.01) for _ in range(800)] for _ in range(20)]
    result = probability_of_backtest_overfitting(trials, n_groups=8)
    assert result.n_splits == 70
    assert 0.3 < result.pbo < 0.7
    assert result.mean_oos_sharpe < result.mean_is_sharpe  # la elegida decepciona fuera de muestra


def test_pbo_with_a_real_edge_is_low() -> None:
    rng = random.Random(5)
    trials = [[rng.gauss(0, 0.01) for _ in range(1000)] for _ in range(10)]
    trials[4] = [x + 0.004 for x in trials[4]]
    result = probability_of_backtest_overfitting(trials, n_groups=10)
    assert result.pbo < 0.05
    assert result.prob_oos_loss < 0.05


def test_pbo_ties_use_average_rank_and_degenerate_trials_rank_last() -> None:
    same = [0.01, -0.005, 0.02, 0.0, 0.015, -0.01]
    flat = [0.0] * 6
    result = probability_of_backtest_overfitting([same, list(same), flat], n_groups=2)
    # Se elige la primera de las dos iguales; fuera empata con su copia: rango (2+3)/2 = 2,5 → ω = 0,625 > 0,5.
    assert all(lam == pytest.approx(math.log(0.625 / 0.375)) for lam in result.logits)
    assert result.pbo == 0.0


def test_pbo_with_purge_and_embargo() -> None:
    rng = random.Random(1)
    trials = [[rng.gauss(0, 0.01) for _ in range(200)] for _ in range(6)]
    spans = daily_spans(200, 5)
    plain = probability_of_backtest_overfitting(trials, n_groups=6)
    purged = probability_of_backtest_overfitting(trials, n_groups=6, spans=spans, embargo=3 * DAY)
    assert purged.n_splits == plain.n_splits == 20
    assert 0.0 <= purged.pbo <= 1.0


def test_pbo_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="al menos 2"):
        probability_of_backtest_overfitting([[0.0, 1.0]], n_groups=2)
    with pytest.raises(ValueError, match="mismas observaciones"):
        probability_of_backtest_overfitting([[0.0, 1.0, 2.0, 3.0], [0.0, 1.0]], n_groups=2)
    with pytest.raises(ValueError, match="par"):
        probability_of_backtest_overfitting([[0.1] * 9, [0.2] * 9], n_groups=3)
    with pytest.raises(ValueError, match="no finitos"):
        probability_of_backtest_overfitting([[0.1, math.inf, 0.0, 0.1], [0.0] * 4], n_groups=2)


# --- revisión: purga y embargo de punta a punta y horario de verano ---


def test_pbo_selects_on_purged_and_embargoed_training() -> None:
    """La PBO elige la mejor prueba sobre el entrenamiento YA purgado y embargado (no sobre todo el resto)."""
    rng = random.Random(1)
    trials = [[rng.gauss(0, 0.01) for _ in range(60)] for _ in range(5)]
    spans = daily_spans(60, 4)
    result = probability_of_backtest_overfitting(trials, n_groups=4, spans=spans, embargo=3 * DAY)
    expected = []
    for split in cpcv_splits(60, 4, 2, spans=spans, embargo=3 * DAY):
        assert split.purged > 0
        expected.append(max(sharpe_ratio([r[i] for i in split.train_indices]) for r in trials))
    assert result.mean_is_sharpe == pytest.approx(fmean(expected))
    assert probability_of_backtest_overfitting(trials, n_groups=4).mean_is_sharpe != result.mean_is_sharpe


def test_run_cpcv_passes_purged_splits_to_evaluate() -> None:
    spans = daily_spans(30, 3)
    seen: list[CpcvSplit] = []

    def evaluate(split: CpcvSplit) -> list[float]:
        seen.append(split)
        return [0.0] * len(split.test_indices)

    run_cpcv(30, 6, 2, evaluate, spans=spans, embargo=DAY)
    assert seen == list(cpcv_splits(30, 6, 2, spans=spans, embargo=DAY))
    assert all(s.purged > 0 for s in seen)


def test_embargo_counts_real_time_across_dst() -> None:
    """Con Europe/Madrid y el cambio de hora del 31-mar-2024, el embargo de 24 h son 24 h reales, no 23."""
    madrid = ZoneInfo("Europe/Madrid")
    t0 = datetime(2024, 3, 30, tzinfo=UTC)
    utc = [(t0 + timedelta(hours=i),) * 2 for i in range(60)]
    local = [(a.astimezone(madrid), b.astimezone(madrid)) for a, b in utc]
    e = timedelta(hours=24)
    assert cpcv_splits(60, 3, 1, spans=local, embargo=e) == cpcv_splits(60, 3, 1, spans=utc, embargo=e)
