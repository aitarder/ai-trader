"""Tests del motor (engine/runner.py) con objetos falsos para riesgo, director y simulador."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.contracts import Bar, Direction, Fill, Instrument, LookAheadError, PortfolioState, RiskDecision, RiskVerdict
from engine.clock import GuardedReader
from engine.journal import MemoryJournal, read_journal
from engine.runner import Engine, EngineConfig
from engine.state import load_state
from strategies.base_strategy import BaseStrategy
from tests.helpers_engine import (
    DELAY,
    T0,
    FakeCosts,
    FakeDirector,
    FakeKillSwitch,
    FakeRisk,
    FakeSimBroker,
    PeekingStrategy,
    ScriptedStrategy,
    make_bars,
    memory_reader,
    step_times,
    stock,
)

AAA = stock("AAA")
BBB = stock("BBB")


def day(i: int) -> datetime:
    """Cierre de la vela i."""
    return T0 + timedelta(days=i)


def avail(i: int) -> datetime:
    """Momento en que se conoce la vela i."""
    return day(i) + DELAY


class World:
    """Motor completo con falsos; ``closes`` por activo."""

    def __init__(
        self,
        closes: dict[Instrument, list[float]],
        scripts: dict[datetime, Direction] | None = None,
        *,
        strategies: Sequence[BaseStrategy] | None = None,
        config: EngineConfig | None = None,
        capital: float = 10_000.0,
        fraction: float = 0.005,
        stop: float = 0.05,
        kill_switch: FakeKillSwitch | None = None,
    ) -> None:
        self.bars: list[Bar] = [b for inst, cl in closes.items() for b in make_bars(inst, cl)]
        self.reader = GuardedReader(memory_reader(self.bars))
        self.kill = kill_switch or FakeKillSwitch()
        self.broker = FakeSimBroker(self.reader, FakeCosts(), capital)
        self.director = FakeDirector(self.reader, fraction=fraction, stop=stop)
        self.risk = FakeRisk(self.kill)
        self.journal = MemoryJournal()
        self.strategies = strategies or [ScriptedStrategy("s1", scripts or {})]
        self.engine = Engine(
            reader=self.reader,
            universe=list(closes),
            strategies=self.strategies,
            director=self.director,
            risk=self.risk,
            broker=self.broker,
            journal=self.journal,
            kill_switch=self.kill,
            allocated_capital=capital,
            mode="backtest",
            config=config or EngineConfig(lookback_bars=50),
        )

    def run(self, start: datetime | None = None, end: datetime | None = None) -> None:
        for now in step_times(self.bars, start):
            if end is not None and now > end:
                break
            self.engine.step(now)


def test_compra_se_ejecuta_en_la_apertura_siguiente_y_guarda_stop() -> None:
    closes = [100.0] * 10
    w = World({AAA: closes}, {day(3): Direction.LONG})
    w.run()
    assert len(w.journal.decisions) == 1
    record = w.journal.decisions[0]
    assert record.decided_at == avail(3)
    assert record.verdict.decision is RiskDecision.APPROVE
    # 10 000 × 0,5 % / (100 × 5 %) = 10 acciones
    assert record.verdict.approved_quantity == 10
    assert len(w.journal.fills) == 1
    fill = w.journal.fills[0]
    entry_bar = make_bars(AAA, closes)[4]
    assert fill.filled_at == day(4) and fill.price == entry_bar.open and fill.quantity == 10
    assert w.engine.stops[AAA].direction is Direction.LONG
    assert w.engine.stops[AAA].stop_distance == 0.05
    assert not w.engine.pending


def test_orden_del_paso_fills_configure_state() -> None:
    calls: list[str] = []
    w = World({AAA: [100.0] * 5})
    broker = w.broker
    orig_fills, orig_conf, orig_state = broker.fills, broker.configure, broker.state

    def fills(now: datetime) -> list[Fill]:
        calls.append("fills")
        return orig_fills(now)

    def configure(*, allocated_capital: float, kill_switch_active: bool) -> None:
        calls.append(f"configure:{allocated_capital:g}:{kill_switch_active}")
        orig_conf(allocated_capital=allocated_capital, kill_switch_active=kill_switch_active)

    def state(now: datetime) -> PortfolioState:
        calls.append("state")
        return orig_state(now)

    broker.fills, broker.configure, broker.state = fills, configure, state  # type: ignore[method-assign]
    w.kill.activate("prueba", avail(0))
    w.engine.step(avail(0))
    assert calls == ["fills", "configure:10000:True", "state"]


def test_una_vela_una_decision_y_sin_duplicados_con_orden_pendiente() -> None:
    w = World({AAA: [100.0] * 6}, {day(i): Direction.LONG for i in range(6)})
    w.engine.step(avail(2))
    w.engine.step(avail(2) + timedelta(minutes=30))  # misma vela: no se decide otra vez
    assert len(w.journal.decisions) == 1
    assert len(w.broker.submitted) == 1
    w.engine.step(avail(3))  # se ejecuta la compra; con posición, el director no amplía
    assert len(w.journal.fills) == 1
    assert len(w.broker.submitted) == 1


def test_pendiente_bloquea_nuevas_ordenes_del_mismo_activo() -> None:
    w = World({AAA: [100.0] * 6}, {day(i): Direction.LONG for i in range(6)})
    w.engine.step(avail(2))
    w.broker.pending.clear()  # el broker "pierde" la orden: nunca llega el fill
    w.engine.step(avail(3))
    w.engine.step(avail(4))
    assert len(w.broker.submitted) == 1  # el motor no reenvía mientras la cree pendiente
    assert AAA in w.engine.pending


def test_orden_pendiente_lenta_se_avisa_una_vez_y_no_se_olvida() -> None:
    cfg = EngineConfig(lookback_bars=50, pending_order_timeout=timedelta(hours=30))
    w = World({AAA: [100.0] * 8}, {day(i): Direction.LONG for i in range(8)}, config=cfg)
    w.engine.step(avail(2))
    w.broker.pending.clear()
    for i in range(3, 8):
        w.engine.step(avail(i))
    assert AAA in w.engine.pending
    assert sum("sigue sin ejecutarse" in n.message for n in w.journal.notes) == 1
    assert len(w.broker.submitted) == 1  # nunca se duplica


def test_kill_switch_anula_entradas_pendientes() -> None:
    w = World({AAA: [100.0] * 8}, {day(2): Direction.LONG})
    w.engine.step(avail(2))
    assert AAA in w.engine.pending
    w.engine.activate_kill_switch("manual", avail(2))
    w.broker.pending.clear()  # el broker real (S3) anula las entradas en configure(kill_switch_active=True)
    w.engine.step(avail(3))
    assert not w.engine.pending
    assert any("anulada por el kill-switch" in n.message for n in w.journal.notes)


def test_ejecucion_sin_orden_del_motor_se_anota() -> None:
    w = World({AAA: [100.0] * 6})
    w.engine.step(avail(1))
    verdict = World({AAA: [100.0] * 6}, {day(1): Direction.LONG})
    verdict.engine.step(avail(1))
    w.broker.pending.append((verdict.journal.decisions[0].verdict, avail(1)))  # orden "manual"
    w.engine.step(avail(2))
    assert any("sin orden pendiente" in n.message for n in w.journal.notes)


def test_exposicion_proyectada_con_dos_compras_en_el_mismo_paso() -> None:
    # Cada compra pediría 10 000 × 10 % / (100 × 1 %) = 1 000 acciones = 100 000 > capital: el riesgo falso
    # recorta a la exposición libre. Sin proyección, la segunda vería la cuenta vacía y también compraría 100.
    w = World({AAA: [100.0] * 5, BBB: [100.0] * 5}, {day(2): Direction.LONG}, fraction=0.1, stop=0.01)
    w.engine.step(avail(2))
    qty = [r.verdict.approved_quantity for r in w.journal.decisions]
    decisions = [r.verdict.decision for r in w.journal.decisions]
    assert qty == [100.0, 0.0] and decisions == [RiskDecision.REDUCE, RiskDecision.BLOCK]
    seen_by_bbb = w.risk.calls[1][1]
    assert seen_by_bbb.positions[0].instrument == AAA and seen_by_bbb.positions[0].quantity == 100
    first_costs = w.journal.decisions[0].verdict.estimated_costs
    assert first_costs > 0
    # el cash proyectado descuenta también los costes estimados de la compra pendiente
    assert seen_by_bbb.cash == pytest.approx(-first_costs) and seen_by_bbb.equity == pytest.approx(10_000.0)


def test_stop_por_cierre_cierra_en_la_apertura_siguiente() -> None:
    closes = [100.0] * 5 + [99.0, 97.0, 94.0, 93.0, 93.0]
    w = World({AAA: closes}, {day(2): Direction.LONG})
    w.run()
    entry = w.journal.fills[0]
    level = entry.price * 0.95
    stop_day = next(i for i, c in enumerate(closes) if i > 3 and c <= level)
    flat = [r for r in w.journal.decisions if r.verdict.proposal.direction is Direction.FLAT]
    assert len(flat) == 1 and flat[0].decided_at == avail(stop_day)
    assert flat[0].verdict.proposal.reason.startswith("stop:")
    exit_fill = w.journal.fills[1]
    assert exit_fill.quantity == -entry.quantity and exit_fill.filled_at == day(stop_day + 1)
    assert not w.engine.stops and not w.broker.qty


def test_stops_desactivados_no_cierran() -> None:
    closes = [100.0] * 5 + [80.0] * 5
    cfg = EngineConfig(lookback_bars=50, enforce_stops=False)
    w = World({AAA: closes}, {day(2): Direction.LONG}, config=cfg)
    w.run()
    assert len(w.journal.fills) == 1


def test_estrategia_que_mira_al_futuro_da_error() -> None:
    bars = make_bars(AAA, [100.0] * 5)
    reader = GuardedReader(memory_reader(bars))
    w = World({AAA: [100.0] * 5}, strategies=[PeekingStrategy(reader)])
    w.engine.reader = reader
    with pytest.raises(LookAheadError):
        w.engine.step(avail(2))


def test_lector_vigilado_rechaza_lecturas_futuras_y_reloj_hacia_atras() -> None:
    reader = GuardedReader(memory_reader(make_bars(AAA, [100.0] * 5)))
    with pytest.raises(LookAheadError):
        reader.latest(AAA, as_of=avail(1), count=1)  # sin reloj
    reader.set_now(avail(2))
    assert reader.latest(AAA, as_of=avail(2), count=10)[-1].timestamp == day(2)
    with pytest.raises(LookAheadError):
        reader.latest(AAA, as_of=avail(3), count=1)
    with pytest.raises(ValueError):
        reader.set_now(avail(1))


def test_lector_defectuoso_que_devuelve_el_futuro_se_detecta() -> None:
    bars = make_bars(AAA, [100.0] * 5)

    class Leaky:
        def latest(self, instrument: Instrument, *, as_of: datetime, count: int) -> list[Bar]:
            return bars[-count:]

    reader = GuardedReader(Leaky())
    reader.set_now(avail(1))
    with pytest.raises(LookAheadError):
        reader.latest(AAA, as_of=avail(1), count=5)


def test_motor_rechaza_reloj_hacia_atras() -> None:
    w = World({AAA: [100.0] * 5})
    w.engine.step(avail(3))
    with pytest.raises(ValueError):
        w.engine.step(avail(2))


def test_kill_switch_bloquea_entradas_pero_no_cierres() -> None:
    closes = [100.0] * 10
    script = {day(2): Direction.LONG, day(6): Direction.SHORT}
    w = World({AAA: closes}, script)
    w.run(end=avail(4))
    w.engine.activate_kill_switch("prueba manual", avail(4))
    w.run(start=avail(5))
    decisions = [(r.verdict.proposal.direction, r.verdict.decision) for r in w.journal.decisions]
    # Decisión #28: el kill-switch cierra la posición (FLAT aprobado); el SHORT posterior se bloquea.
    assert decisions == [
        (Direction.LONG, RiskDecision.APPROVE),
        (Direction.FLAT, RiskDecision.APPROVE),
        (Direction.SHORT, RiskDecision.BLOCK),
    ]
    assert "kill-switch" in w.journal.decisions[1].verdict.proposal.reason
    assert AAA not in w.broker.qty
    assert any("kill-switch activado" in n.message for n in w.journal.notes)


def test_lookback_menor_que_la_historia_minima() -> None:
    with pytest.raises(ValueError, match="historia mínima"):
        World({AAA: [100.0] * 5}, strategies=[ScriptedStrategy("s1", {}, min_history=60)])


def test_universo_y_modo_validados() -> None:
    w = World({AAA: [100.0] * 5})
    kwargs = dict(
        reader=w.reader,
        strategies=w.strategies,
        director=w.director,
        risk=w.risk,
        broker=w.broker,
        journal=w.journal,
        kill_switch=w.kill,
        allocated_capital=1.0,
    )
    with pytest.raises(ValueError):
        Engine(universe=[], mode="backtest", **kwargs)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Engine(universe=[AAA, AAA], mode="backtest", **kwargs)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        Engine(universe=[AAA], mode="real", **kwargs)  # type: ignore[arg-type]


def test_el_motor_detecta_un_broker_que_no_aplica_el_capital() -> None:
    w = World({AAA: [100.0] * 5})
    w.broker.configure = lambda **_: None  # type: ignore[method-assign]
    w.engine.set_allocated_capital(5_000.0, avail(0))
    with pytest.raises(RuntimeError, match="capital asignado"):
        w.engine.step(avail(1))


def test_capital_asignado_se_aplica_y_cambia_el_tamano() -> None:
    w = World({AAA: [100.0] * 6}, {day(3): Direction.LONG})
    w.engine.step(avail(2))
    w.engine.set_allocated_capital(20_000.0, avail(2))
    w.engine.step(avail(3))
    assert w.broker.allocated == 20_000.0
    assert w.journal.decisions[0].verdict.approved_quantity == 20  # 20 000 × 0,5 % / 5
    assert any("capital asignado" in n.message for n in w.journal.notes)


def test_posicion_sin_stop_conocido_se_avisa_una_vez() -> None:
    w = World({AAA: [100.0] * 6})
    w.broker.qty[AAA], w.broker.avg[AAA] = 5.0, 100.0  # posición reconciliada que no abrió el motor
    w.run()
    assert sum("sin stop conocido" in n.message for n in w.journal.notes) == 1


def test_estado_persistente_entre_reinicios(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    cfg = EngineConfig(lookback_bars=50, state_path=path)
    closes = [100.0] * 10
    script = {day(2): Direction.LONG}
    w = World({AAA: closes}, script, config=cfg)
    w.run(end=avail(4))
    w.engine.activate_kill_switch("drawdown de prueba", avail(4))
    w.engine.set_allocated_capital(12_345.0, avail(4))
    saved = load_state(path)
    assert saved is not None and saved.kill_switch["active"] and AAA in saved.stops
    assert saved.last_seen[AAA] == day(4)

    # "Reinicio": motor nuevo con un kill-switch nuevo (inactivo) y el mismo broker/lector.
    kill2 = FakeKillSwitch()
    engine2 = Engine(
        reader=w.reader,
        universe=[AAA],
        strategies=w.strategies,
        director=w.director,
        risk=FakeRisk(kill2),
        broker=w.broker,
        journal=w.journal,
        kill_switch=kill2,
        allocated_capital=10_000.0,
        mode="paper",
        config=cfg,
    )
    assert kill2.active and kill2.reason == "drawdown de prueba"
    assert engine2.allocated_capital == 12_345.0
    assert engine2.stops[AAA].stop_distance == 0.05
    n = len(w.journal.decisions)
    engine2.step(avail(4) + timedelta(minutes=5))  # misma vela: ninguna decisión de estrategia nueva...
    assert len(w.journal.decisions) == n + 1  # ...solo el cierre por kill-switch de la posición abierta (#28)
    assert w.journal.decisions[-1].verdict.proposal.direction is Direction.FLAT
    with pytest.raises(ValueError):
        engine2.step(avail(3))
    engine2.deactivate_kill_switch(avail(5), "sebas")
    assert not kill2.active and not load_state(path).kill_switch["active"]
    with pytest.raises(ValueError):
        engine2.deactivate_kill_switch(avail(5), " ")


def test_diario_jsonl_ida_y_vuelta(tmp_path: Path) -> None:
    from engine.journal import JsonlJournal

    closes = [100.0] * 5 + [99.0, 97.0, 94.0, 93.0, 93.0]
    w = World({AAA: closes}, {day(2): Direction.LONG})
    disk = JsonlJournal(tmp_path / "j.jsonl")
    w.engine.journal = disk
    w.run()
    back = read_journal(tmp_path / "j.jsonl")
    assert len(back.decisions) == 2 and len(back.fills) == 2
    assert back.decisions[0].verdict.proposal.contributing_signals[0].strategy_id == "s1"
    assert back.equity[-1].equity == pytest.approx(w.broker.state(avail(9)).equity)
    # Una última línea cortada (corte de luz) se ignora; una del medio no.
    with (tmp_path / "j.jsonl").open("a", encoding="utf-8") as fh:
        fh.write('{"type": "fill", "instr')
    assert len(read_journal(tmp_path / "j.jsonl").fills) == 2
    lines = (tmp_path / "j.jsonl").read_text(encoding="utf-8").splitlines()
    (tmp_path / "bad.jsonl").write_text("\n".join([lines[0], "{roto", *lines[1:-1]]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError):
        read_journal(tmp_path / "bad.jsonl")


def test_veredicto_de_otra_propuesta_da_error() -> None:
    w = World({AAA: [100.0] * 5}, {day(2): Direction.LONG})
    other = World({BBB: [100.0] * 5}, {day(2): Direction.LONG})
    other.engine.step(avail(2))
    foreign: RiskVerdict = other.journal.decisions[0].verdict
    w.risk.evaluate = lambda *a, **k: foreign  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="otra propuesta"):
        w.engine.step(avail(2))


def test_vela_publicada_demasiado_tarde_no_se_decide() -> None:
    closes = [100.0] * 6
    bars = make_bars(AAA, closes)
    late = bars[3]
    bars[3] = Bar(
        AAA,
        late.timestamp,
        late.timestamp + timedelta(hours=30),
        late.open,
        late.high,
        late.low,
        late.close,
        late.volume,
    )
    w = World({AAA: closes}, {day(3): Direction.LONG})
    reader = GuardedReader(memory_reader(bars[:4]))
    w.engine.reader = reader
    w.engine.other_readers = (w.reader,)  # el broker falso sigue con el lector original
    w.engine.step(day(3) + timedelta(hours=30))
    assert not w.journal.decisions
    assert any("demasiado tarde" in n.message for n in w.journal.notes)


def test_error_del_broker_queda_en_el_diario_y_se_relanza() -> None:
    class BrokerConnectionError(RuntimeError):
        pass

    w = World({AAA: [100.0] * 5})

    def boom(now: datetime) -> PortfolioState:
        raise BrokerConnectionError("sin conexión")

    w.broker.state = boom  # type: ignore[method-assign]
    with pytest.raises(BrokerConnectionError):
        w.engine.step(avail(1))
    assert any("BrokerConnectionError: sin conexión" in n.message for n in w.journal.notes)


def test_orden_que_el_broker_ya_no_tiene_se_suelta_y_se_vuelve_a_decidir() -> None:
    class Reporting(FakeSimBroker):
        def pending_instruments(self) -> frozenset[Instrument]:
            return frozenset(v.proposal.instrument for v, _ in self.pending)

    w = World({AAA: [100.0] * 8}, {day(i): Direction.LONG for i in range(8)})
    broker = Reporting(w.reader, FakeCosts(), 10_000.0)
    w.engine.broker = broker
    w.engine.step(avail(2))
    broker.pending.clear()  # el broker cancela la orden: nunca habrá Fill
    w.engine.step(avail(3))
    assert any("cancelada o rechazada" in n.message for n in w.journal.notes)
    assert len(broker.submitted) == 2  # se vuelve a decidir con la vela 3
    w.engine.step(avail(4))
    assert len(w.journal.fills) == 1 and AAA in w.engine.stops


def test_entrada_rechazada_el_mismo_dia_devuelve_su_hueco_del_presupuesto() -> None:
    """16-12: las órdenes rechazadas por IBKR gastaban el presupuesto diario y el motor ya no entraba en nada."""

    class Reporting(FakeSimBroker):
        def pending_instruments(self) -> frozenset[Instrument]:
            return frozenset(v.proposal.instrument for v, _ in self.pending)

    w = World({AAA: [100.0] * 8}, {day(i): Direction.LONG for i in range(8)})
    broker = Reporting(w.reader, FakeCosts(), 10_000.0)
    w.engine.broker = broker
    released: list[Instrument] = []
    w.director.release_entry = lambda instrument, now: released.append(instrument)  # type: ignore[attr-defined]
    w.engine.step(avail(2))
    broker.pending.clear()  # IBKR la rechaza
    w.engine.step(avail(2) + timedelta(minutes=30))  # mismo día
    assert released == [AAA]
    assert any("se devuelve su hueco" in n.message for n in w.journal.notes)


def test_entrada_rechazada_otro_dia_no_toca_el_presupuesto_de_hoy() -> None:
    class Reporting(FakeSimBroker):
        def pending_instruments(self) -> frozenset[Instrument]:
            return frozenset(v.proposal.instrument for v, _ in self.pending)

    w = World({AAA: [100.0] * 8}, {day(i): Direction.LONG for i in range(8)})
    broker = Reporting(w.reader, FakeCosts(), 10_000.0)
    w.engine.broker = broker
    released: list[Instrument] = []
    w.director.release_entry = lambda instrument, now: released.append(instrument)  # type: ignore[attr-defined]
    w.engine.step(avail(2))
    broker.pending.clear()
    w.engine.step(avail(3))
    assert released == []


def test_los_costes_de_las_ordenes_pendientes_se_guardan() -> None:
    from engine.state import EngineState, PendingOrder

    order = PendingOrder(day(1), Direction.LONG, 10, 100.0, 0.02, costs=3.5)
    state = EngineState(allocated_capital=1_000, pending={AAA: order})
    data = state.to_dict()
    assert EngineState.from_dict(data).pending[AAA].costs == 3.5
    del data["pending"][0]["costs"]  # estado guardado por una versión anterior
    assert EngineState.from_dict(data).pending[AAA].costs == 0.0


def test_orden_guardada_antes_de_enviarla_sobrevive_a_un_corte(tmp_path: Path) -> None:
    """Corte justo después de ``broker.submit``: al reiniciar, la ejecución es de una orden del motor (con stop),
    no una "orden manual" sin stop, y la misma vela no vuelve a generar otra orden."""
    path = tmp_path / "state.json"
    cfg = EngineConfig(lookback_bars=50, state_path=path)
    w = World({AAA: [100.0] * 8}, {day(2): Direction.LONG}, config=cfg)
    w.engine.step(avail(1))
    real_submit = w.broker.submit

    def submit_then_crash(verdict: RiskVerdict, now: datetime) -> None:
        real_submit(verdict, now)
        raise KeyboardInterrupt("corte de luz justo después de enviar")

    w.broker.submit = submit_then_crash  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        w.engine.step(avail(2))
    w.broker.submit = real_submit  # type: ignore[method-assign]
    assert len(w.broker.submitted) == 1

    kill2 = FakeKillSwitch()
    engine2 = Engine(
        reader=w.reader,
        universe=[AAA],
        strategies=w.strategies,
        director=w.director,
        risk=FakeRisk(kill2),
        broker=w.broker,
        journal=w.journal,
        kill_switch=kill2,
        allocated_capital=10_000.0,
        mode="paper",
        config=cfg,
    )
    assert AAA in engine2.pending
    engine2.step(avail(2) + timedelta(minutes=5))  # misma vela tras el reinicio: no se reenvía
    assert len(w.broker.submitted) == 1
    engine2.step(avail(3))  # se ejecuta la orden enviada antes del corte
    assert AAA in engine2.stops
    assert not any("orden manual" in n.message for n in w.journal.notes)


def test_envio_que_falla_antes_de_llegar_al_broker_no_bloquea_el_activo_tras_reiniciar(tmp_path: Path) -> None:
    """Revisión adversarial: la pendiente ya está en disco pero ``submit`` falla sin llegar al broker (conexión
    caída). Tras reiniciar, el broker no la tiene viva: el motor la suelta y vuelve a decidir con la vela
    siguiente (no se queda bloqueado esperando un ``Fill`` que nunca llegará)."""

    class Reporting(FakeSimBroker):
        def pending_instruments(self) -> frozenset[Instrument]:
            return frozenset(v.proposal.instrument for v, _ in self.pending)

    path = tmp_path / "state.json"
    cfg = EngineConfig(lookback_bars=50, state_path=path)
    w = World({AAA: [100.0] * 8}, {day(i): Direction.LONG for i in range(2, 8)}, config=cfg)
    broker = Reporting(w.reader, FakeCosts(), 10_000.0)
    w.engine.broker = broker

    def submit_fails(verdict: RiskVerdict, now: datetime) -> None:
        raise ConnectionError("TWS caído antes de enviar")

    broker.submit = submit_fails  # type: ignore[method-assign]
    with pytest.raises(ConnectionError):
        w.engine.step(avail(2))
    saved = load_state(path)
    assert saved is not None and AAA in saved.pending
    del broker.submit  # vuelve el submit real (el de la clase)

    kill2 = FakeKillSwitch()
    engine2 = Engine(
        reader=w.reader,
        universe=[AAA],
        strategies=w.strategies,
        director=w.director,
        risk=FakeRisk(kill2),
        broker=broker,
        journal=w.journal,
        kill_switch=kill2,
        allocated_capital=10_000.0,
        mode="paper",
        config=cfg,
    )
    engine2.step(avail(3))
    assert any("cancelada o rechazada" in n.message for n in w.journal.notes)
    assert len(broker.submitted) == 1  # se decide de nuevo con la vela 3 y esta vez llega al broker
    engine2.step(avail(4))
    assert len(w.journal.fills) == 1 and AAA in engine2.stops
    assert not any("orden manual" in n.message for n in w.journal.notes)


class _RiskWithStateCheck(FakeRisk):
    """FakeRisk que, como ``RiskEngine``, revisa el drawdown en cada paso (``check_state``)."""

    def check_state(self, state: PortfolioState, now: datetime) -> None:
        if state.drawdown >= self.max_dd - 1e-9:
            self.kill_switch.activate("drawdown", now)


def test_kill_switch_por_drawdown_salta_aunque_no_haya_propuestas() -> None:
    """Con el drawdown en el máximo y ninguna señal nueva, el kill-switch se activa igual (y queda en el diario)."""
    closes = [100.0] * 4 + [100.0, 60.0, 60.0, 60.0]
    w = World({AAA: closes}, {day(2): Direction.LONG}, config=EngineConfig(lookback_bars=50, enforce_stops=False))
    w.risk = _RiskWithStateCheck(w.kill)
    w.engine.risk = w.risk
    w.director.fraction = 0.05  # posición grande: la caída del 40 % deja la cuenta muy por debajo del pico
    w.run()
    # la entrada y el cierre por kill-switch (#28); ninguna otra propuesta pasa por risk/ tras la caída
    assert [r.verdict.proposal.direction for r in w.journal.decisions] == [Direction.LONG, Direction.FLAT]
    assert w.kill.active
    assert any("kill-switch activado" in n.message for n in w.journal.notes)


def test_kill_switch_por_drawdown_con_risk_engine_real_se_guarda_y_sobrevive_al_reinicio(tmp_path: Path) -> None:
    """Revisión adversarial con ``RiskEngine`` y ``KillSwitch`` reales: la caída activa el kill-switch en el mismo
    paso en que se ve (sin propuestas), el broker lo recibe en el acto y queda guardado en disco para el reinicio."""
    from risk.kill_switch import KillSwitch
    from risk.risk_engine import RiskEngine
    from tests.helpers_risk import ZeroCosts, limits

    path = tmp_path / "state.json"
    cfg = EngineConfig(lookback_bars=50, enforce_stops=False, state_path=path)
    kill = KillSwitch()
    closes = [100.0] * 4 + [100.0, 60.0, 60.0, 60.0]
    w = World({AAA: closes}, {day(2): Direction.LONG}, config=cfg, fraction=0.05)
    w.engine.kill_switch = kill
    w.engine.risk = RiskEngine(limits(risk_per_trade=0.05, max_exposure_per_asset=1.0), ZeroCosts(), kill)
    w.engine.step(avail(2))
    w.engine.step(avail(3))  # compra ejecutada
    assert w.broker.qty.get(AAA, 0) > 0 and not kill.active
    w.engine.step(avail(4))
    w.engine.step(avail(5))  # el cierre de 60 se conoce aquí: drawdown ≈ 40 % sin ninguna propuesta
    assert kill.active and "drawdown" in kill.reason
    assert w.broker.kill  # el broker lo sabe ya en este paso, no en el siguiente configure
    assert [r.verdict.proposal.direction for r in w.journal.decisions] == [Direction.LONG, Direction.FLAT]
    saved = load_state(path)
    assert saved is not None and saved.kill_switch["active"]
    kill2 = KillSwitch()
    Engine(
        reader=w.reader,
        universe=[AAA],
        strategies=w.strategies,
        director=w.director,
        risk=RiskEngine(limits(risk_per_trade=0.05, max_exposure_per_asset=1.0), ZeroCosts(), kill2),
        broker=w.broker,
        journal=w.journal,
        kill_switch=kill2,
        allocated_capital=10_000.0,
        mode="paper",
        config=cfg,
    )
    assert kill2.active  # solo lo quita una persona


def test_estado_con_equity_nan_para_el_motor_en_vez_de_esconder_el_drawdown() -> None:
    """Revisión adversarial: ``max(0, nan)`` = 0, así que una equity NaN daría drawdown 0 y el kill-switch nunca
    saltaría. El motor activa el kill-switch por estado inválido (bloquea y avisa, NO cierra: decisión #28)."""
    w = World({AAA: [100.0] * 5})
    orig_state = w.broker.state

    def nan_state(now: datetime) -> PortfolioState:
        return replace(orig_state(now), equity=float("nan"))

    w.broker.state = nan_state  # type: ignore[method-assign]
    w.engine.step(avail(1))
    assert w.kill.active and w.kill.invalid_state
    assert any("no finito" in n.message for n in w.journal.notes)


def _nan_after_entry(w: World) -> None:
    orig_state = w.broker.state
    w.nan = False  # type: ignore[attr-defined]

    def state(now: datetime) -> PortfolioState:
        s = orig_state(now)
        return replace(s, equity=float("nan")) if w.nan else s  # type: ignore[attr-defined]

    w.broker.state = state  # type: ignore[method-assign]


def test_kill_switch_por_drawdown_cierra_todas_las_posiciones_por_el_broker() -> None:
    """#28: con ``RiskEngine`` real, al saltar por drawdown se envían FLAT al broker y la cuenta queda sin posición."""
    from risk.kill_switch import KillSwitch
    from risk.risk_engine import RiskEngine
    from tests.helpers_risk import ZeroCosts, limits

    kill = KillSwitch()
    closes = [100.0] * 4 + [100.0, 60.0, 60.0, 60.0, 60.0, 60.0]
    w = World(
        {AAA: closes, BBB: [50.0] * 10},
        {day(2): Direction.LONG},
        config=EngineConfig(lookback_bars=50, enforce_stops=False),
        fraction=0.05,
    )
    w.engine.kill_switch = kill
    w.engine.risk = RiskEngine(limits(risk_per_trade=0.05, max_exposure_per_asset=1.0), ZeroCosts(), kill)
    w.run()
    assert kill.active and kill.closes_positions
    flats = [s for s, _ in w.broker.submitted if s.proposal.direction is Direction.FLAT]
    assert flats and all("kill-switch" in v.proposal.reason for v in flats)
    assert not w.broker.qty  # todo cerrado en el simulador (mismo camino que en real)


def test_kill_switch_por_estado_invalido_no_cierra_ni_envia_nada() -> None:
    """#28: equity NaN con una posición abierta → bloquea y avisa, pero NO manda órdenes de cierre."""
    w = World({AAA: [100.0] * 10}, {day(2): Direction.LONG}, config=EngineConfig(lookback_bars=50, enforce_stops=False))
    _nan_after_entry(w)
    w.run(end=avail(4))
    assert w.broker.qty.get(AAA, 0) > 0  # posición abierta
    sent = len(w.broker.submitted)
    w.nan = True  # type: ignore[attr-defined]
    w.run(start=avail(5))
    assert w.kill.active and w.kill.invalid_state
    assert len(w.broker.submitted) == sent  # ninguna orden nueva, tampoco de cierre
    assert w.broker.qty.get(AAA, 0) > 0
    assert any("NO se cierran" in n.message for n in w.journal.notes)


def test_capital_infinito_o_nan_desde_la_app_se_rechaza() -> None:
    """Revisión adversarial: el capital también llega sin pasar por YAML (la app llama a ``set_allocated_capital``).
    ``inf > 0`` es verdadero: sin comprobar que es finito, un capital infinito desactivaba los topes de exposición
    sobre el capital asignado y quedaba guardado en disco."""
    from backtest_and_sim.sim_broker import SimBroker

    w = World({AAA: [100.0] * 5})
    for bad in (float("inf"), float("nan"), -1.0):
        with pytest.raises(ValueError):
            w.engine.set_allocated_capital(bad, avail(0))
    assert w.engine.allocated_capital == 10_000.0
    sim = SimBroker(w.reader, FakeCosts(), initial_cash=1_000.0)
    for bad in (float("inf"), float("nan")):
        with pytest.raises(ValueError):
            sim.configure(allocated_capital=bad, kill_switch_active=False)
        with pytest.raises(ValueError):
            SimBroker(w.reader, FakeCosts(), initial_cash=bad)


def test_decision_queda_en_el_diario_aunque_submit_falle_tras_enviar() -> None:
    """Revisión: si ``submit`` lanza después de llegar al broker, la orden enviada tiene su decisión (y motivo) en el
    diario: se apunta antes de enviar."""
    w = World({AAA: [100.0] * 8}, {day(2): Direction.LONG})
    w.engine.step(avail(1))
    real_submit = w.broker.submit

    def sent_then_fail(verdict: RiskVerdict, now: datetime) -> None:
        real_submit(verdict, now)
        raise TimeoutError("timeout tras enviar")

    w.broker.submit = sent_then_fail  # type: ignore[method-assign]
    with pytest.raises(TimeoutError):
        w.engine.step(avail(2))
    assert len(w.journal.decisions) == len(w.broker.submitted) == 1


def test_estado_guardado_con_fechas_sin_zona_se_rechaza_al_cargar(tmp_path: Path) -> None:
    """Revisión: una fecha sin zona en el estado (editado a mano o antiguo) se rechaza al leerlo, no en mitad del
    primer paso con un ``TypeError`` al compararla con ``now``."""
    import json

    from engine.state import EngineState

    data = EngineState(allocated_capital=1_000, last_now=day(1)).to_dict()
    data["last_now"] = "2024-01-02T00:00:00"
    with pytest.raises(ValueError, match="sin zona"):
        EngineState.from_dict(json.loads(json.dumps(data)))


def test_capital_infinito_en_la_config_del_motor_se_rechaza() -> None:
    for bad in (float("inf"), float("nan"), 0.0):
        with pytest.raises(ValueError):
            EngineConfig(allocated_capital=bad)


def test_estado_antiguo_sin_soltadas_ni_lote_ni_base_se_carga() -> None:
    """Compatibilidad: estados guardados antes de ``released``, ``last_batch`` y ``base_quantity``."""
    from engine.state import EngineState, PendingOrder

    order = PendingOrder(day(1), Direction.LONG, 10, 100.0, 0.02, base_quantity=5.0)
    state = EngineState(allocated_capital=1_000, pending={AAA: order}, released={AAA: order})
    data = state.to_dict()
    assert EngineState.from_dict(data).released[AAA] == order
    del data["released"], data["last_batch"], data["pending"][0]["base_quantity"]
    old = EngineState.from_dict(data)
    assert old.released == {} and old.last_batch is None and old.pending[AAA].base_quantity is None
    assert old.pending[AAA].remaining(15.0) == 10  # sin base conocida se proyecta la orden entera


def test_reintentar_un_paso_que_fallo_vuelve_a_decidir_la_misma_vela() -> None:
    """Revisión: si el director falla, la vela no queda como vista y el reintento con el mismo ``now`` decide."""
    w = World({AAA: [100.0] * 6}, {day(3): Direction.LONG})
    for i in range(3):
        w.engine.step(avail(i))
    real = w.director.propose
    calls = {"n": 0}

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("fallo transitorio")
        return real(*args, **kwargs)

    w.director.propose = flaky  # type: ignore[method-assign]
    with pytest.raises(ConnectionError):
        w.engine.step(avail(3))
    w.engine.step(avail(3))
    assert len(w.journal.decisions) == 1
    w.engine.step(avail(3))  # la vela ya está decidida: no se repite
    assert len(w.journal.decisions) == 1


def test_el_punto_de_equity_del_paso_en_que_salta_el_kill_switch_lo_marca() -> None:
    closes = [100.0] * 4 + [100.0, 60.0, 60.0, 60.0]
    w = World({AAA: closes}, {day(2): Direction.LONG}, config=EngineConfig(lookback_bars=50, enforce_stops=False))
    w.risk = _RiskWithStateCheck(w.kill)
    w.engine.risk = w.risk
    w.director.fraction = 0.05
    w.run()
    activated = next(n.at for n in w.journal.notes if "kill-switch activado" in n.message)
    assert all(p.kill_switch_active for p in w.journal.equity if p.at >= activated)


def test_engine_config_rechaza_capital_infinito() -> None:
    with pytest.raises(ValueError, match="finito"):
        EngineConfig(allocated_capital=float("inf"))
