"""Revisión independiente de S5: casos adversariales del motor."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from backtest_and_sim.sim_broker import SimBroker
from core.contracts import (
    AssetClass,
    Bar,
    Direction,
    Instrument,
    PortfolioState,
    RiskDecision,
    RiskVerdict,
    StopKind,
    TradeProposal,
)
from engine.clock import GuardedReader
from engine.journal import JsonlJournal, MemoryJournal, Note, read_journal
from engine.runner import Engine, EngineConfig
from tests.helpers_engine import (
    DELAY,
    T0,
    FakeCosts,
    FakeDirector,
    FakeKillSwitch,
    FakeRisk,
    ScriptedStrategy,
    make_bars,
    memory_reader,
    stock,
)

AAA = stock("AAA")


def avail(i: int) -> datetime:
    return T0 + timedelta(days=i) + DELAY


def sim_world(
    bars: list[Bar],
    script: dict[datetime, Direction],
    universe: list[Instrument],
    *,
    stop: float = 0.05,
    broker_stops: bool = False,
    stop_kind: StopKind = StopKind.FIXED,
) -> tuple[Engine, SimBroker, MemoryJournal]:
    """``broker_stops=False``: prueba el respaldo del motor (el stop del broker tiene sus propios tests)."""
    reader = GuardedReader(memory_reader(bars))
    kill = FakeKillSwitch()
    journal = MemoryJournal()
    broker = SimBroker(reader, FakeCosts(), initial_cash=10_000.0, broker_stops=broker_stops)
    engine = Engine(
        reader=reader,
        universe=universe,
        strategies=[ScriptedStrategy("s1", script)],
        director=FakeDirector(reader, stop=stop, stop_kind=stop_kind),
        risk=FakeRisk(kill),
        broker=broker,
        journal=journal,
        kill_switch=kill,
        allocated_capital=10_000.0,
        mode="backtest",
        config=EngineConfig(lookback_bars=20),
    )
    return engine, broker, journal


def test_kill_switch_pulsado_entre_pasos_anula_la_entrada_antes_de_la_apertura() -> None:
    """Entrada enviada al cierre del día 3; kill-switch pulsado 1 min después. La apertura del día 4 es
    posterior al botón: la entrada no debe ejecutarse."""
    bars = make_bars(AAA, [100.0] * 10)
    engine, broker, journal = sim_world(bars, {T0 + timedelta(days=3): Direction.LONG}, [AAA])
    for i in range(0, 4):
        engine.step(avail(i))
    assert AAA in engine.pending
    engine.activate_kill_switch("botón", avail(3) + timedelta(minutes=1))
    engine.step(avail(4))
    assert not journal.fills, f"entrada ejecutada con el kill-switch activo: {journal.fills}"


def test_diario_sigue_legible_tras_un_corte_a_mitad_de_linea(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    j = JsonlJournal(path)
    j.record_note(Note(T0, "uno"), "paper")
    with path.open("a", encoding="utf-8") as fh:
        fh.write('{"type": "note", "mo')  # corte de luz
    j2 = JsonlJournal(path)  # reinicio
    j2.record_note(Note(T0, "dos"), "paper")
    odd = "tres: un titular con\u2028salto raro y otro\x85más"  # ``splitlines`` partía esta línea en tres
    j2.record_note(Note(T0, odd), "paper")
    notes = read_journal(path).notes
    assert [n.message for n in notes] == ["uno", "dos", odd]


def test_stop_por_cierre_con_gap() -> None:
    """Stop 5 %: el día 6 abre −20 % (gap). Salida en la apertura del día 7: la pérdida supera el stop."""
    closes = [100.0] * 6 + [80.0, 79.0, 79.0, 79.0, 79.0]
    bars = make_bars(AAA, closes)
    bars[6] = Bar(AAA, bars[6].timestamp, bars[6].available_at, 80.0, 81.0, 78.0, 80.0, 1000.0)
    engine, broker, journal = sim_world(bars, {T0 + timedelta(days=3): Direction.LONG}, [AAA])
    for i in range(0, 11):
        engine.step(avail(i))
    entry, exit_ = journal.fills
    assert entry.filled_at == T0 + timedelta(days=4) and exit_.filled_at == T0 + timedelta(days=7)
    loss = (exit_.price - entry.price) / entry.price
    assert loss < -0.19  # 4 veces el stop: el tamaño de risk/ suponía −5 %


def test_mecha_que_cruza_el_stop_sin_cierre_no_cierra() -> None:
    closes = [100.0] * 12
    bars = make_bars(AAA, closes)
    bars[6] = Bar(AAA, bars[6].timestamp, bars[6].available_at, 100.0, 101.0, 90.0, 100.0, 1000.0)
    engine, broker, journal = sim_world(bars, {T0 + timedelta(days=3): Direction.LONG}, [AAA])
    for i in range(0, 12):
        engine.step(avail(i))
    assert len(journal.fills) == 1


def test_cripto_24_7_decide_y_ejecuta_en_la_apertura_siguiente() -> None:
    """Cripto diaria: cierre 00:00, publicada 00:02. La apertura de la vela de ejecución (00:00) es 2 min
    ANTERIOR a la decisión: precio = cierre de la vela de la señal."""
    btc = Instrument("BTC/USDT", AssetClass.CRYPTO, "USDT")
    start = T0.replace(hour=0)
    bars = make_bars(btc, [100.0 + i for i in range(12)], start=start, delay=timedelta(minutes=2))
    reader = GuardedReader(memory_reader(bars))
    kill = FakeKillSwitch()
    journal = MemoryJournal()
    broker = SimBroker(reader, FakeCosts(), initial_cash=10_000.0)
    engine = Engine(
        reader=reader,
        universe=[btc],
        strategies=[ScriptedStrategy("s1", {start + timedelta(days=3): Direction.LONG})],
        director=FakeDirector(reader),
        risk=FakeRisk(kill),
        broker=broker,
        journal=journal,
        kill_switch=kill,
        allocated_capital=10_000.0,
        mode="backtest",
        config=EngineConfig(lookback_bars=20),
    )
    for b in bars:
        engine.step(b.available_at)
    assert len(journal.decisions) == 1 and journal.decisions[0].verdict.decision is not RiskDecision.BLOCK
    fill = journal.fills[0]
    assert fill.filled_at == start + timedelta(days=4)
    assert fill.price == bars[4].open  # abre en el cierre del día 3 (≈ precio de la señal)


class _KillOnSecond(FakeRisk):
    """Como ``risk/`` al ver drawdown: activa el kill-switch al evaluar una propuesta de BBB."""

    def evaluate(self, proposal: TradeProposal, state: PortfolioState, price: float, now: datetime) -> RiskVerdict:
        if proposal.instrument.symbol == "BBB":
            self.kill_switch.activate("drawdown", now)
        return super().evaluate(proposal, state, price, now)


def test_kill_switch_activado_por_riesgo_en_un_paso_anula_entradas_ya_enviadas() -> None:
    """AAA (bolsa) envía entrada al cierre; horas después un paso de BBB (otro horario) dispara el kill-switch.
    La entrada de AAA no debe ejecutarse en su apertura siguiente."""
    bbb = stock("BBB")
    a_bars = make_bars(AAA, [100.0] * 10)
    b_bars = make_bars(bbb, [50.0] * 10, start=T0 + timedelta(hours=5))
    reader = GuardedReader(memory_reader(a_bars + b_bars))
    kill = FakeKillSwitch()
    journal = MemoryJournal()
    broker = SimBroker(reader, FakeCosts(), initial_cash=10_000.0)
    script = {T0 + timedelta(days=3): Direction.LONG, T0 + timedelta(days=3, hours=5): Direction.LONG}
    engine = Engine(
        reader=reader,
        universe=[AAA, bbb],
        strategies=[ScriptedStrategy("s1", script)],
        director=FakeDirector(reader),
        risk=_KillOnSecond(kill),
        broker=broker,
        journal=journal,
        kill_switch=kill,
        allocated_capital=10_000.0,
        mode="backtest",
        config=EngineConfig(lookback_bars=20),
    )
    for now in sorted({b.available_at for b in a_bars + b_bars}):
        engine.step(now)
    assert kill.active
    assert not journal.fills, journal.fills


def test_lector_precargado_da_lo_mismo_que_el_point_in_time() -> None:
    from engine.backtest import PreloadedReader

    bars = make_bars(AAA, [100.0 + i for i in range(40)])
    # una vela publicada con mucho retraso: available_at deja de ser creciente
    late = bars[20]
    bars[20] = replace(late, available_at=bars[22].available_at + timedelta(hours=1))
    base = memory_reader(bars)
    end = bars[-1].available_at
    fast = PreloadedReader(base, [AAA], end)
    for b in bars:
        for delta in (timedelta(0), timedelta(minutes=-1), timedelta(hours=5)):
            at = min(b.available_at + delta, end)
            for count in (1, 3, 50):
                assert fast.latest(AAA, as_of=at, count=count) == base.latest(AAA, as_of=at, count=count)


def test_backtest_avisa_de_saltos_que_parecen_splits() -> None:
    from engine.backtest import suspicious_jumps

    closes = [100.0] * 10 + [25.0] * 10  # split 4:1 sin ajustar
    bars = make_bars(AAA, closes)
    found = suspicious_jumps(memory_reader(bars), [AAA], bars[-1].available_at, 0.4)
    assert found == [f"AAA {bars[10].timestamp.date()} (-75%)"]
