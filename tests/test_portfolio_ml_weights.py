"""S20: pesos por estrategia aprendidos del diario (netos de costes), validados fuera de muestra."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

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
from portfolio.ml_weights import (
    MLConfig,
    ModelStore,
    apply_weights,
    retrain,
    trades_from_journal,
)
from portfolio.params import load_params
from portfolio.voting import tally
from validation.trial_registry import TrialRegistry

SPY = Instrument("SPY", AssetClass.ETF)
T0 = datetime(2024, 1, 2, 21, tzinfo=UTC)


def signal(sid: str, direction: Direction, at: datetime, strength: float = 0.8) -> Signal:
    return Signal(sid, SPY, at, direction, strength, 1.0, Horizon.MEDIUM, "test")


def decision(at: datetime, signals: list[Signal], direction: Direction = Direction.LONG) -> DecisionRecord:
    proposal = TradeProposal(SPY, at, direction, 0.6, 0.01, 0.05, tuple(signals), "test")
    verdict = RiskVerdict(proposal, RiskDecision.APPROVE, 10.0, ("ok",), 1.0)
    return DecisionRecord(at, verdict, "paper")


def world(
    n: int, *, seed: int = 1, accuracy: float = 0.85, start: datetime = T0
) -> tuple[list[DecisionRecord], list[Fill]]:
    """``good`` acierta el resultado neto con ``accuracy``; ``noise`` vota al azar."""
    rng = random.Random(seed)
    decisions: list[DecisionRecord] = []
    fills: list[Fill] = []
    for i in range(n):
        at = start + timedelta(days=3 * i)
        wins = rng.random() < 0.5
        good_right = rng.random() < accuracy
        good = Direction.LONG if wins == good_right else Direction.SHORT
        noise = rng.choice([Direction.LONG, Direction.SHORT])
        decisions.append(decision(at, [signal("good", good, at), signal("noise", noise, at)]))
        exit_price = 103.0 if wins else 97.0
        fills.append(Fill(SPY, at + timedelta(hours=13), 10.0, 100.0, 1.0))
        fills.append(Fill(SPY, at + timedelta(days=2), -10.0, exit_price, 1.0))
    return decisions, fills


def cfg(tmp: Path, **kw: object) -> MLConfig:
    return MLConfig(model_path=tmp / "m.json", registry_path=tmp / "r.jsonl", min_trades=40, **kw)  # type: ignore[arg-type]


def test_operaciones_netas_de_costes_con_votos_alineados() -> None:
    d, f = world(3)
    trades = trades_from_journal(d, f)
    assert len(trades) == 3
    t = trades[0]
    assert t.net_pnl in (pytest.approx(28.0), pytest.approx(-32.0))  # ±30 − 2 de costes
    assert set(t.votes) == {"good", "noise"}


def test_costes_convierten_una_ganancia_pequena_en_perdida() -> None:
    at = T0
    trades = trades_from_journal(
        [decision(at, [signal("good", Direction.LONG, at)])],
        [Fill(SPY, at + timedelta(hours=1), 10.0, 100.0, 3.0), Fill(SPY, at + timedelta(days=1), -10.0, 100.5, 3.0)],
    )
    assert trades[0].net_pnl == pytest.approx(-1.0) and not trades[0].won


def test_operacion_abierta_o_sin_decision_no_cuenta() -> None:
    at = T0
    assert (
        trades_from_journal([], [Fill(SPY, at, 1.0, 100.0, 0.0), Fill(SPY, at + timedelta(days=1), -1.0, 101.0, 0.0)])
        == []
    )
    assert trades_from_journal([decision(at, [])], [Fill(SPY, at + timedelta(hours=1), 1.0, 100.0, 0.0)]) == []


def test_aprende_a_pesar_mas_la_estrategia_que_acierta(tmp_path: Path) -> None:
    d, f = world(200)
    c = cfg(tmp_path)
    reg = TrialRegistry(tmp_path / "r.jsonl")
    result = retrain(d, f, c, T0 + timedelta(days=700), registry=reg)
    model = result.model
    assert model is not None and model.approved, result.message
    assert model.weights["good"] > 1.5 > model.weights["noise"]
    assert reg.n_trials("director_ml") == 1  # cuenta como prueba para el Sharpe deflactado
    # Reproducible: mismo diario → mismos pesos.
    again = retrain(d, f, cfg(tmp_path / "otro"), T0 + timedelta(days=700)).model
    assert again is not None and again.weights == model.weights


def test_sin_ventaja_real_no_se_aprueba(tmp_path: Path) -> None:
    d, f = world(200, accuracy=0.5, seed=3)
    model = retrain(d, f, cfg(tmp_path, min_improvement=0.01), T0 + timedelta(days=700)).model
    assert model is not None and not model.approved
    assert ModelStore.load(tmp_path / "m.json").active is None
    params = load_params()
    assert apply_weights(params, model) is params  # sin modelo aprobado, el director no cambia


def test_minimo_de_operaciones_y_ciclo(tmp_path: Path) -> None:
    d, f = world(30)
    assert retrain(d, f, cfg(tmp_path), T0 + timedelta(days=700)).model is None
    d, f = world(200)
    now = T0 + timedelta(days=700)
    assert retrain(d, f, cfg(tmp_path), now).model is not None
    later = retrain(d, f, cfg(tmp_path), now + timedelta(days=10))
    assert later.model is None and "no toca" in later.message
    assert retrain(d, f, cfg(tmp_path), now + timedelta(days=10), force=True).model is not None


def test_no_mira_al_futuro(tmp_path: Path) -> None:
    d, f = world(200)
    now = T0 + timedelta(days=300)  # solo ~100 operaciones cerradas en esta fecha
    model = retrain(d, f, cfg(tmp_path), now).model
    assert model is not None and model.data_end <= now and model.n_trades < 200


def test_pesos_entran_en_la_votacion(tmp_path: Path) -> None:
    d, f = world(200)
    model = retrain(d, f, cfg(tmp_path), T0 + timedelta(days=700)).model
    params = apply_weights(load_params(), model)
    at = T0
    sigs = [signal("good", Direction.LONG, at), signal("noise", Direction.SHORT, at)]
    plain = tally(sigs, (), multipliers={})
    weighted = tally(sigs, (), multipliers=params.regime_multipliers[Direction.FLAT])
    assert plain.score == pytest.approx(0.0)
    assert weighted.score > 0.2  # ahora manda la que acierta


def test_config_de_ejemplo() -> None:
    c = MLConfig.from_config()
    assert c.min_trades >= 10 and c.weight_min <= 1 <= c.weight_max
    with pytest.raises(ValueError, match="desconocidas"):
        MLConfig.from_dict({"otra": 1})
