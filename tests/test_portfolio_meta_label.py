"""C27: meta-labeling (triple barrera, reentreno por ciclos, versiones, rollback, filtro del director)."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import (
    AssetClass,
    Bar,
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
from portfolio.meta_label import (
    MetaFilter,
    MetaLabelConfig,
    MetaStore,
    proposal_features,
    retrain_meta,
    sample_from_barrier,
    samples_from_journal,
    triple_barrier,
)

SPY = Instrument("SPY", AssetClass.ETF)
T0 = datetime(2024, 1, 2, 21, tzinfo=UTC)


def proposal(at: datetime, prob: float) -> TradeProposal:
    sig = Signal("s", SPY, at, Direction.LONG, 0.8, 1.0, Horizon.MEDIUM, "t")
    return TradeProposal(SPY, at, Direction.LONG, prob, 0.01, 0.05, (sig,), "t")


def world(n: int, seed: int = 1) -> tuple[list[DecisionRecord], list[Fill]]:
    """La probabilidad propuesta predice el resultado (alta → gana casi siempre)."""
    rng = random.Random(seed)
    decisions: list[DecisionRecord] = []
    fills: list[Fill] = []
    for i in range(n):
        at = T0 + timedelta(days=3 * i)
        prob = rng.uniform(0.55, 0.9)
        win = rng.random() < (0.1 if prob < 0.72 else 0.9)
        p = proposal(at, prob)
        decisions.append(DecisionRecord(at, RiskVerdict(p, RiskDecision.APPROVE, 10.0, ("ok",), 1.0), "paper"))
        fills.append(Fill(SPY, at + timedelta(hours=13), 10.0, 100.0, 1.0))
        fills.append(Fill(SPY, at + timedelta(days=2), -10.0, 103.0 if win else 97.0, 1.0))
    return decisions, fills


def cfg(tmp: Path, **kw: object) -> MetaLabelConfig:
    return MetaLabelConfig(model_path=tmp / "m.json", enabled=True, **kw)  # type: ignore[arg-type]


def bar(i: int, o: float, h: float, low: float, c: float) -> Bar:
    ts = T0 + timedelta(days=i + 1)
    return Bar(SPY, ts, ts, o, h, low, c, 1000.0)


def test_triple_barrera_con_costes() -> None:
    up = [bar(0, 100, 101, 99.5, 100.5), bar(1, 100.5, 111, 100, 110)]
    r = triple_barrier(up, Direction.LONG, 0.05, 0.10, 5, 0.002)
    assert r is not None and r.outcome == "objetivo" and r.net_return == pytest.approx(0.10 - 0.002)
    r = triple_barrier([bar(0, 100, 101, 94, 96)], Direction.LONG, 0.05, 0.10, 5, 0.002)
    assert r is not None and r.outcome == "stop" and r.net_return == pytest.approx(-0.052)
    # tocar stop y objetivo en la misma vela: gana el stop
    r = triple_barrier([bar(0, 100, 120, 90, 100)], Direction.LONG, 0.05, 0.10, 5, 0.0)
    assert r is not None and r.outcome == "stop"
    # corto: el signo se invierte
    r = triple_barrier([bar(0, 100, 101, 89, 90)], Direction.SHORT, 0.05, 0.10, 5, 0.0)
    assert r is not None and r.outcome == "objetivo" and r.net_return == pytest.approx(0.10)


def test_triple_barrera_no_rellena_con_futuro() -> None:
    quiet = [bar(i, 100, 101, 99, 100) for i in range(3)]
    assert triple_barrier(quiet, Direction.LONG, 0.05, 0.10, 5, 0.0) is None  # faltan velas: aún no se sabe
    r = triple_barrier(quiet, Direction.LONG, 0.05, 0.10, 3, 0.001)
    assert r is not None and r.outcome == "tiempo" and r.net_return == pytest.approx(-0.001)


def test_sample_from_barrier_ignora_velas_previas() -> None:
    p = proposal(T0, 0.7)
    before = Bar(SPY, T0 - timedelta(days=1), T0 - timedelta(days=1), 1.0, 1.0, 1.0, 1.0, 1.0)
    s = sample_from_barrier(p, [before, bar(0, 100, 111, 99, 110)], MetaLabelConfig(), 0.0)
    assert s is not None and s.won and s.net_r == pytest.approx(2.0)


def test_muestras_del_diario_netas_de_costes() -> None:
    d, f = world(3)
    s = samples_from_journal(d, f)
    assert len(s) == 3 and s[0].net_r != 0
    assert set(s[0].features) == {"edge", "stop", "n_favor", "agreement", "conviction", "fraction"}


def test_una_entrada_en_varias_ejecuciones_arriesga_lo_mismo_que_en_una() -> None:
    """IBKR parte las órdenes: contando solo el primer trozo, el resultado en R salía multiplicado (aquí, por 5)."""
    d, f = world(1)
    entry, exit_ = f
    pieces = [replace(entry, quantity=q, costs=c) for q, c in ((2.0, 0.2), (5.0, 0.5), (3.0, 0.3))]
    pieces = [replace(p, filled_at=p.filled_at + timedelta(seconds=i)) for i, p in enumerate(pieces)]
    halves = [replace(exit_, quantity=-4.0, costs=0.4), replace(exit_, quantity=-6.0, costs=0.6)]
    (whole,), (split,) = samples_from_journal(d, f), samples_from_journal(d, [*pieces, *halves])
    assert split.net_r == pytest.approx(whole.net_r) and split.won == whole.won


def test_reentreno_solo_por_ciclo_y_con_minimo(tmp_path: Path) -> None:
    c = cfg(tmp_path)
    d, f = world(20)
    r = retrain_meta(d, f, c, T0 + timedelta(days=100))
    assert r.model is None and "mínimo" in r.message
    d, f = world(150)
    now = T0 + timedelta(days=600)
    r = retrain_meta(d, f, c, now)
    assert r.model is not None and r.model.approved and r.model.version == 1
    assert r.model.metrics["test_log_loss"] < r.model.metrics["base_log_loss"]
    again = retrain_meta(d, f, c, now + timedelta(days=10))
    assert again.model is None and "no toca" in again.message
    later = retrain_meta(d, f, c, now + timedelta(days=64))
    assert later.model is not None and later.model.version == 2
    assert len(MetaStore.load(c.model_path).versions) == 2  # versiones con fecha y métricas guardadas


def test_ruido_no_se_aprueba(tmp_path: Path) -> None:
    rng = random.Random(3)
    d, f = world(150)
    f = [replace(x, price=(103.0 if rng.random() < 0.5 else 97.0)) if x.quantity < 0 else x for x in f]
    r = retrain_meta(d, f, cfg(tmp_path), T0 + timedelta(days=600))
    assert r.model is not None and not r.model.approved
    assert MetaStore.load(tmp_path / "m.json").active is None


def test_sin_fuga_de_futuro(tmp_path: Path) -> None:
    """Operaciones que cierran después de ``now`` no cambian el modelo."""
    d, f = world(150)
    now = T0 + timedelta(days=3 * 120)
    a = retrain_meta(d, f, cfg(tmp_path / "a"), now).model
    d2, f2 = world(150)
    # cambiar el resultado de las operaciones futuras (cerradas tras now) no debe afectar
    f2 = [replace(x, price=x.price + 50) if x.filled_at > now else x for x in f2]
    b = retrain_meta(d2, f2, cfg(tmp_path / "b"), now).model
    assert a is not None and b is not None
    assert a.intercept == b.intercept and dict(a.betas) == dict(b.betas) and a.n_samples == b.n_samples
    assert a.data_end <= now


def test_rollback_fija_la_version(tmp_path: Path) -> None:
    c = cfg(tmp_path)
    d, f = world(150)
    retrain_meta(d, f, c, T0 + timedelta(days=600))
    retrain_meta(d, f, c, T0 + timedelta(days=700))
    store = MetaStore.load(c.model_path)
    assert store.active is not None and store.active.version == 2
    assert store.rollback().version == 1
    store.save()
    store = MetaStore.load(c.model_path)
    assert store.active is not None and store.active.version == 1 and store.pinned
    retrain_meta(d, f, c, T0 + timedelta(days=800), store=store)  # v3 no sustituye a la fijada
    assert store.active.version == 1 and store.last is not None and store.last.version == 3
    store.unpin()
    assert store.active is not None and store.active.version == 3
    with pytest.raises(ValueError):
        store.rollback(99)


def test_filtro_bloquea_con_motivo(tmp_path: Path) -> None:
    c = cfg(tmp_path, threshold=0.5)
    d, f = world(150)
    retrain_meta(d, f, c, T0 + timedelta(days=600))
    flt = MetaFilter(MetaStore.load(c.model_path), c)
    low, high = flt.evaluate(proposal(T0, 0.58)), flt.evaluate(proposal(T0, 0.88))
    assert not low.allowed and "sin entrada" in low.reason and low.version == 1
    assert high.allowed and high.probability is not None and high.probability > 0.5
    assert proposal_features(proposal(T0, 0.6))["edge"] == pytest.approx(0.1)


def test_filtro_apagado_o_sin_modelo(tmp_path: Path) -> None:
    assert MetaFilter.from_config(MetaLabelConfig(enabled=False)) is None
    flt = MetaFilter(MetaStore(tmp_path / "x.json"), cfg(tmp_path))
    dec = flt.evaluate(proposal(T0, 0.6))
    assert dec.allowed and dec.probability is None


def test_config_ejemplo_valida() -> None:
    c = MetaLabelConfig.from_config()
    assert not c.enabled
    with pytest.raises(ValueError):
        MetaLabelConfig.from_dict({"nope": 1})
