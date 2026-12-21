"""Tests de la integración de C6 en el ``ValidationReport`` de C4 y de la sección ``advanced`` de la config."""

from __future__ import annotations

import copy
import math
import random
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from core.config import CONFIG_DIR, load_config
from core.contracts import AssetClass, Fill, Instrument
from validation.advanced import (
    CHECK_NAMES,
    AdvancedSettings,
    build_advanced_report,
    cpcv_check,
    equity_return_spans,
    load_advanced_settings,
    mc_drawdown_check,
    parse_advanced_config,
    pbo_check,
    pbo_from_registry,
    plateau_check,
    plateau_with_settings,
    run_cpcv_with_settings,
)
from validation.config import ValidationThresholds, load_validation_settings
from validation.cpcv import CpcvSplit
from validation.trial_registry import TrialRegistry
from validation.walk_forward import FoldResult, WalkForwardResult, WalkForwardWindow, summarize_folds

T0 = datetime(2020, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)
SPY = Instrument("SPY", AssetClass.ETF)
EMBARGO = 5 * DAY


def settings(**changes: Any) -> AdvancedSettings:
    raw = copy.deepcopy(load_config("validation"))
    for dotted, value in changes.items():
        node = raw["advanced"]
        *path, last = dotted.split("__")
        for key in path:
            node = node[key]
        node[last] = value
    return parse_advanced_config(raw, default_embargo=EMBARGO)


def thresholds() -> ValidationThresholds:
    return load_validation_settings(default_embargo=EMBARGO).thresholds


def walk_forward(n_folds: int = 4, *, edge: float = 0.002, seed: int = 0) -> WalkForwardResult:
    """Ventanas de 120 días con equity diaria y una operación de 1 día cada 3 días."""
    rng = random.Random(seed)
    folds = []
    for f in range(n_folds):
        test_start = T0 + timedelta(days=400 + 120 * f)
        window = WalkForwardWindow(f, test_start - 365 * DAY, test_start - 10 * DAY, test_start, test_start + 120 * DAY)
        equity = 10_000.0
        curve = [(test_start, equity)]
        fills = []
        for d in range(1, 120):
            at = test_start + d * DAY
            if d % 3 == 1 and d < 118:
                price = 100.0
                move = edge + rng.gauss(0, 0.01)
                fills.append(Fill(SPY, at, 10.0, price, 1.0))
                fills.append(Fill(SPY, at + DAY, -10.0, price * (1 + move), 1.0))
                equity += 10.0 * price * move - 2.0
            curve.append((at, equity))
        folds.append(FoldResult(window, tuple(curve), tuple(fills)))
    return summarize_folds(folds, 252)


def registry_with(tmp_path: Path, n: int, *, ppy: float = 252) -> TrialRegistry:
    reg = TrialRegistry(tmp_path / "trials.jsonl")
    for i in range(n):
        rng = random.Random(i)
        reg.record(
            "trend_v1",
            {"fast_ma": 10.0 + i},
            [rng.gauss(0.0005, 0.01) for _ in range(300)],
            periods_per_year=ppy,
            data_start=T0,
            data_end=T0 + 400 * DAY,
            store_returns=True,
        )
    return reg


def smooth(params: Mapping[str, float]) -> float:
    return 1.0 - 0.1 * abs(params["fast_ma"] / 20 - 1)


def good_cpcv(n: int = 120) -> Any:
    data = [0.002 + random.Random(i).gauss(0, 0.01) for i in range(n)]
    spans = [(T0 + i * DAY, T0 + (i + 1) * DAY) for i in range(n)]

    def evaluate(split: CpcvSplit) -> list[float]:
        return [data[i] for i in split.test_indices]

    return run_cpcv_with_settings(n, evaluate, settings().cpcv, spans=spans)


# --- config ---


def test_example_config_parses_and_c4_still_loads() -> None:
    adv = load_advanced_settings(default_embargo=EMBARGO)
    assert adv.cpcv.n_groups == 6 and adv.cpcv.k_test == 2
    assert adv.cpcv.embargo == EMBARGO  # null → embargo de config/data
    assert adv.pbo.n_groups % 2 == 0
    assert adv.robustness.steps == (-0.2, -0.1, 0.1, 0.2) and adv.robustness.max_change == 0.2
    assert adv.registry_path.is_absolute() and adv.registry_path.name == "trials.jsonl"
    assert set(adv.require) == set(CHECK_NAMES) and all(adv.require.values())
    load_validation_settings(default_embargo=EMBARGO)  # C4 ignora la sección advanced
    assert load_advanced_settings().cpcv.embargo > timedelta(0)  # sin embargo dado: el de config/data


def test_explicit_cpcv_embargo() -> None:
    assert settings(cpcv__embargo_days=3).cpcv.embargo == 3 * DAY


