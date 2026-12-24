"""Reentreno a mano del director (``python -m engine.ml_train``): lo que recomienda la pantalla Aprendizaje."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from engine import ml_train
from engine.live import LiveConfig
from portfolio.ml_weights import MLConfig, ModelStore
from tests.test_product_api_aprendizaje import write_journal


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MLConfig:
    """Ajustes del ML con todo en ``tmp_path``: los tests no tocan el modelo ni el registro de verdad."""
    cfg = MLConfig(
        enabled=True, model_path=tmp_path / "m.json", registry_path=tmp_path / "reg" / "r.jsonl", min_trades=40
    )
    monkeypatch.setattr(MLConfig, "from_config", lambda: cfg)
    return cfg


def test_retrains_from_the_journal_only_when_it_is_time(
    tmp_path: Path, cfg: MLConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    write_journal(tmp_path, 120)
    journal = str(tmp_path / "j.jsonl")
    assert ml_train.main(["--diario", journal]) == 0
    first = ModelStore.load(cfg.model_path).last
    assert first is not None and first.version == 1 and first.n_trades == 120
    assert capsys.readouterr().out.startswith("v1: ")
    assert cfg.registry_path.exists(), "cada intento cuenta para el Sharpe deflactado"

    assert ml_train.main(["--diario", journal]) == 0
    assert "no toca reentrenar hasta" in capsys.readouterr().out
    assert ml_train.main(["--diario", journal, "--forzar"]) == 0
    assert [v.version for v in ModelStore.load(cfg.model_path).versions] == [1, 2]


def test_with_few_trades_it_says_so_even_when_forced(
    tmp_path: Path, cfg: MLConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    write_journal(tmp_path, 12)
    assert ml_train.main(["--diario", str(tmp_path / "j.jsonl"), "--forzar"]) == 0
    assert "solo 12 operaciones cerradas (mínimo 40)" in capsys.readouterr().out
    assert ModelStore.load(cfg.model_path).last is None


def test_without_journal_or_switched_off_nothing_is_trained(
    tmp_path: Path, cfg: MLConfig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert ml_train.main(["--diario", str(tmp_path / "no.jsonl")]) == 2
    assert "el motor aún no ha operado" in capsys.readouterr().err
    write_journal(tmp_path, 120)
    monkeypatch.setattr(MLConfig, "from_config", lambda: replace(cfg, enabled=False))
    assert ml_train.main(["--diario", str(tmp_path / "j.jsonl"), "--forzar"]) == 0
    assert "apagado" in capsys.readouterr().out
    assert not cfg.model_path.exists()


def test_without_candles_it_learns_from_the_real_trades(
    tmp_path: Path, cfg: MLConfig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Las operaciones sombra necesitan las velas del motor: si no se pueden leer, se aprende de las reales."""

    def broken() -> LiveConfig:
        raise ValueError("config/live: falta el universo")

    monkeypatch.setattr(MLConfig, "from_config", lambda: replace(cfg, shadow_weight=0.5))
    monkeypatch.setattr(LiveConfig, "from_config", broken)
    write_journal(tmp_path, 120)
    assert ml_train.main(["--diario", str(tmp_path / "j.jsonl")]) == 0
    out = capsys.readouterr()
    assert "Sin operaciones sombra" in out.err and "v1: " in out.out
