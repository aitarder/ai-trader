"""La validación continua (C28) conectada al motor: encenderla en la configuración no hacía nada."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

import engine.live as live
from core.contracts import (
    AssetClass,
    DecisionRecord,
    Direction,
    Fill,
    Horizon,
    Instrument,
    RiskDecision,
    RiskVerdict,
    Signal,
    TradeProposal,
)
from engine.journal import JsonlJournal, MemoryJournal
from engine.strategy_bench_job import run_weekly_selection, validated_ids
from engine.strategy_roster import record_validation, record_validation_results
from portfolio.strategy_selection import SelectionConfig, load_multipliers
from strategies.params import resolve_params
from tests.test_engine_live import FakeSource, session

SPY = Instrument("SPY", AssetClass.ETF)
T0 = datetime(2024, 1, 2, 21, tzinfo=UTC)
NOW = T0 + timedelta(days=60)


def _trade(journal: JsonlJournal, at: datetime, strategy: str, exit_price: float) -> None:
    vote = Signal(strategy, SPY, at, Direction.LONG, 1.0, 1.0, Horizon.SHORT, "t")
    proposal = TradeProposal(SPY, at, Direction.LONG, 0.6, 0.01, 0.05, (vote,), "t")
    journal.record(DecisionRecord(at, RiskVerdict(proposal, RiskDecision.APPROVE, 10.0, ("ok",), 1.0), "paper"))
    journal.record_fill(Fill(SPY, at + timedelta(minutes=5), 10.0, 100.0, 1.0), "paper")
    journal.record_fill(Fill(SPY, at + timedelta(hours=5), -10.0, exit_price, 1.0), "paper")


@pytest.fixture
def journal_path(tmp_path: Path) -> Path:
    """25 operaciones ganadoras de ``trend_v1`` y 25 perdedoras de ``momentum_v1``, una detrás de otra."""
    path = tmp_path / "journal.jsonl"
    journal = JsonlJournal(path)
    for i in range(25):
        _trade(journal, T0 + timedelta(days=i), "trend_v1", 104.0 + i % 3)
        _trade(journal, T0 + timedelta(days=i, hours=6), "momentum_v1", 95.0 + i % 3)
    return path


def _config(tmp_path: Path, *, enabled: bool = True) -> SelectionConfig:
    return SelectionConfig(state_path=tmp_path / "pesos.json", enabled=enabled)


def test_revision_semanal_cambia_los_pesos_y_lo_cuenta(tmp_path: Path, journal_path: Path) -> None:
    notes = MemoryJournal()

    def run(now: datetime) -> list[str]:
        cfg = _config(tmp_path)
        return run_weekly_selection(journal_path=journal_path, now=now, cfg=cfg, approved={"trend_v1"}, journal=notes)

    texts = run(NOW)
    assert load_multipliers(tmp_path / "pesos.json") == {"trend_v1": 1.25, "momentum_v1": 0.75}
    assert len(texts) == 2 and [n.message for n in notes.notes] == texts
    assert any("El voto de momentum_v1 pesa ahora x0.75 (antes x1.00): baja" in t for t in texts)
    assert run(NOW + timedelta(days=1)) == [], "una vez por semana"
    assert len(run(NOW + timedelta(days=8))) == 2


def test_apagada_no_hace_nada(tmp_path: Path, journal_path: Path) -> None:
    assert run_weekly_selection(journal_path=journal_path, now=NOW, cfg=_config(tmp_path, enabled=False)) == []
    assert not (tmp_path / "pesos.json").exists()


def test_sin_validar_no_sube_aunque_gane(tmp_path: Path, journal_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Las ★ votan siempre, pero si su última validación no pasa solo pueden perder peso."""
    approvals = tmp_path / "strategies_approved.json"
    monkeypatch.setattr("engine.strategy_bench_job.roster_settings", lambda: (approvals, 24.0))
    assert validated_ids(NOW) == set()
    run_weekly_selection(journal_path=journal_path, now=NOW, cfg=_config(tmp_path))
    assert load_multipliers(tmp_path / "pesos.json") == {"trend_v1": 1.0, "momentum_v1": 0.75}
    good, bad = (True, "ok"), (False, "PF 0,69")
    record_validation(approvals, {"breakout_v1": good, "trend_v2": bad}, NOW - timedelta(days=2))
    results = approvals.with_name("validation_results.json")
    votes_with = resolve_params("trend_v1", None)

    def validate_stars(params: dict[str, float]) -> None:
        stars = {"trend_v1": good, "momentum_v1": bad}
        record_validation_results(results, stars, NOW, timeframe="1d", params={"trend_v1": params})

    validate_stars({**votes_with, "slow_ma": 100.0})  # pasó con las medias de I3, que no son las que votan
    assert validated_ids(NOW) == {"breakout_v1"}
    validate_stars(votes_with)
    assert validated_ids(NOW) == {"breakout_v1", "trend_v1"}


def test_el_director_en_vivo_lee_los_pesos_solo_si_esta_encendida(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def director_path(cfg: SelectionConfig | Exception) -> Path | None:
        def from_config() -> SelectionConfig:
            if isinstance(cfg, Exception):
                raise cfg
            return cfg

        monkeypatch.setattr(SelectionConfig, "from_config", staticmethod(from_config))
        built, *_ = session(tmp_path, FakeSource())
        path: Path | None = built.engine.director.strategy_state_path  # type: ignore[attr-defined]
        return path

    assert director_path(_config(tmp_path)) == tmp_path / "pesos.json"
    assert director_path(_config(tmp_path, enabled=False)) is None
    assert director_path(ValueError("step > 0")) is None and "step > 0" in capsys.readouterr().err


def test_un_fallo_en_la_revision_no_para_el_motor(
    tmp_path: Path, journal_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    built, *_ = session(tmp_path, FakeSource())
    monkeypatch.setattr(SelectionConfig, "from_config", classmethod(lambda cls: _config(tmp_path)))
    (tmp_path / "pesos.json").write_text("{roto", encoding="utf-8")
    live._safe_selection(built, journal_path, NOW)  # type: ignore[arg-type]
    assert "Error en la validación continua" in capsys.readouterr().err
    (tmp_path / "pesos.json").unlink()
    live._safe_selection(built, journal_path, NOW)  # type: ignore[arg-type]
    assert "momentum_v1 pesa ahora x0.75" in capsys.readouterr().out
    assert json.loads((tmp_path / "pesos.json").read_text(encoding="utf-8"))["multipliers"]["momentum_v1"] == 0.75