@pytest.mark.parametrize(
    "changes",
    [
        {"cpcv__k_test": 6},
        {"cpcv__n_groups": 1},
        {"cpcv__min_positive_paths": 1.5},
        {"cpcv__embargo_days": -1},
        {"pbo__n_groups": 9},
        {"pbo__max_pbo": -0.1},
        {"robustness__steps": [0.0]},
        {"robustness__steps": []},
        {"robustness__max_change": 1.0},
        {"robustness__max_drop": 1.0},
        {"robustness__min_fraction_ok": 0.0},
        {"robustness__n_joint": 2.5},
        {"monte_carlo__method": "shuffle"},
        {"monte_carlo__max_drawdown_p95": 0.0},
        {"monte_carlo__n_sims": 0},
        {"require__pbo": "yes"},
        {"deflate_all_strategies": 1},
        {"registry_path": ""},
        {"cpcv__typo": 1},
    ],
)
def test_invalid_config_is_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        settings(**changes)


def test_missing_section_is_rejected(tmp_path: Path) -> None:
    raw = load_config("validation")
    del raw["advanced"]
    with pytest.raises(ValueError, match="advanced"):
        parse_advanced_config(raw, default_embargo=EMBARGO)
    (tmp_path / "validation.yaml").write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError):
        load_advanced_settings(default_embargo=EMBARGO, config_dir=tmp_path)
    assert (CONFIG_DIR / "validation.example.yaml").exists()


# --- checks sueltos ---


def test_missing_required_check_fails_and_optional_passes() -> None:
    adv = settings()
    for check in (
        cpcv_check(None, adv.cpcv),
        pbo_check(None, adv.pbo),
        plateau_check(None, adv.robustness),
        mc_drawdown_check(None, adv.monte_carlo),
    ):
        assert not check.passed and "no se ha hecho" in check.detail and math.isnan(check.value)
    assert cpcv_check(None, adv.cpcv, required=False).passed


def test_check_thresholds() -> None:
    adv = settings()
    result = good_cpcv()
    check = cpcv_check(result, adv.cpcv)
    assert check.value == result.fraction_positive and check.threshold == 0.6
    assert check.passed == (result.fraction_positive >= 0.6)
    plateau = plateau_with_settings({"fast_ma": 20.0}, smooth, adv.robustness, integer_params=("fast_ma",))
    assert plateau_check(plateau, adv.robustness).passed
    assert not plateau_check(
        plateau_with_settings({"fast_ma": 20.0}, lambda p: -1.0, adv.robustness), adv.robustness
    ).passed


def test_pbo_from_registry(tmp_path: Path) -> None:
    reg = registry_with(tmp_path, 6)
    result = pbo_from_registry(reg, "trend_v1", settings().pbo)
    assert result.n_trials == 6 and result.n_splits == math.comb(10, 5)
    check = pbo_check(result, settings().pbo)
    assert check.value == result.pbo and check.passed == (result.pbo <= 0.2)


def test_equity_return_spans() -> None:
    curve = [(T0 + i * DAY, 100.0 + i) for i in range(4)]
    assert equity_return_spans(curve) == [(T0, T0 + DAY), (T0 + DAY, T0 + 2 * DAY), (T0 + 2 * DAY, T0 + 3 * DAY)]


# --- informe completo ---


def test_report_takes_trial_count_and_variance_from_registry(tmp_path: Path) -> None:
    wf = walk_forward()
    reg = registry_with(tmp_path, 8)
    adv = settings()
    report = build_advanced_report(
        wf,
        strategy_id="trend_v1",
        registry=reg,
        periods_per_year=252,
        thresholds=thresholds(),
        settings=adv,
        cpcv=good_cpcv(),
        pbo=pbo_from_registry(reg, "trend_v1", adv.pbo),
        plateau=plateau_with_settings({"fast_ma": 20.0}, smooth, adv.robustness, integer_params=("fast_ma",)),
    )
    assert report.n_trials == 8
    names = [c.name for c in report.checks]
    for name in CHECK_NAMES:
        assert names.count(name) == 1
    assert report.pbo is not None
    assert report.passed == all(c.passed for c in report.checks)
    mc = next(c for c in report.checks if c.name == "mc_drawdown")
    assert 0 <= mc.value <= 1 and mc.threshold == 0.25
    assert report.to_dict()["checks"]  # serializable (plateau usa umbral nan → None)


def test_more_trials_make_deflated_sharpe_stricter(tmp_path: Path) -> None:
    wf = walk_forward(edge=0.004)
    common: dict[str, Any] = {
        "strategy_id": "trend_v1",
        "periods_per_year": 252,
        "thresholds": thresholds(),
        "settings": settings(),
    }
    few = build_advanced_report(wf, registry=registry_with(tmp_path / "a", 2), **common)
    many = build_advanced_report(wf, registry=registry_with(tmp_path / "b", 40), **common)
    assert many.n_trials == 40 and few.n_trials == 2
    assert many.deflated_sharpe <= few.deflated_sharpe


