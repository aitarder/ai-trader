"""Tests del walk-forward: límites de ventana, purga y embargo, misma regla que data/splits y unión fuera de muestra."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from core.contracts import Bar
from data.splits import DateSplit, split_bars
from tests.helpers_validation import DAY, SPY, T0, curve, curve_from_returns, fill, gauss_returns, round_trip
from validation.metrics import compute_metrics, simple_returns
from validation.walk_forward import (
    FoldResult,
    WalkForwardConfig,
    WalkForwardWindow,
    run_walk_forward,
    stitch_equity_curves,
    summarize_folds,
    walk_forward_windows,
    walk_forward_windows_for_split,
    window_bars,
)

START = datetime(2020, 1, 1, tzinfo=UTC)


def config(**overrides: object) -> WalkForwardConfig:
    base: dict[str, object] = {
        "train": timedelta(days=100),
        "test": timedelta(days=30),
        "step": timedelta(days=30),
        "purge": timedelta(days=5),
        "embargo": timedelta(days=2),
        "anchored": False,
    }
    base.update(overrides)
    return WalkForwardConfig(**base)  # type: ignore[arg-type]


def daily_bars(n: int, start: datetime = START, delay: timedelta = timedelta(hours=1)) -> list[Bar]:
    return [Bar(SPY, start + i * DAY, start + i * DAY + delay, 100, 101, 99, 100, 1) for i in range(n)]


# ---------------------------------------------------------------------------------------------- ventanas


def test_windows_exact_bounds() -> None:
    windows = walk_forward_windows(START, START + timedelta(days=200), config())
    first = windows[0]
    assert first.train == (START, START + timedelta(days=100))
    assert first.test == (START + timedelta(days=107), START + timedelta(days=137))
    # 107 + 30·k + 30 <= 200 → k = 0, 1, 2
    assert len(windows) == 3
    assert [w.index for w in windows] == [0, 1, 2]
    assert windows[-1].test_end <= START + timedelta(days=200)


def test_gap_between_train_and_test_is_purge_plus_embargo() -> None:
    cfg = config()
    for w in walk_forward_windows(START, START + timedelta(days=400), cfg):
        assert w.test_start - w.train_end == cfg.purge + cfg.embargo == timedelta(days=7)
        assert w.train_end - w.train_start == cfg.train  # ventana móvil: tamaño fijo


def test_test_windows_are_contiguous_and_never_overlap() -> None:
    windows = walk_forward_windows(START, START + timedelta(days=500), config())
    for a, b in itertools.pairwise(windows):
        assert b.test_start == a.test_end


def test_step_larger_than_test_leaves_gaps_but_no_overlap() -> None:
    windows = walk_forward_windows(START, START + timedelta(days=500), config(step=timedelta(days=45)))
    for a, b in itertools.pairwise(windows):
        assert b.test_start - a.test_end == timedelta(days=15)


def test_anchored_training_grows_from_start() -> None:
    windows = walk_forward_windows(START, START + timedelta(days=400), config(anchored=True))
    assert all(w.train_start == START for w in windows)
    sizes = [w.train_end - w.train_start for w in windows]
    assert sizes == sorted(sizes) and sizes[0] == timedelta(days=100)


def test_no_window_when_period_too_short() -> None:
    assert walk_forward_windows(START, START + timedelta(days=136), config()) == []
    assert len(walk_forward_windows(START, START + timedelta(days=137), config())) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"step": timedelta(days=10)},  # pruebas solapadas
        {"train": timedelta(0)},
        {"test": timedelta(days=-1)},
        {"purge": timedelta(days=-1)},
        {"embargo": timedelta(days=-1)},
    ],
)
def test_invalid_config_is_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        config(**overrides)


def test_window_validation() -> None:
    with pytest.raises(ValueError, match="incoherente"):
        WalkForwardWindow(0, START, START + DAY * 5, START + DAY * 4, START + DAY * 10)
    with pytest.raises(ValueError, match="zona horaria"):
        WalkForwardWindow(0, datetime(2020, 1, 1), START + DAY, START + DAY * 2, START + DAY * 3)


def test_windows_inside_split_never_touch_oos() -> None:
    split = DateSplit(
        train_start=START,
        train_end=START + timedelta(days=300),
        validation_end=START + timedelta(days=420),
        oos_end=START + timedelta(days=600),
        embargo=timedelta(days=10),
    )
    windows = walk_forward_windows_for_split(split, config())
    assert windows
    assert all(w.test_end <= split.validation_end for w in windows)
    assert all(w.test_end <= split.oos[0] for w in windows)


# ---------------------------------------------------------------------------------------------- purga y embargo


def test_purge_no_training_label_reaches_test() -> None:
    cfg = config()
    bars = daily_bars(400)
    for w in walk_forward_windows(START, START + timedelta(days=400), cfg):
        train, test = window_bars(bars, w)
        assert train and test
        # La etiqueta de una vela de entrenamiento se conoce como muy tarde en t + purge: debe ser antes de la prueba.
        assert all(b.timestamp + cfg.purge < w.test_start for b in train)
        assert all(b.available_at < w.train_end for b in train)
        assert all(w.test_start <= b.timestamp < w.test_end for b in test)
        assert not set(train) & set(test)


def test_bars_in_gap_are_dropped() -> None:
    w = walk_forward_windows(START, START + timedelta(days=200), config())[0]
    train, test = window_bars(daily_bars(200), w)
    used = {b.timestamp for b in (*train, *test)}
    gap_days = [START + i * DAY for i in range(100, 107)]
    assert not used & set(gap_days)


def test_late_available_bar_goes_out_of_training() -> None:
    w = walk_forward_windows(START, START + timedelta(days=200), config())[0]
    late = Bar(SPY, w.train_end - DAY, w.train_end + DAY, 100, 101, 99, 100, 1)  # cierra dentro, se conoce después
    on_time = Bar(SPY, w.train_end - DAY, w.train_end - timedelta(hours=1), 100, 101, 99, 100, 1)
    assert window_bars([late], w) == ((), ())
    assert window_bars([on_time], w) == ((on_time,), ())


def test_same_membership_rule_as_data_splits() -> None:
    """window_bars reparte igual que data/splits.split_bars con los mismos límites (regla común)."""
    cfg = config()
    bars = daily_bars(300, delay=timedelta(hours=30))  # retraso > 1 día: fuerza casos en los bordes
    for w in walk_forward_windows(START, START + timedelta(days=300), cfg):
        split = DateSplit(
            train_start=w.train_start,
            train_end=w.train_end,
            validation_end=w.test_end,
            oos_end=w.test_end + cfg.gap + DAY,
            embargo=cfg.gap,
        )
        reference = split_bars(bars, split)
        train, test = window_bars(bars, w)
        assert train == reference.train
        assert test == reference.validation


def test_from_dict_reads_config_and_defaults() -> None:
    raw = {"train_days": 730, "test_days": 182, "step_days": None, "purge_days": 30, "embargo_days": None}
    cfg = WalkForwardConfig.from_dict(raw, default_embargo=timedelta(days=10))
    assert cfg.step == cfg.test == timedelta(days=182)
    assert cfg.embargo == timedelta(days=10) and cfg.purge == timedelta(days=30) and cfg.anchored is False
    cfg = WalkForwardConfig.from_dict({**raw, "embargo_days": 3, "anchored": True}, default_embargo=timedelta(days=10))
    assert cfg.embargo == timedelta(days=3) and cfg.anchored is True
    with pytest.raises(ValueError, match="train_days"):
        WalkForwardConfig.from_dict({**raw, "train_days": "mucho"}, default_embargo=timedelta(0))
    with pytest.raises(ValueError, match="anchored"):
        WalkForwardConfig.from_dict({**raw, "anchored": "si"}, default_embargo=timedelta(0))


# ---------------------------------------------------------------------------------------------- ejecución y unión


def _windows(n_days: int = 400) -> list[WalkForwardWindow]:
    return walk_forward_windows(T0, T0 + timedelta(days=n_days), config())


def _fold(w: WalkForwardWindow, returns: list[float], fills: tuple[object, ...] = ()) -> FoldResult:
    return FoldResult(w, tuple(curve_from_returns(returns, start=w.test_start)), tuple(fills))  # type: ignore[arg-type]


def test_fold_rejects_data_outside_its_test_window() -> None:
    w = _windows()[0]
    with pytest.raises(ValueError, match="fuera de la prueba"):
        FoldResult(w, tuple(curve([1.0, 1.1], start=w.test_start - DAY)))
    with pytest.raises(ValueError, match="fuera de la prueba"):
        FoldResult(w, tuple(curve([1.0] * 32, start=w.test_start)))  # 31 días > prueba de 30
    with pytest.raises(ValueError, match="fuera de la prueba"):
        FoldResult(w, tuple(curve([1.0, 1.1], start=w.test_start)), (fill(1, 100.0, start=w.train_start),))
    with pytest.raises(ValueError, match="2 puntos"):
        FoldResult(w, ((w.test_start, 1.0),))


def test_stitched_returns_are_the_concatenation_of_fold_returns() -> None:
    windows = _windows()
    fold_returns = [gauss_returns(30, 0.001, 0.01, seed=i) for i in range(len(windows))]
    result = run_walk_forward(windows, lambda w: _fold(w, fold_returns[w.index]), 252)
    expected = [r for rets in fold_returns for r in rets]
    assert result.stitched_returns == pytest.approx(expected, rel=1e-9, abs=1e-12)
    assert len(result.stitched_curve) == len(expected) + 1
    total = 1.0
    for r in expected:
        total *= 1 + r
    assert result.stitched_curve[-1][1] / result.stitched_curve[0][1] == pytest.approx(total)


def test_stitch_rescales_and_rejects_overlap() -> None:
    a = curve([100.0, 110.0], start=T0)
    b = curve([50.0, 55.0, 60.5], start=T0 + DAY)
    stitched = stitch_equity_curves([a, b])
    assert [at for at, _ in stitched] == [T0, T0 + DAY, T0 + 2 * DAY, T0 + 3 * DAY]
    assert [v for _, v in stitched] == pytest.approx([100.0, 110.0, 121.0, 133.1])
    with pytest.raises(ValueError, match="solaparse"):
        stitch_equity_curves([a, curve([1.0, 2.0], start=T0)])


def test_summary_metrics_per_fold_and_positive_fraction() -> None:
    windows = _windows()
    signs = [1 if i % 3 else -1 for i in range(len(windows))]
    result = run_walk_forward(windows, lambda w: _fold(w, [0.001 * signs[w.index]] * 29 + [0.0]), 252)
    assert result.n_folds == len(windows)
    assert result.positive_fold_fraction == pytest.approx(sum(1 for s in signs if s > 0) / len(signs))
    for fold, metrics in zip(result.folds, result.fold_metrics, strict=True):
        reference = compute_metrics(fold.equity_curve, fold.fills, 252)
        assert metrics.as_dict() == pytest.approx(reference.as_dict(), nan_ok=True)


def test_trades_are_rebuilt_per_fold() -> None:
    """Una posición que queda abierta al final de una prueba no se mezcla con la siguiente."""
    w0, w1 = _windows()[:2]
    f0 = _fold(w0, [0.0] * 30, (fill(10, 100.0, start=w0.test_start + DAY),))  # queda abierta
    f1 = _fold(w1, [0.0] * 30, tuple(round_trip(1, 3, 20.0, start=w1.test_start)))
    result = summarize_folds([f1, f0], 252)  # desordenadas a propósito
    assert [f.window.index for f in result.folds] == [0, 1]
    assert len(result.trades) == 1 and result.open_trades == 1
    assert result.trades[0].gross_pnl == pytest.approx(20.0)


def test_exposure_weighted_by_fold_duration() -> None:
    w0, w1 = _windows()[:2]
    f0 = _fold(w0, [0.0] * 30, tuple(round_trip(0, 15, 1.0, start=w0.test_start)))  # 15 de 30 días
    f1 = _fold(w1, [0.0] * 30)
    assert summarize_folds([f0, f1], 252).exposure == pytest.approx(0.25)


def test_overlapping_folds_rejected() -> None:
    w = _windows()[0]
    with pytest.raises(ValueError, match="solapan"):
        summarize_folds([_fold(w, [0.0] * 30), _fold(w, [0.0] * 30)], 252)


def test_evaluate_must_return_its_own_window() -> None:
    windows = _windows()
    with pytest.raises(ValueError, match="otra ventana"):
        run_walk_forward(windows, lambda w: _fold(windows[0], [0.0] * 30), 252)


def test_stitched_metrics_match_stitched_curve() -> None:
    windows = _windows()
    result = run_walk_forward(windows, lambda w: _fold(w, gauss_returns(30, 0.0, 0.01, seed=w.index)), 365)
    m = result.metrics(365)
    reference = compute_metrics(result.stitched_curve, [], 365)
    assert m.sharpe == pytest.approx(reference.sharpe)
    assert m.max_drawdown == pytest.approx(reference.max_drawdown)
    assert simple_returns(result.stitched_curve) == pytest.approx(list(result.stitched_returns))


def test_windows_use_real_time_across_dst() -> None:
    """Revisión: con una zona con horario de verano, el hueco purga + embargo se mide en tiempo real."""
    madrid = ZoneInfo("Europe/Madrid")
    start = datetime(2024, 3, 21, tzinfo=madrid)
    cfg = config(train=10 * DAY, test=5 * DAY, step=5 * DAY, purge=DAY, embargo=timedelta(0))
    windows = walk_forward_windows(start, start + 20 * DAY, cfg)
    assert windows
    for w in windows:
        assert w.test_start.astimezone(UTC) - w.train_end.astimezone(UTC) == cfg.gap
        assert w.test_end.astimezone(UTC) - w.test_start.astimezone(UTC) == cfg.test
