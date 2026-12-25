"""Reentreno a mano del director (``python -m engine.ml_train``): lo que recomienda la pantalla Aprendizaje."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from engine import ml_train
from engine.live import LiveConfig
from portfolio.ml_weights import MLConfig, ModelStore
from tests.test_portfolio_ml_weights import T0
from tests.test_product_api_aprendizaje import write_journal

SHORT = ("15m", "30m", "1h")


def set_candles(
    monkeypatch: pytest.MonkeyPatch, scanner: tuple[str, ...] = SHORT, fixed: str = "yahoo:1h", *, realtime: bool = True
) -> None:
    """Las velas del bot en ``config/live``: las del escáner y las de los activos fijos."""
    asset = {"symbol": "SPY", "asset_class": "etf", "source": fixed}
    rt = {"enabled": realtime, "scanner_source": "yahoo:1h", "scanner_timeframes": list(scanner)}
    live = LiveConfig.from_dict({"universe": [asset], "realtime": rt})
    monkeypatch.setattr(LiveConfig, "from_config", lambda: live)


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> MLConfig:
    """Ajustes del ML con todo en ``tmp_path``: los tests no tocan el modelo ni el registro de verdad. El bot, con
    velas cortas."""
    cfg = MLConfig(
        enabled=True, model_path=tmp_path / "m.json", registry_path=tmp_path / "reg" / "r.jsonl", min_trades=40
    )
    monkeypatch.setattr(MLConfig, "from_config", lambda: cfg)
    set_candles(monkeypatch)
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


@pytest.mark.parametrize(
    ("scanner", "fixed", "realtime", "expected"),
    [
        (("1d",), "yahoo:1d", True, True),
        (("1d",), "yahoo", True, True),  # ``yahoo`` a secas también es diario
        (SHORT, "yahoo:1d", False, True),  # sin escáner solo cuentan los fijos
        (SHORT, "yahoo:1h", True, False),
        (("1d",), "yahoo:1h", True, None),  # el cambio a medias: faltan los fijos
        ((), "yahoo:1d", True, None),  # sin reparto, el escáner va en 1 h
    ],
)
def test_whether_the_whole_bot_decides_on_daily_candles(
    monkeypatch: pytest.MonkeyPatch, scanner: tuple[str, ...], fixed: str, realtime: bool, expected: bool | None
) -> None:
    set_candles(monkeypatch, scanner, fixed, realtime=realtime)
    assert ml_train.daily_bot() is expected


def test_changing_the_candles_starts_from_scratch_and_going_back_resumes(
    tmp_path: Path, cfg: MLConfig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Al pasar a velas de 1 día, lo aprendido con velas cortas ni se aplica ni se mezcla: se queda en su archivo."""
    train = ["--diario", str(tmp_path / "j.jsonl"), "--forzar"]
    write_journal(tmp_path, 60)  # de antes de la 0.3.27: sin velas apuntadas
    assert ml_train.main(train) == 0
    short = cfg.model_path.read_bytes()

    set_candles(monkeypatch, ("1d",), "yahoo:1d")
    model_path = ml_train.ml_config().model_path
    assert model_path.name == "m_1d.json"
    write_journal(tmp_path, 12, start=T0 + timedelta(days=200), frame="1d")
    capsys.readouterr()
    assert ml_train.main(train) == 0
    assert "solo 12 operaciones cerradas con velas de 1 día (mínimo 40)" in capsys.readouterr().out
    assert not model_path.exists()
    write_journal(tmp_path, 45, start=T0 + timedelta(days=300), frame="1d")
    assert ml_train.main(train) == 0
    assert [v.n_trades for v in ModelStore.load(model_path).versions] == [57]
    assert cfg.model_path.read_bytes() == short

    set_candles(monkeypatch)
    assert ml_train.main(train) == 0
    assert [v.n_trades for v in ModelStore.load(cfg.model_path).versions] == [60, 60]
