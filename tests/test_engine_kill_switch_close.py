"""Decisión #28 con el simulador real (``SimBroker``), ``RiskEngine`` y ``KillSwitch`` reales.

- Salta por drawdown: además de bloquear entradas, el motor cierra TODAS las posiciones con órdenes que pasan por
  ``risk/`` y por el broker.
- Salta por estado inválido (equity NaN): solo bloquea y avisa; NO se manda ninguna orden de cierre.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from backtest_and_sim.sim_broker import SimBroker
from core.contracts import Direction, Instrument, PortfolioState
from engine.clock import GuardedReader
from engine.journal import MemoryJournal
from engine.runner import Engine, EngineConfig
from risk.kill_switch import KillSwitch
from risk.risk_engine import RiskEngine
from tests.helpers_engine import (
    T0,
    FakeCosts,
    FakeDirector,
    ScriptedStrategy,
    make_bars,
    memory_reader,
    step_times,
    stock,
)
from tests.helpers_risk import ZeroCosts, limits

AAA, BBB = stock("AAA"), stock("BBB")
CLOSES_CRASH = [100.0] * 5 + [60.0] * 7  # caída del 40 % en la vela 5
LONG_BOTH = {T0 + timedelta(days=2): Direction.LONG}


def build(closes: dict[Instrument, list[float]]) -> tuple[Engine, SimBroker, KillSwitch, MemoryJournal, list[datetime]]:
    bars = [b for inst, c in closes.items() for b in make_bars(inst, c)]
    reader = GuardedReader(memory_reader(bars))
    kill = KillSwitch()
    broker = SimBroker(
        reader, FakeCosts(), initial_cash=10_000.0, broker_stops=False
    )  # sin stops: se prueba el kill-switch
    journal = MemoryJournal()
    engine = Engine(
        reader=reader,
        universe=list(closes),
        strategies=[ScriptedStrategy("s1", LONG_BOTH)],
        director=FakeDirector(reader, fraction=0.05, stop=0.05),
        risk=RiskEngine(limits(risk_per_trade=0.05, max_exposure_per_asset=0.5), ZeroCosts(), kill),
        broker=broker,
        journal=journal,
        kill_switch=kill,
        allocated_capital=10_000.0,
        mode="backtest",
        config=EngineConfig(lookback_bars=50, enforce_stops=False),
    )
    return engine, broker, kill, journal, step_times(bars)


def held(broker: SimBroker, now: datetime) -> dict[str, float]:
    return {p.instrument.symbol: p.quantity for p in broker.state(now).positions if p.quantity != 0}


def test_drawdown_cierra_todas_las_posiciones_en_el_simulador() -> None:
    engine, broker, kill, journal, times = build({AAA: CLOSES_CRASH, BBB: [50.0] * 12})
    opened = False
    for now in times:
        engine.step(now)
        if not kill.active and len(held(broker, now)) == 2:
            opened = True
    assert opened, "el escenario debe abrir las dos posiciones antes de la caída"
    assert kill.active and kill.closes_positions and "drawdown" in kill.reason
    flats = [r for r in journal.decisions if r.verdict.proposal.direction is Direction.FLAT]
    assert {r.verdict.proposal.instrument for r in flats} == {AAA, BBB}  # también la que no se ha hundido
    assert all("kill-switch" in r.verdict.proposal.reason for r in flats)
    assert held(broker, times[-1]) == {}


def _nan_state(broker: SimBroker, flag: dict[str, bool]) -> None:
    real = broker.state

    def state(now: datetime) -> PortfolioState:
        s = real(now)
        return replace(s, equity=float("nan")) if flag["nan"] else s

    broker.state = state  # type: ignore[method-assign]


def test_estado_invalido_solo_bloquea_y_avisa_sin_cerrar() -> None:
    engine, broker, kill, journal, times = build({AAA: [100.0] * 12, BBB: [50.0] * 12})
    flag = {"nan": False}
    _nan_state(broker, flag)
    for now in times[:6]:
        engine.step(now)
    before = held(broker, times[5])
    assert before, "debe haber posiciones abiertas"
    submitted = len(journal.decisions)
    flag["nan"] = True
    for now in times[6:]:
        engine.step(now)
    flag["nan"] = False
    assert kill.active and kill.invalid_state and not kill.closes_positions
    assert len(journal.decisions) == submitted  # ni cierres ni entradas nuevas
    assert held(broker, times[-1]) == before  # las posiciones siguen abiertas
    assert any("NO se cierran" in n.message for n in journal.notes)