def test_missing_advanced_parts_fail_the_report(tmp_path: Path) -> None:
    report = build_advanced_report(
        walk_forward(),
        strategy_id="trend_v1",
        registry=registry_with(tmp_path, 3),
        periods_per_year=252,
        thresholds=thresholds(),
        settings=settings(),
    )
    assert not report.passed
    failed = {c.name for c in report.checks if not c.passed}
    assert {"cpcv_paths", "pbo", "robustness_plateau"} <= failed
    assert any("no se ha hecho" in r for r in report.reasons)


def test_optional_parts_do_not_fail(tmp_path: Path) -> None:
    adv = settings(require__cpcv_paths=False, require__pbo=False, require__robustness_plateau=False)
    report = build_advanced_report(
        walk_forward(),
        strategy_id="trend_v1",
        registry=registry_with(tmp_path, 3),
        periods_per_year=252,
        thresholds=thresholds(),
        settings=adv,
    )
    for c in report.checks:
        if c.name in {"cpcv_paths", "pbo", "robustness_plateau"}:
            assert c.passed


def test_report_requires_registered_trials(tmp_path: Path) -> None:
    common: dict[str, Any] = {"strategy_id": "trend_v1", "thresholds": thresholds(), "settings": settings()}
    with pytest.raises(ValueError, match="registra"):
        build_advanced_report(
            walk_forward(), registry=TrialRegistry(tmp_path / "x.jsonl"), periods_per_year=252, **common
        )


def test_report_counts_trials_of_another_frequency(tmp_path: Path) -> None:
    """Caso real del 21-12: trend_v1 tenía pruebas a 365 (universo con cripto) y se validó solo con acciones (252).

    Antes daba «mezclan frecuencias» y la estrategia no se podía validar. Ahora cuentan todas las pruebas.
    """
    common: dict[str, Any] = {"strategy_id": "trend_v1", "thresholds": thresholds(), "settings": settings()}
    reg = registry_with(tmp_path, 3, ppy=365)
    for i in range(2):
        rng = random.Random(100 + i)
        reg.record(
            "trend_v1",
            {"fast_ma": 50.0 + i},
            [rng.gauss(0.0005, 0.01) for _ in range(300)],
            periods_per_year=252,
            data_start=T0,
            data_end=T0 + 401 * DAY,
            store_returns=True,
        )
    report = build_advanced_report(walk_forward(), registry=reg, periods_per_year=252, **common)
    assert report.n_trials == 5


def test_all_strategies_scope_counts_everything(tmp_path: Path) -> None:
    reg = registry_with(tmp_path, 3)
    reg.record(
        "momentum_v1", {"lookback": 126.0}, [0.01, -0.01, 0.02], periods_per_year=252, data_start=T0, data_end=T0 + DAY
    )
    common: dict[str, Any] = {
        "strategy_id": "trend_v1",
        "registry": reg,
        "periods_per_year": 252,
        "thresholds": thresholds(),
    }
    assert build_advanced_report(walk_forward(), settings=settings(), **common).n_trials == 3
    assert build_advanced_report(walk_forward(), settings=settings(deflate_all_strategies=True), **common).n_trials == 4


def test_no_trades_means_no_monte_carlo(tmp_path: Path) -> None:
    window = WalkForwardWindow(0, T0, T0 + 100 * DAY, T0 + 110 * DAY, T0 + 200 * DAY)
    flat = FoldResult(window, tuple((T0 + (110 + d) * DAY, 10_000.0 + d) for d in range(5)))
    report = build_advanced_report(
        summarize_folds([flat], 252),
        strategy_id="trend_v1",
        registry=registry_with(tmp_path, 1),
        periods_per_year=252,
        thresholds=thresholds(),
        settings=settings(),
    )
    mc = next(c for c in report.checks if c.name == "mc_drawdown")
    assert not mc.passed and "sin operaciones" in mc.detail


def test_initial_equity_override_changes_drawdown_scale(tmp_path: Path) -> None:
    wf = walk_forward(edge=-0.002)
    common: dict[str, Any] = {
        "strategy_id": "trend_v1",
        "registry": registry_with(tmp_path, 1),
        "periods_per_year": 252,
        "thresholds": thresholds(),
        "settings": settings(),
    }
    big = build_advanced_report(wf, initial_equity=1_000_000.0, **common)
    small = build_advanced_report(wf, **common)
    big_dd, small_dd = (next(c for c in r.checks if c.name == "mc_drawdown").value for r in (big, small))
    assert 0 < big_dd < small_dd


def test_plateau_with_laxer_thresholds_than_config_fails() -> None:
    """Una meseta calculada con umbrales más laxos que la config no puede aprobar el informe."""
    from validation.robustness import parameter_plateau

    adv = settings()
    spiky = lambda p: 1.0 if p["a"] == 10 else 0.1  # noqa: E731
    lax = parameter_plateau({"a": 10.0}, spiky, min_fraction_ok=0.01, max_drop=0.95)
    assert lax.passed
    check = plateau_check(lax, adv.robustness)
    assert not check.passed and "laxos" in check.detail
    assert check.threshold == adv.robustness.min_fraction_ok
