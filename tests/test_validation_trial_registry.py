"""Tests del registro de pruebas (alimenta el nº de pruebas y la varianza de Sharpes del Sharpe deflactado)."""

from __future__ import annotations

import json
import math
import random
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from statistics import variance
from typing import Any

import pytest

from validation.deflated_sharpe import deflated_sharpe_ratio, sample_skew_kurtosis
from validation.metrics import sharpe_ratio
from validation.trial_registry import Trial, TrialRegistry, fingerprint

START = datetime(2018, 1, 1, tzinfo=UTC)
END = datetime(2023, 1, 1, tzinfo=UTC)
NOW = datetime(2026, 1, 1, tzinfo=UTC)


def noise(seed: int, n: int = 500, drift: float = 0.0) -> list[float]:
    rng = random.Random(seed)
    return [drift + rng.gauss(0, 0.01) for _ in range(n)]


def record(reg: TrialRegistry, strategy: str, params: dict[str, float], returns: list[float], **kw: Any) -> Trial:
    return reg.record(strategy, params, returns, periods_per_year=252, data_start=START, data_end=END, now=NOW, **kw)


def test_record_computes_per_period_stats_and_persists(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "trials.jsonl"
    reg = TrialRegistry(path)
    rets = noise(1, drift=0.001)
    trial = reg.record(
        "trend_v1", {"fast_ma": 20, "slow_ma": 50}, rets, periods_per_year=252, data_start=START, data_end=END, now=NOW
    )
    assert trial.sharpe == pytest.approx(sharpe_ratio(rets, 1.0))  # por periodo, sin anualizar
    skew, kurt = sample_skew_kurtosis(rets)
    assert trial.skew == pytest.approx(skew) and trial.kurtosis == pytest.approx(kurt)
    assert trial.n_obs == 500 and trial.returns is None
    assert path.exists() and len(path.read_text().splitlines()) == 1
    reloaded = TrialRegistry(path)
    assert reloaded.trials() == (trial,)


def test_store_returns_roundtrip(tmp_path: Path) -> None:
    reg = TrialRegistry(tmp_path / "t.jsonl")
    rets = noise(2)
    trial = record(reg, "trend_v1", {"a": 1.0}, rets, store_returns=True)
    assert TrialRegistry(tmp_path / "t.jsonl").trials()[0].returns == tuple(rets)
    assert trial is not None


def test_n_trials_and_variance_per_strategy(tmp_path: Path) -> None:
    reg = TrialRegistry(tmp_path / "t.jsonl")
    sharpes = []
    for i in range(5):
        rets = noise(10 + i, drift=0.0005 * i)
        sharpes.append(sharpe_ratio(rets, 1.0))
        record(reg, "trend_v1", {"fast_ma": 10.0 + i}, rets)
    record(reg, "momentum_v1", {"lookback": 126.0}, noise(99))
    stats = reg.stats("trend_v1")
    assert stats.n_trials == 5 and stats.n_with_sharpe == 5
    assert stats.sharpe_variance == pytest.approx(variance(sharpes))
    assert stats.periods_per_year == 252
    assert reg.n_trials() == 6
    assert reg.n_trials("momentum_v1") == 1
    assert reg.stats("momentum_v1").sharpe_variance == 0.0


def test_duplicates_are_logged_but_counted_once(tmp_path: Path) -> None:
    reg = TrialRegistry(tmp_path / "t.jsonl")
    first = record(reg, "trend_v1", {"fast_ma": 20.0, "slow_ma": 50.0}, noise(1))
    record(reg, "trend_v1", {"slow_ma": 50, "fast_ma": 20}, noise(1))  # mismo, otro orden y tipo
    record(reg, "trend_v1", {"fast_ma": 21.0, "slow_ma": 50.0}, noise(3))
    assert len(reg.trials("trend_v1")) == 3
    assert reg.n_trials("trend_v1") == 2
    assert reg.unique_trials("trend_v1")[0] == first


def test_fingerprint_depends_on_window_and_frequency() -> None:
    base = fingerprint("s", {"a": 1.0}, START, END, 252)
    assert base == fingerprint("s", {"a": 1}, START.astimezone(timezone(timedelta(hours=2))), END, 252.0)
    assert base != fingerprint("s", {"a": 1.0}, START, END + timedelta(days=1), 252)
    assert base != fingerprint("s", {"a": 1.0}, START, END, 365)
    assert base != fingerprint("t", {"a": 1.0}, START, END, 252)
    assert base != fingerprint("s", {"a": 1.1}, START, END, 252)


def test_trial_without_sharpe_counts_but_not_in_variance(tmp_path: Path) -> None:
    reg = TrialRegistry(tmp_path / "t.jsonl")
    record(reg, "trend_v1", {"a": 1.0}, noise(1))
    record(reg, "trend_v1", {"a": 2.0}, noise(2))
    flat = record(reg, "trend_v1", {"a": 3.0}, [0.0] * 50)  # no operó
    short = record(reg, "trend_v1", {"a": 4.0}, [0.01])
    stats = reg.stats("trend_v1")
    assert stats.n_trials == 4 and stats.n_with_sharpe == 2
    for t in (flat, short):
        assert t.sharpe is None and t.skew is None and t.kurtosis is None
    assert math.isnan(reg.deflated_sharpe(flat))


def test_mixed_frequencies_need_a_target_frequency(tmp_path: Path) -> None:
    reg = TrialRegistry(tmp_path / "t.jsonl")
    daily = record(reg, "trend_v1", {"a": 1.0}, noise(1, drift=0.001))
    crypto = reg.record("trend_v1", {"a": 2.0}, noise(2), periods_per_year=365, data_start=START, data_end=END)
    record(reg, "trend_v1", {"a": 3.0}, noise(3))
    with pytest.raises(ValueError, match="frecuencias"):
        reg.stats("trend_v1")
    stats = reg.stats("trend_v1", periods_per_year=252)
    assert stats.n_trials == 3 and stats.periods_per_year == 252  # todas cuentan: no se descarta ninguna
    assert crypto.sharpe is not None and daily.sharpe is not None
    others = [t.sharpe for t in reg.unique_trials("trend_v1") if t.periods_per_year == 252 and t.sharpe is not None]
    converted = crypto.sharpe * math.sqrt(365 / 252)  # mismo Sharpe anualizado
    assert stats.sharpe_variance == pytest.approx(variance([*others, converted]))
    assert math.isfinite(reg.deflated_sharpe(daily))
    with pytest.raises(ValueError, match="positivo"):
        reg.stats("trend_v1", periods_per_year=0)


def test_deflated_sharpe_uses_registry_counts(tmp_path: Path) -> None:
    reg = TrialRegistry(tmp_path / "t.jsonl")
    best = record(reg, "trend_v1", {"a": 0.0}, noise(0, n=1000, drift=0.002))
    alone = reg.deflated_sharpe(best)
    for i in range(1, 30):
        record(reg, "trend_v1", {"a": float(i)}, noise(i, n=1000))
    stats = reg.stats("trend_v1")
    assert best.sharpe is not None and best.skew is not None and best.kurtosis is not None
    expected = deflated_sharpe_ratio(
        best.sharpe, stats.n_trials, stats.sharpe_variance, best.n_obs, best.skew, best.kurtosis
    )
    deflated = reg.deflated_sharpe(best)
    assert stats.n_trials == 30
    assert deflated == pytest.approx(expected)
    assert deflated < alone  # más pruebas → más exigente
    # Contar todas las estrategias es aún más exigente o igual.
    record(reg, "other_v1", {"b": 1.0}, noise(500, n=1000, drift=0.003))
    assert reg.deflated_sharpe(best, all_strategies=True) <= deflated + 1e-12


def test_deflated_sharpe_requires_registered_trial(tmp_path: Path) -> None:
    reg = TrialRegistry(tmp_path / "a.jsonl")
    trial = record(TrialRegistry(tmp_path / "b.jsonl"), "trend_v1", {"a": 1.0}, noise(1))
    with pytest.raises(ValueError, match="no está en este registro"):
        reg.deflated_sharpe(trial)


def test_returns_matrix_for_pbo(tmp_path: Path) -> None:
    reg = TrialRegistry(tmp_path / "t.jsonl")
    for i in range(3):
        record(reg, "trend_v1", {"a": float(i)}, noise(i, n=40), store_returns=True)
    trials, matrix = reg.returns_matrix("trend_v1")
    assert len(trials) == len(matrix) == 3 and all(len(r) == 40 for r in matrix)
    record(reg, "trend_v1", {"a": 9.0}, noise(9, n=40))  # sin retornos guardados
    with pytest.raises(ValueError, match="no guardaron"):
        reg.returns_matrix("trend_v1")


def test_returns_matrix_requires_same_window(tmp_path: Path) -> None:
    reg = TrialRegistry(tmp_path / "t.jsonl")
    record(reg, "trend_v1", {"a": 1.0}, noise(1, n=40), store_returns=True)
    reg.record(
        "trend_v1",
        {"a": 2.0},
        noise(2, n=40),
        periods_per_year=252,
        data_start=START,
        data_end=END + timedelta(1),
        store_returns=True,
    )
    with pytest.raises(ValueError, match="no comparten"):
        reg.returns_matrix("trend_v1")
    with pytest.raises(ValueError, match="al menos 2"):
        reg.returns_matrix("nada")


@pytest.mark.parametrize(
    ("params", "returns", "kw", "match"),
    [
        ({"a": True}, [0.1, 0.2], {}, "número finito"),
        ({"a": math.nan}, [0.1, 0.2], {}, "número finito"),
        ({"a": 1.0}, [0.1, math.inf], {}, "finitos"),
        ({"a": 1.0}, [0.1, 0.2], {"periods_per_year": 0}, "periods_per_year"),
        ({"a": 1.0}, [0.1, 0.2], {"data_start": END, "data_end": START}, "anterior"),
        ({"a": 1.0}, [0.1, 0.2], {"data_start": datetime(2018, 1, 1)}, "zona horaria"),
    ],
)
def test_invalid_records(
    tmp_path: Path, params: dict[str, float], returns: list[float], kw: dict[str, Any], match: str
) -> None:
    reg = TrialRegistry(tmp_path / "t.jsonl")
    args: dict[str, Any] = {"periods_per_year": 252, "data_start": START, "data_end": END} | kw
    with pytest.raises(ValueError, match=match):
        reg.record("trend_v1", params, returns, **args)
    assert not (tmp_path / "t.jsonl").exists()  # nada a medias en disco


def test_empty_registry_and_corrupt_file(tmp_path: Path) -> None:
    reg = TrialRegistry(tmp_path / "t.jsonl")
    assert reg.n_trials() == 0
    with pytest.raises(ValueError, match="no hay pruebas"):
        reg.stats()
    record(reg, "trend_v1", {"a": 1.0}, noise(1))
    with (tmp_path / "t.jsonl").open("a") as fh:
        fh.write("{esto no es json\n")
    with pytest.raises(ValueError, match=r"t\.jsonl:2"):
        TrialRegistry(tmp_path / "t.jsonl")


def test_the_same_window_with_other_assets_or_bars_is_another_trial(tmp_path: Path) -> None:
    """Validar en ETF y luego en acciones (mismas fechas y parámetros) pasaba por repetir la misma prueba."""
    reg = TrialRegistry(tmp_path / "t.jsonl")
    returns = {"1d:etf": noise(1), "1d:acciones": noise(2), "1h:acciones": noise(3)}
    for dataset, rets in returns.items():
        record(reg, "trend_v2", {"slow_ma": 100.0}, rets, dataset=dataset)
        record(reg, "trend_v2", {"slow_ma": 100.0}, rets, dataset=dataset)  # repetida de verdad: cuenta una vez
    stats = TrialRegistry(tmp_path / "t.jsonl").stats("trend_v2")
    assert stats.n_trials == 3
    assert stats.sharpe_variance == pytest.approx(variance(sharpe_ratio(r, 1.0) for r in returns.values()))
    # Un registro anterior, sin ``dataset``, se sigue leyendo y conserva su huella.
    old = record(reg, "trend_v2", {"slow_ma": 100.0}, noise(4))
    assert old.fingerprint == fingerprint("trend_v2", {"slow_ma": 100.0}, START, END, 252)
    lines = [json.loads(x) for x in reg.path.read_text(encoding="utf-8").splitlines()]
    del lines[-1]["dataset"]
    reg.path.write_text("".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8")
    assert TrialRegistry(reg.path).trials()[-1] == old and reg.n_trials() == 4


def test_a_cut_last_line_does_not_block_every_later_validation(tmp_path: Path) -> None:
    """Un apagón (o actualizar la app) a mitad de una prueba: esa se repite y las demás siguen contando."""
    path = tmp_path / "t.jsonl"
    reg = TrialRegistry(path)
    for i in range(3):
        record(reg, "trend_v1", {"a": float(i)}, noise(i), store_returns=True)
    whole = path.read_bytes()
    path.write_bytes(whole[:-500])
    again = TrialRegistry(path)
    assert again.n_trials() == 2
    record(again, "trend_v1", {"a": 2.0}, noise(2), store_returns=True)
    assert again.n_trials() == 3 and len(path.read_text(encoding="utf-8").splitlines()) == 3
    path.write_bytes(whole[:-1])  # solo le faltaba el salto de línea: estaba entera y no se pierde
    assert TrialRegistry(path).n_trials() == 3
    record(again, "trend_v1", {"a": 3.0}, noise(3))
    assert again.n_trials() == 4


def test_unknown_format_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    record(TrialRegistry(path), "trend_v1", {"a": 1.0}, noise(1))
    raw = json.loads(path.read_text())
    raw["version"] = 99
    path.write_text(json.dumps(raw) + "\n")
    with pytest.raises(ValueError, match="versión"):
        TrialRegistry(path)


def test_counts_trials_recorded_by_another_instance(tmp_path: Path) -> None:
    """Dos procesos (o instancias) con el mismo archivo: ninguno puede contar de menos."""
    path = tmp_path / "t.jsonl"
    research, validator = TrialRegistry(path), TrialRegistry(path)
    best = record(validator, "trend_v1", {"a": 0.0}, noise(0, drift=0.002))
    for i in range(1, 10):
        record(research, "trend_v1", {"a": float(i)}, noise(i))
    assert validator.n_trials("trend_v1") == 10
    assert validator.stats("trend_v1").n_with_sharpe == 10
    assert research.deflated_sharpe(best) == pytest.approx(validator.deflated_sharpe(best))


def test_variance_needs_two_defined_sharpes_when_several_trials(tmp_path: Path) -> None:
    """Muchas pruebas sin operaciones y una sola con Sharpe: varianza 0 desactivaría la deflación → error."""
    reg = TrialRegistry(tmp_path / "t.jsonl")
    best = record(reg, "trend_v1", {"a": 0.0}, noise(0, drift=0.002))
    assert reg.stats("trend_v1").n_trials == 1  # una sola prueba: SR0 = 0 es correcto
    for i in range(1, 20):
        record(reg, "trend_v1", {"a": float(i)}, [0.0] * 50)
    with pytest.raises(ValueError, match="varianza"):
        reg.stats("trend_v1")
    with pytest.raises(ValueError, match="varianza"):
        reg.deflated_sharpe(best)


@pytest.mark.parametrize("line", ["[]", "null", "1", '"x"'])
def test_non_object_line_is_a_clear_corruption_error(tmp_path: Path, line: str) -> None:
    path = tmp_path / "t.jsonl"
    path.write_text(line + "\n")
    with pytest.raises(ValueError, match="corrupta"):
        TrialRegistry(path)


def test_nan_in_file_is_corruption(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    trial = record(TrialRegistry(path), "trend_v1", {"a": 1.0}, noise(1))
    path.write_text(path.read_text().replace(f'"sharpe":{json.dumps(trial.sharpe)}', '"sharpe":NaN'))
    with pytest.raises(ValueError, match="corrupta"):
        TrialRegistry(path)


def test_params_not_object_is_corruption(tmp_path: Path) -> None:
    path = tmp_path / "t.jsonl"
    record(TrialRegistry(path), "trend_v1", {"a": 1.0}, noise(1))
    raw = json.loads(path.read_text())
    raw["params"] = [1]
    path.write_text(json.dumps(raw) + "\n")
    with pytest.raises(ValueError, match="corrupta"):
        TrialRegistry(path)
