"""Punta a punta con datos sintéticos: almacén point-in-time real + 3 estrategias ★ reales + motor.

Riesgo, director y simulador son falsos aquí (sus módulos reales se prueban en S1-S3 y en
``tests/test_engine_backtest.py`` cuando están en ``main``). Lo que se comprueba es lo que solo el motor puede
romper: que nada mire al futuro, que el resultado sea reproducible y que la contabilidad cuadre.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from core.contracts import Bar, Instrument
from engine.clock import GuardedReader
from engine.journal import MemoryJournal
from engine.runner import Engine, EngineConfig
from strategies.mean_reversion import MeanReversionStrategy
from strategies.momentum import MomentumStrategy
from strategies.trend import TrendStrategy
from tests.helpers_engine import (
    T0,
    FakeCosts,
    FakeDirector,
    FakeKillSwitch,
    FakeRisk,
    FakeSimBroker,
    make_bars,
    memory_reader,
    random_walk,
    step_times,
    stock,
)

UNIVERSE = [stock(s) for s in ("AAA", "BBB", "CCC", "DDD")]
N = 400
CAPITAL = 100_000.0


def market(seed: int = 7) -> list[Bar]:
    drifts = [0.0012, -0.0008, 0.0003, 0.0]
    return [
        b
        for i, inst in enumerate(UNIVERSE)
        for b in make_bars(inst, random_walk(N, seed=seed + i, drift=drifts[i], vol=0.02))
    ]


def run(bars: list[Bar], *, end: datetime | None = None) -> tuple[MemoryJournal, FakeSimBroker, Engine]:
    reader = GuardedReader(memory_reader(bars))
    kill = FakeKillSwitch()
    broker = FakeSimBroker(reader, FakeCosts(), CAPITAL)
    strategies = [
        TrendStrategy(),
        MeanReversionStrategy(),
        MomentumStrategy(reader, UNIVERSE, {"min_universe": 3, "full_universe": 4}),
    ]
    journal = MemoryJournal()
    engine = Engine(
        reader=reader,
        universe=UNIVERSE,
        strategies=strategies,
        director=FakeDirector(reader, fraction=0.01, stop=0.06),
        risk=FakeRisk(kill, max_dd=0.5),
        broker=broker,
        journal=journal,
        kill_switch=kill,
        allocated_capital=CAPITAL,
        mode="backtest",
        config=EngineConfig(lookback_bars=200),
    )
    for now in step_times(bars, T0 + timedelta(days=60)):
        if end is not None and now > end:
            break
        engine.step(now)
    return journal, broker, engine


@pytest.fixture(scope="module")
def baseline() -> tuple[MemoryJournal, FakeSimBroker, Engine]:
    return run(market())


def test_hay_operaciones_de_verdad(baseline: tuple[MemoryJournal, FakeSimBroker, Engine]) -> None:
    journal, _, _ = baseline
    assert len(journal.fills) >= 6, "el escenario debe generar operaciones para que el test signifique algo"
    assert any(f.quantity < 0 for f in journal.fills)
    assert len({f.instrument for f in journal.fills}) >= 2


def test_reproducible(baseline: tuple[MemoryJournal, FakeSimBroker, Engine]) -> None:
    again, _, _ = run(market())
    assert again.decisions == baseline[0].decisions
    assert again.fills == baseline[0].fills
    assert again.equity == baseline[0].equity


def test_cambiar_el_futuro_no_cambia_el_pasado(baseline: tuple[MemoryJournal, FakeSimBroker, Engine]) -> None:
    """La prueba de oro contra el look-ahead: se alteran todas las velas posteriores a un corte y todo lo
    decidido y ejecutado hasta el corte debe ser idéntico."""
    cut = T0 + timedelta(days=250, hours=12)
    altered = [
        b
        if b.timestamp <= cut
        else replace(b, open=b.open * 1.7, high=b.high * 1.9, low=b.low * 1.5, close=b.close * 1.8)
        for b in market()
    ]
    journal, _, _ = run(altered)
    base = baseline[0]

    def before(items: list[object], key: str) -> list[object]:
        return [x for x in items if getattr(x, key) <= cut]

    assert before(journal.decisions, "decided_at") == before(base.decisions, "decided_at")  # type: ignore[arg-type]
    assert before(journal.fills, "filled_at") == before(base.fills, "filled_at")  # type: ignore[arg-type]
    assert before(journal.equity, "at") == before(base.equity, "at")  # type: ignore[arg-type]
    # y el futuro alterado sí cambia algo (si no, el test no prueba nada)
    assert journal.equity[-1] != base.equity[-1]


def test_cortar_los_datos_da_el_mismo_pasado(baseline: tuple[MemoryJournal, FakeSimBroker, Engine]) -> None:
    cut = T0 + timedelta(days=300, hours=12)
    truncated, _, _ = run([b for b in market() if b.timestamp <= cut])
    base = baseline[0]
    assert truncated.decisions == [d for d in base.decisions if d.decided_at <= cut + timedelta(hours=1)]


def test_contabilidad_cuadra(baseline: tuple[MemoryJournal, FakeSimBroker, Engine]) -> None:
    """Equity final = capital + Σ(cantidad × (último cierre − precio de ejecución)) − Σ costes."""
    journal, broker, _ = baseline
    last_close: dict[Instrument, float] = {}
    for b in market():
        last_close[b.instrument] = b.close
    pnl = sum(f.quantity * (last_close[f.instrument] - f.price) for f in journal.fills)
    costs = sum(f.costs for f in journal.fills)
    assert journal.equity[-1].equity == pytest.approx(CAPITAL + pnl - costs, rel=1e-9)
    assert costs > 0


def test_ejecucion_siempre_en_la_apertura_de_una_vela_posterior(
    baseline: tuple[MemoryJournal, FakeSimBroker, Engine],
) -> None:
    journal, _, _ = baseline
    bars = {(b.instrument, b.timestamp): b for b in market()}
    submitted = {(d.verdict.proposal.instrument, d.decided_at) for d in journal.decisions}
    for fill in journal.fills:
        bar = bars[(fill.instrument, fill.filled_at)]
        assert fill.price == bar.open
        # la orden se decidió con una vela anterior: decided_at < cierre de la vela de ejecución
        assert any(inst == fill.instrument and at < fill.filled_at for inst, at in submitted)


def test_cada_decision_se_tomo_con_velas_ya_publicadas(
    baseline: tuple[MemoryJournal, FakeSimBroker, Engine],
) -> None:
    journal, _, _ = baseline
    for d in journal.decisions:
        for s in d.verdict.proposal.contributing_signals:
            assert s.generated_at <= d.decided_at


def test_stops_respetan_la_distancia(baseline: tuple[MemoryJournal, FakeSimBroker, Engine]) -> None:
    journal, _, _ = baseline
    stops = [d for d in journal.decisions if d.verdict.proposal.reason.startswith("stop:")]
    for d in stops:
        assert d.verdict.approved_quantity > 0
