"""Tests de ``ValidationReport`` y de la configuración de ``validation/``."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from core.config import CONFIG_DIR
from core.contracts import AssetClass, Fill
from tests.helpers_validation import T0, curve, curve_from_returns, fill, gauss_returns, round_trip
from validation.config import (
    ValidationThresholds,
    load_validation_settings,
    parse_validation_config,
)
from validation.report import ValidationCheck, ValidationReport, build_report, build_walk_forward_report
from validation.walk_forward import (
    FoldResult,
    WalkForwardConfig,
    WalkForwardResult,
    WalkForwardWindow,
    run_walk_forward,
    walk_forward_windows,
)

THRESHOLDS = ValidationThresholds(
    require_walk_forward=True,
    min_folds=3,
    min_positive_folds=0.5,
    min_trades=30,
    min_sharpe=0.5,
    max_drawdown=0.25,
    min_profit_factor=1.1,
    min_expectancy=0.0,
    min_deflated_sharpe=0.95,
)
WF = WalkForwardConfig(
    train=timedelta(days=365),
    test=timedelta(days=90),
    step=timedelta(days=90),
    purge=timedelta(days=20),
    embargo=timedelta(days=10),
)


def _windows() -> list[WalkForwardWindow]:
    return walk_forward_windows(T0, T0 + timedelta(days=365 + 30 + 90 * 8), WF)


def _fold_fills(w: WalkForwardWindow, winners: int, losers: int) -> tuple[Fill, ...]:
    fills: list[Fill] = []
    day = 1
    for pnl in [50.0] * winners + [-20.0] * losers:
        fills += round_trip(day, day + 5, pnl, costs=2.0, start=w.test_start)
        day += 8
    return tuple(fills)


def _walk_forward(mean: float = 0.002, winners: int = 5, losers: int = 1, seed: int = 0) -> WalkForwardResult:
    def evaluate(w: WalkForwardWindow) -> FoldResult:
        rets = gauss_returns(90, mean, 0.01, seed=seed + w.index)
        return FoldResult(w, tuple(curve_from_returns(rets, start=w.test_start)), _fold_fills(w, winners, losers))

    return run_walk_forward(_windows(), evaluate, 252)


def _check(report: ValidationReport, name: str) -> ValidationCheck:
    return next(c for c in report.checks if c.name == name)


# ---------------------------------------------------------------------------------------------- informe


def test_good_strategy_passes() -> None:
    report = build_walk_forward_report(_walk_forward(), periods_per_year=252, thresholds=THRESHOLDS)
    assert report.passed, report.summary()
    assert report.reasons == (f"Supera los {len(report.checks)} filtros de validación",)
    assert report.walk_forward is not None and report.walk_forward.n_folds == 8
    assert report.metrics.n_trades == 48
    assert {c.name for c in report.checks} == {
        "walk_forward",
        "positive_folds",
        "min_trades",
        "sharpe",
        "max_drawdown",
        "profit_factor",
        "expectancy",
        "deflated_sharpe",
    }
    assert "APROBADA" in report.summary()


def test_single_backtest_without_walk_forward_fails() -> None:
    wf = _walk_forward()
    report = build_report(
        wf.stitched_curve, [f for fold in wf.folds for f in fold.fills], periods_per_year=252, thresholds=THRESHOLDS
    )
    assert not report.passed
    assert [c.name for c in report.checks if not c.passed] == ["walk_forward"]
    assert "obligatorio" in report.reasons[0]
    relaxed = replace(THRESHOLDS, require_walk_forward=False)
    assert build_report(wf.stitched_curve, [], periods_per_year=252, thresholds=relaxed).checks[0].passed


def test_noise_strategy_fails_with_reasons() -> None:
    report = build_walk_forward_report(
        _walk_forward(mean=-0.0005, winners=1, losers=3), periods_per_year=252, thresholds=THRESHOLDS
    )
    assert not report.passed
    failed = {c.name for c in report.checks if not c.passed}
    assert {"sharpe", "deflated_sharpe", "profit_factor", "expectancy"} <= failed
    assert len(report.reasons) == len(failed)
    assert "RECHAZADA" in report.summary()


def test_many_trials_deflate_the_sharpe_and_can_fail() -> None:
    wf = _walk_forward(mean=0.0012)
    one = build_walk_forward_report(wf, periods_per_year=252, thresholds=THRESHOLDS)
    many = build_walk_forward_report(
        wf, periods_per_year=252, thresholds=THRESHOLDS, n_trials=1000, trials_sharpe_variance=0.01
    )
    assert many.deflated_sharpe < one.deflated_sharpe
    assert not _check(many, "deflated_sharpe").passed
    assert many.n_trials == 1000


def test_trials_need_variance_and_n_trials_positive() -> None:
    wf = _walk_forward()
    with pytest.raises(ValueError, match="trials_sharpe_variance"):
        build_walk_forward_report(wf, periods_per_year=252, thresholds=THRESHOLDS, n_trials=10)
    with pytest.raises(ValueError, match="n_trials"):
        build_walk_forward_report(wf, periods_per_year=252, thresholds=THRESHOLDS, n_trials=0)


def test_too_few_folds_fail() -> None:
    wf = _walk_forward()
    report = build_walk_forward_report(wf, periods_per_year=252, thresholds=replace(THRESHOLDS, min_folds=9))
    assert not _check(report, "walk_forward").passed


def test_empty_walk_forward_is_an_error() -> None:
    empty = run_walk_forward([], lambda w: FoldResult(w, ()), 252)
    with pytest.raises(ValueError, match="sin ventanas"):
        build_walk_forward_report(empty, periods_per_year=252, thresholds=THRESHOLDS)


def test_undefined_metrics_fail_instead_of_passing() -> None:
    relaxed = replace(THRESHOLDS, require_walk_forward=False, min_trades=0, min_sharpe=-10, min_profit_factor=0)
    report = build_report(curve([100.0] * 50), [], periods_per_year=252, thresholds=relaxed)
    for name in ("sharpe", "profit_factor", "expectancy", "deflated_sharpe"):
        check = _check(report, name)
        assert math.isnan(check.value) and not check.passed
    assert not report.passed


def test_drawdown_limit() -> None:
    relaxed = replace(THRESHOLDS, require_walk_forward=False)
    report = build_report(curve([100, 120, 80, 130]), [], periods_per_year=252, thresholds=relaxed)
    check = _check(report, "max_drawdown")
    assert check.value == pytest.approx(1 / 3) and not check.passed
    assert "33.3%" in check.detail


def test_expectancy_must_be_strictly_positive() -> None:
    fills = [*round_trip(0, 1, 10.0), *round_trip(2, 3, -10.0)]
    relaxed = replace(THRESHOLDS, require_walk_forward=False)
    report = build_report(curve([100, 101, 100, 100]), fills, periods_per_year=252, thresholds=relaxed)
    assert _check(report, "expectancy").value == 0.0
    assert not _check(report, "expectancy").passed


def test_extra_checks_from_c6_are_integrated() -> None:
    wf = _walk_forward()
    pbo_fail = ValidationCheck("pbo", False, 0.7, 0.2, "Probabilidad de sobreajuste: 0.70 (máximo 0.2)")
    report = build_walk_forward_report(
        wf, periods_per_year=252, thresholds=THRESHOLDS, pbo=0.7, extra_checks=[pbo_fail]
    )
    assert not report.passed
    assert report.reasons == (pbo_fail.detail,)
    assert report.pbo == 0.7
    with pytest.raises(ValueError, match="repetido"):
        build_walk_forward_report(
            wf,
            periods_per_year=252,
            thresholds=THRESHOLDS,
            extra_checks=[ValidationCheck("sharpe", True, 1, 0, "otro sharpe")],
        )


def test_report_invariants() -> None:
    report = build_walk_forward_report(_walk_forward(), periods_per_year=252, thresholds=THRESHOLDS)
    with pytest.raises(ValueError, match="passed"):
        replace(report, passed=False)
    with pytest.raises(ValueError, match="checks"):
        replace(report, checks=())
    with pytest.raises(ValueError, match="explica"):
        replace(report, reasons=())


def test_to_dict_is_strict_json() -> None:
    report = build_walk_forward_report(
        _walk_forward(losers=0), periods_per_year=252, thresholds=THRESHOLDS, pbo=0.1
    )  # sin pérdidas → Profit Factor infinito
    data = report.to_dict()
    text = json.dumps(data, allow_nan=False)  # JSON estándar: nada de NaN ni Infinity
    assert json.loads(text)["passed"] is report.passed
    assert data["metrics"]["profit_factor"] is None
    assert data["walk_forward"]["n_folds"] == 8
    assert data["pbo"] == 0.1
    assert {c["name"] for c in data["checks"]} == {c.name for c in report.checks}


def test_warns_on_wrong_annualization_and_open_positions() -> None:
    relaxed = replace(THRESHOLDS, require_walk_forward=False)
    daily_crypto = curve_from_returns(gauss_returns(365, 0.001, 0.01))
    ok = build_report(daily_crypto, [], periods_per_year=365, thresholds=relaxed)
    assert not ok.warnings
    wrong = build_report(daily_crypto, [fill(1, 100.0)], periods_per_year=52, thresholds=relaxed)
    assert any("anualiza" in w for w in wrong.warnings)
    assert any("abierta" in w for w in wrong.warnings)


# ---------------------------------------------------------------------------------------------- configuración


def _example() -> dict[str, Any]:
    raw = yaml.safe_load((CONFIG_DIR / "validation.example.yaml").read_text(encoding="utf-8"))
    assert isinstance(raw, dict)
    return raw


def test_example_config_loads() -> None:
    settings = load_validation_settings()
    assert settings.periods_per_year[AssetClass.STOCK] == 252
    assert settings.periods_per_year[AssetClass.CRYPTO] == 365
    assert settings.thresholds == THRESHOLDS  # mantener en sincronía con el ejemplo
    assert settings.walk_forward.embargo == timedelta(days=10)  # embargo_days: null → el de config/data
    assert settings.walk_forward.purge == timedelta(days=30)


def test_periods_per_year_for_portfolios() -> None:
    settings = load_validation_settings(default_embargo=timedelta(days=1))
    assert settings.periods_per_year_for([AssetClass.STOCK, AssetClass.ETF]) == 252
    assert settings.periods_per_year_for([AssetClass.CRYPTO]) == 365
    assert settings.periods_per_year_for([AssetClass.STOCK, AssetClass.CRYPTO]) == 365  # mixta → 365
    with pytest.raises(ValueError):
        settings.periods_per_year_for([])


def test_unknown_sections_are_ignored_for_c6() -> None:
    raw = {**_example(), "advanced": {"cpcv": {"n_groups": 6}}}
    parse_validation_config(raw, default_embargo=timedelta(days=1))


@pytest.mark.parametrize(
    ("section", "key", "value", "match"),
    [
        ("thresholds", "min_sharpe", None, "faltan"),
        ("thresholds", "min_sharpee", 1.0, "sobran"),
        ("thresholds", "min_trades", True, "número"),
        ("thresholds", "min_trades", 2.5, "entero"),
        ("thresholds", "min_folds", math.inf, "finito"),
        ("thresholds", "min_trades", math.nan, "finito"),
        ("thresholds", "require_walk_forward", "yes", "true o false"),
        ("thresholds", "max_drawdown", 25, "entre 0 y 1"),
        ("periods_per_year", "crypto", 0, "crypto"),
        ("periods_per_year", "stock", None, "stock"),
    ],
)
def test_invalid_config_is_rejected(section: str, key: str, value: object, match: str) -> None:
    raw = _example()
    if value is None:
        del raw[section][key]
    else:
        raw[section][key] = value
    with pytest.raises(ValueError, match=match):
        parse_validation_config(raw, default_embargo=timedelta(days=1))


def test_local_config_overrides_example(tmp_path: Path) -> None:
    raw = _example()
    raw["thresholds"]["min_trades"] = 100
    (tmp_path / "validation.yaml").write_text(yaml.safe_dump(raw), encoding="utf-8")
    settings = load_validation_settings(default_embargo=timedelta(days=1), config_dir=tmp_path)
    assert settings.thresholds.min_trades == 100
