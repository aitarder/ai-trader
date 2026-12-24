"""El motor cuando lo que recibe no es lo normal: cuenta ilegible, activo sin precio, calendario, eventos, deslistados,
órdenes que acaban sin avisar y decisiones extra que no tocan. En ninguno manda una orden de más ni se queda parado."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from core.contracts import (
    Bar,
    Direction,
    Fill,
    Instrument,
    LookAheadError,
    MarketEvent,
    PortfolioState,
    RiskDecision,
    RiskVerdict,
    Signal,
    TradeProposal,
)
from data.corporate_actions import ActionKind, CorporateAction, MemoryCorporateActions
from data.delisting import DelistingEvent
from engine.delisting import MemoryDelistings
from engine.partial_exits import PartialState
from engine.runner import Engine, EngineConfig
from engine.state import PendingOrder
from tests.helpers_engine import FakeCosts, FakeDirector, FakeRisk, FakeSimBroker, ScriptedStrategy
from tests.test_engine_runner import AAA, BBB, World, avail, day
from tests.test_engine_splits_real import adjust_broker, build, run_until_split

FLAT_MARKET = [100.0] * 10
NO_STOPS = EngineConfig(lookback_bars=50, enforce_stops=False)


def notes(w: World) -> list[str]:
    return [n.message for n in w.journal.notes]


class ReportingBroker(FakeSimBroker):
    """Como IBKR: dice qué órdenes siguen vivas."""

    def pending_instruments(self) -> frozenset[Instrument]:
        return frozenset(v.proposal.instrument for v, _ in self.pending)


def use_broker[B: FakeSimBroker](w: World, broker: B) -> B:
    w.broker = w.engine.broker = broker
    return broker


# ------------------------------------------------------------------------------- cuenta ilegible y «parar todo»


class BrokenStateBroker(FakeSimBroker):
    """Los pasos de ``broken`` devuelven una cuenta sin valor."""

    broken: frozenset[datetime] = frozenset()

    def state(self, now: datetime) -> PortfolioState:
        state = super().state(now)
        return replace(state, equity=float("nan")) if now in self.broken else state


def test_cuenta_ilegible_con_la_parada_solo_a_mano_salta_ese_paso_y_nada_mas() -> None:
    """Decisión #39, lo que lleva la Surface: un dato roto de la cuenta no deja el bot parado para siempre."""

    class ManualStopRisk(FakeRisk):
        limits = SimpleNamespace(kill_switch_auto=False)

    w = World({AAA: FLAT_MARKET}, {day(2): Direction.LONG, day(6): Direction.SHORT}, config=NO_STOPS)
    w.engine.risk = ManualStopRisk(w.kill)
    broker = use_broker(w, BrokenStateBroker(w.reader, FakeCosts(), 10_000.0))
    broker.broken = frozenset({avail(5)})
    w.run(end=avail(4))
    assert broker.qty[AAA] == 10

    w.engine.step(avail(5))
    assert not w.kill.active and len(broker.submitted) == 1
    assert any(m.startswith("AVISO: estado de la cuenta no finito (equity)") for m in notes(w))

    w.engine.step(avail(6))  # la cuenta vuelve a leerse: la votación en contra cierra como siempre
    assert [v.proposal.direction for v, _ in broker.submitted] == [Direction.LONG, Direction.FLAT]


def test_parar_todo_sin_precio_valido_avisa_y_cierra_en_cuanto_lo_hay() -> None:
    class UnpricedBroker(FakeSimBroker):
        unpriced: frozenset[Instrument] = frozenset()

        def state(self, now: datetime) -> PortfolioState:
            state = super().state(now)
            return replace(
                state,
                positions=tuple(
                    replace(p, last_price=0.0) if p.instrument in self.unpriced else p for p in state.positions
                ),
            )

    w = World({AAA: FLAT_MARKET, BBB: FLAT_MARKET}, {day(2): Direction.LONG}, config=NO_STOPS)
    broker = use_broker(w, UnpricedBroker(w.reader, FakeCosts(), 10_000.0))
    w.run(end=avail(4))
    assert set(broker.qty) == {AAA, BBB}
    latest = w.reader.latest

    def without_bars(instrument: Instrument, *, as_of: datetime, count: int) -> Sequence[Bar]:
        return [] if instrument == AAA else latest(instrument, as_of=as_of, count=count)

    w.engine.activate_kill_switch("botón", avail(4))
    sent = len(broker.submitted)
    broker.unpriced = frozenset({AAA})
    w.engine.reader = SimpleNamespace(set_now=w.reader.set_now, latest=without_bars)  # type: ignore[assignment]
    w.engine.step(avail(5))
    assert [v.proposal.instrument for v, _ in broker.submitted[sent:]] == [BBB]  # el otro no espera a este
    assert "kill-switch: sin precio válido para cerrar" in notes(w)

    broker.unpriced, w.engine.reader = frozenset(), w.reader
    w.engine.step(avail(6))
    assert [v.proposal.instrument for v, _ in broker.submitted[sent:]] == [BBB, AAA]


def test_parar_todo_no_toca_un_split_sin_cuadrar_hasta_el_dia_siguiente() -> None:
    """No se sabe cuántas acciones hay de verdad: cerrarlas con la cantidad vieja dejaría una parte abierta."""
    engine, broker, _, times = build()
    i = run_until_split(engine, times)
    engine.step(times[i])  # el broker aún no ha ajustado la posición
    engine.activate_kill_switch("botón", times[i])
    sent = len(broker.submitted)
    engine.step(times[i] + timedelta(hours=1))
    assert len(broker.submitted) == sent
    adjust_broker(broker, 2.0)
    engine.step(times[i + 1])
    assert [v.approved_quantity for v, _ in broker.submitted[sent:]] == [broker.qty[AAA]]


# --------------------------------------------------------------------- órdenes que acaban sin que llegue su ejecución


def pending_order(direction: Direction, *, base: float) -> PendingOrder:
    return PendingOrder(avail(2), direction, 10.0, 100.0, 0.05, base_quantity=base)


def partial_plan() -> PartialState:
    """Vender la mitad de 10 a 105 y subir el stop a la entrada."""
    return PartialState(Direction.LONG, 10.0, ((105.0, 0.5),), 0, True, True, 100.0)


def test_un_cierre_sin_ejecucion_se_da_por_hecho_si_ya_no_hay_posicion() -> None:
    w = World({AAA: FLAT_MARKET}, {day(2): Direction.LONG}, config=NO_STOPS)
    broker = use_broker(w, ReportingBroker(w.reader, FakeCosts(), 10_000.0))
    w.run(end=avail(3))
    assert AAA in w.engine.stops
    w.engine._state.partials[AAA] = partial_plan().to_dict()
    w.engine._state.pending[AAA] = pending_order(Direction.FLAT, base=broker.qty.pop(AAA))
    w.engine.step(avail(4))
    assert AAA not in w.engine.pending and AAA not in w.engine.stops and AAA not in w.engine._state.partials
    assert not any("sigue abierta" in m for m in notes(w))


@pytest.mark.parametrize("held", [10.0, 0.0])
def test_una_entrada_sin_ejecucion_lleva_su_stop_si_la_posicion_ha_crecido(held: float) -> None:
    w = World({AAA: FLAT_MARKET}, config=NO_STOPS)
    broker = use_broker(w, ReportingBroker(w.reader, FakeCosts(), 10_000.0))
    w.engine.step(avail(2))
    w.engine._state.pending[AAA] = pending_order(Direction.LONG, base=0.0)
    if held:
        broker.qty[AAA], broker.avg[AAA] = held, 100.0
    w.engine.step(avail(3))
    assert AAA not in w.engine.pending
    assert (AAA in w.engine.stops) is bool(held)
    assert any("cancelada o rechazada" in m for m in notes(w)) is not bool(held)


def test_un_plan_de_parciales_de_una_posicion_que_ya_no_esta_se_olvida() -> None:
    w = World({AAA: [106.0] * 10}, config=NO_STOPS)
    broker = use_broker(w, ReportingBroker(w.reader, FakeCosts(), 10_000.0))
    broker.pending_instruments = lambda: frozenset()  # type: ignore[method-assign]
    w.engine._state.partials[AAA] = partial_plan().to_dict()
    w.engine.step(avail(2))
    assert AAA not in w.engine._state.partials and broker.submitted == []


def test_sin_salidas_parciales_en_el_broker_se_avisa_una_vez_y_la_posicion_sigue() -> None:
    w = World({AAA: [100.0] * 4 + [106.0] * 6}, config=NO_STOPS)  # FakeSimBroker no sabe cerrar solo una parte
    w.broker.qty[AAA], w.broker.avg[AAA] = 10.0, 100.0
    w.engine._state.partials[AAA] = partial_plan().to_dict()
    w.run(start=avail(3))
    assert notes(w).count("salida parcial no disponible con este broker: se mantiene la posición") == 1
    assert w.broker.submitted == [] and w.broker.qty[AAA] == 10.0


def test_una_salida_parcial_que_risk_bloquea_no_sale_y_queda_por_hacer() -> None:
    class PartialBroker(FakeSimBroker):
        def __init__(self, *args: Any) -> None:
            super().__init__(*args)
            self.partials: list[RiskVerdict] = []

        def submit_partial(self, verdict: RiskVerdict, now: datetime) -> None:
            self.partials.append(verdict)

        def move_stop_to_breakeven(self, instrument: Instrument) -> bool:
            return True

    class BlockingRisk(FakeRisk):
        def evaluate(self, proposal: TradeProposal, state: PortfolioState, price: float, now: datetime) -> RiskVerdict:
            return self._block(proposal, "prueba")

    w = World({AAA: [100.0] * 4 + [106.0] * 6}, config=NO_STOPS)
    broker = use_broker(w, PartialBroker(w.reader, FakeCosts(), 10_000.0))
    broker.qty[AAA], broker.avg[AAA] = 10.0, 100.0
    w.engine._state.partials[AAA] = partial_plan().to_dict()
    w.engine.risk = BlockingRisk(w.kill)
    w.engine.step(avail(4))
    [record] = w.journal.decisions
    assert record.verdict.decision is RiskDecision.BLOCK and "salida parcial 1/1" in record.verdict.proposal.reason
    assert broker.partials == [] and AAA not in w.engine.pending
    assert PartialState.from_dict(w.engine._state.partials[AAA]) == partial_plan()


# ------------------------------------------------------------------------------------------- calendario y eventos


class Calendar:
    """Calendario con el veredicto que se le diga."""

    def __init__(self, *, blocked: bool = False, multiplier: float = 1.0) -> None:
        self.blocked = blocked
        self.multiplier = multiplier

    def entry_check(self, instrument: Instrument, at: datetime) -> SimpleNamespace:
        return SimpleNamespace(blocked=self.blocked, reason="Fed")

    def risk_multiplier(self, instrument: Instrument, at: datetime) -> float:
        return self.multiplier


class RecordingDirector(FakeDirector):
    """Apunta los eventos que recibe y las entradas que le devuelven."""

    def __init__(self, w: World) -> None:
        super().__init__(w.reader)
        self.released: list[Instrument] = []
        self.events: dict[Instrument, list[str]] = {}

    def propose(
        self,
        instrument: Instrument,
        signals: Sequence[Signal],
        events: Sequence[MarketEvent],
        state: PortfolioState,
        now: datetime,
    ) -> TradeProposal | None:
        self.events[instrument] = [e.event_id for e in events]
        return super().propose(instrument, signals, events, state, now)

    def release_entry(self, instrument: Instrument, now: datetime) -> None:
        self.released.append(instrument)


@pytest.mark.parametrize("extra", [False, True], ids=["cada vela", "entre velas"])
def test_calendario_con_riesgo_cero_no_abre_y_devuelve_el_hueco(extra: bool) -> None:
    w = World({AAA: FLAT_MARKET}, {day(3): Direction.LONG}, config=NO_STOPS)
    w.engine.director = director = RecordingDirector(w)
    w.engine.calendar = Calendar(multiplier=0.0)
    if extra:
        assert w.engine.decide_extra(AAA, avail(3), 100.0, "salto") is None
    else:
        w.engine.step(avail(3))
    assert w.broker.submitted == [] and director.released == [AAA]
    assert "calendario: riesgo x0, no se abre" in notes(w)


def event(name: str, at: datetime, *instruments: Instrument) -> MarketEvent:
    return MarketEvent(name, at, "geopolitica", instruments, 0.5, Direction.FLAT, 0.5, 0.5, name)


class Events:
    """Fuente que devuelve siempre los mismos eventos (también si son de mañana)."""

    def __init__(self, *events: MarketEvent) -> None:
        self._events = events

    def events(self, *, as_of: datetime) -> Sequence[MarketEvent]:
        return self._events


def test_cada_activo_recibe_sus_eventos_y_los_de_todo_el_mercado() -> None:
    w = World({AAA: FLAT_MARKET, BBB: FLAT_MARKET}, config=NO_STOPS)
    w.engine.director = director = RecordingDirector(w)
    at = avail(1)
    w.engine.event_sources = (Events(event("todos", at), event("A", at, AAA)), Events(event("B", at, BBB)))
    w.engine.step(avail(2))
    assert director.events == {AAA: ["todos", "A"], BBB: ["todos", "B"]}


# ------------------------------------------------------------------------------------------- deslistados y splits


def delisted(instrument: Instrument, last_day: datetime) -> DelistingEvent:
    return DelistingEvent("x", instrument, last_day.date(), "fusión", 100.0, 0.0, False)


class SettlingBroker(FakeSimBroker):
    """Como ``SimBroker``: sabe liquidar un valor que deja de cotizar."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.settled: list[Instrument] = []

    def settle_delisting(self, instrument: Instrument, price: Callable[[float], float], now: datetime) -> Fill | None:
        self.settled.append(instrument)
        quantity = self.qty.pop(instrument, 0.0)
        return Fill(instrument, now, -quantity, price(100.0), 0.0) if quantity else None


@pytest.mark.parametrize("held", [True, False])
def test_un_deslistado_se_cierra_una_vez_y_no_se_decide_mas_sobre_el(held: bool) -> None:
    votes = {day(i): Direction.LONG for i in range(2 if held else 5, 10)}
    w = World({AAA: FLAT_MARKET, BBB: FLAT_MARKET}, votes, config=NO_STOPS)
    broker = use_broker(w, SettlingBroker(w.reader, FakeCosts(), 10_000.0))
    w.engine.delistings = MemoryDelistings([delisted(AAA, avail(3))])
    w.run()
    assert broker.settled == [AAA]
    closed = "deslistado (fusión): posición cerrada a 100"
    assert sum(m.startswith(closed if held else "deslistado (fusión) sin posición abierta") for m in notes(w)) == 1
    decided = {i: [d.decided_at for d in w.journal.decisions if d.verdict.proposal.instrument == i] for i in (AAA, BBB)}
    assert all(at < avail(4) for at in decided[AAA]) and decided[BBB]


def test_un_deslistado_con_ibkr_solo_se_apunta_porque_lo_liquida_el() -> None:
    w = World({AAA: FLAT_MARKET}, config=NO_STOPS)
    w.engine.delistings = MemoryDelistings([delisted(AAA, avail(3))])
    w.run()
    assert notes(w) == ["deslistado (fusión): el broker liquida la posición; se reconcilia"]
    assert w.journal.fills == [] and w.broker.submitted == []


def test_un_dividendo_no_cambia_ninguna_cantidad() -> None:
    engine, broker, journal, times = build()
    i = run_until_split(engine, times)
    engine.corporate_actions = MemoryCorporateActions(
        [CorporateAction(AAA, ActionKind.DIVIDEND, times[i], times[i], 0.5)]
    )
    before = dict(broker.qty)
    engine.step(times[i])
    assert broker.qty == before and not engine._is_blocked_by_actions(AAA, times[i])
    assert any("sin ajuste de cantidades" in n.message for n in journal.notes)


def test_split_y_el_broker_ya_no_tiene_la_posicion() -> None:
    engine, broker, journal, times = build()
    i = run_until_split(engine, times)
    broker.qty.clear()
    engine.step(times[i])
    assert engine._is_blocked_by_actions(AAA, times[i])
    assert any("el broker ya no devuelve la posición que había" in n.message for n in journal.notes)


def test_split_con_las_acciones_bien_y_el_precio_medio_mal() -> None:
    engine, broker, journal, times = build()
    i = run_until_split(engine, times)
    price = broker.avg[AAA]
    adjust_broker(broker, 2.0)
    broker.avg[AAA] = price
    engine.step(times[i])
    assert engine._is_blocked_by_actions(AAA, times[i])
    assert any("el broker devuelve precio medio" in n.message for n in journal.notes)


# ------------------------------------------------------------------------------------ decisiones extra que no tocan


EXTRA_AT = avail(4) + timedelta(minutes=5)


def nothing(w: World) -> None:
    """Todo normal: la decisión extra sale."""


def clock_goes_back(w: World) -> None:
    w.engine._state.last_now = EXTRA_AT + timedelta(minutes=1)


def delisted_already(w: World) -> None:
    w.engine._state.delisted[AAA] = avail(3)


def bad_split_today(w: World) -> None:
    w.engine._state.action_blocked[AAA] = EXTRA_AT.date().isoformat()


def order_in_progress(w: World) -> None:
    w.engine._state.pending[AAA] = pending_order(Direction.LONG, base=0.0)
    w.engine.strategies = (ScriptedStrategy("s1", {day(4): Direction.SHORT}),)  # si no la mirase, mandaría cerrar


def order_alive_in_broker(w: World) -> None:
    alive = ReportingBroker(w.reader, FakeCosts(), 10_000.0)
    alive.pending_instruments = lambda: frozenset({AAA})  # type: ignore[method-assign]
    use_broker(w, alive)


def unreadable_account(w: World) -> None:
    broker = use_broker(w, BrokenStateBroker(w.reader, FakeCosts(), 10_000.0))
    broker.broken = frozenset({EXTRA_AT})


def calendar_blocks(w: World) -> None:
    w.engine.calendar = Calendar(blocked=True)


def stop_button(w: World) -> None:
    w.kill.activate("botón", avail(3))


def not_in_universe(w: World) -> None:
    w.engine.universe = (BBB,)


@pytest.mark.parametrize(
    "situation",
    [
        nothing,
        clock_goes_back,
        delisted_already,
        bad_split_today,
        order_in_progress,
        order_alive_in_broker,
        unreadable_account,
        calendar_blocks,
        stop_button,
        not_in_universe,
    ],
)
def test_una_decision_extra_solo_sale_si_nada_lo_impide(situation: Callable[[World], None]) -> None:
    w = World({AAA: FLAT_MARKET}, {day(4): Direction.LONG}, config=NO_STOPS)
    situation(w)
    record = w.engine.decide_extra(AAA, EXTRA_AT, 100.0, "salto")
    assert (record is not None) is (situation is nothing)
    assert len(w.broker.submitted) == (1 if situation is nothing else 0)


@pytest.mark.parametrize("price", [float("nan"), float("inf"), 0.0, -1.0])
def test_una_decision_extra_necesita_un_precio_de_verdad(price: float) -> None:
    w = World({AAA: FLAT_MARKET}, {day(4): Direction.LONG}, config=NO_STOPS)
    assert w.engine.decide_extra(AAA, EXTRA_AT, price, "salto") is None and w.broker.submitted == []


def test_una_decision_extra_sin_ninguna_vela_no_decide() -> None:
    w = World({AAA: FLAT_MARKET}, {day(0): Direction.LONG}, config=NO_STOPS)
    assert w.engine.decide_extra(AAA, day(0) - timedelta(days=1), 100.0, "salto") is None


# ---------------------------------------------------------------- piezas que devuelven algo del futuro o de otro activo


def future_fill(w: World) -> None:
    w.broker.fills = lambda now: [Fill(AAA, now + timedelta(seconds=1), 1.0, 100.0, 0.0)]  # type: ignore[method-assign]


def future_state(w: World) -> None:
    good = w.broker.state
    w.broker.state = lambda now: replace(good(now), as_of=now + timedelta(seconds=1))  # type: ignore[method-assign]


def future_event(w: World) -> None:
    w.engine.event_sources = (Events(event("mañana", avail(9))),)


def future_delisting(w: World) -> None:
    w.engine.delistings = SimpleNamespace(delistings=lambda *, as_of: [delisted(AAA, avail(9))])


class ChangedVotes(ScriptedStrategy):
    """Vota con los campos cambiados que se le digan."""

    change: dict[str, Any]

    def on_bars(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        return replace(super().on_bars(instrument, bars, now), **self.change)


def change_votes(w: World, **change: Any) -> None:
    strategy = ChangedVotes("s1", {})
    strategy.change = change
    w.engine.strategies = (strategy,)


def future_vote(w: World) -> None:
    change_votes(w, generated_at=avail(9))


def foreign_vote(w: World) -> None:
    change_votes(w, instrument=BBB)


def change_proposals(w: World, **change: Any) -> None:
    class ChangedDirector(FakeDirector):
        def _proposal(self, *args: Any) -> TradeProposal:
            return replace(super()._proposal(*args), **change)

    w.engine.director = ChangedDirector(w.reader)


def future_proposal(w: World) -> None:
    change_proposals(w, created_at=avail(9))


def foreign_proposal(w: World) -> None:
    change_proposals(w, instrument=BBB)


@pytest.mark.parametrize(
    "break_it,error",
    [
        (future_fill, LookAheadError),
        (future_state, LookAheadError),
        (future_event, LookAheadError),
        (future_delisting, LookAheadError),
        (future_vote, LookAheadError),
        (foreign_vote, RuntimeError),
        (future_proposal, LookAheadError),
        (foreign_proposal, RuntimeError),
    ],
)
def test_nada_del_futuro_ni_de_otro_activo_llega_a_una_orden(
    break_it: Callable[[World], None], error: type[Exception]
) -> None:
    w = World({AAA: FLAT_MARKET}, {day(3): Direction.LONG}, config=NO_STOPS)
    break_it(w)
    with pytest.raises(error):
        w.engine.step(avail(3))
    assert w.broker.submitted == []


# --------------------------------------------------------------------------------------- ajustes que no tienen sentido


@pytest.mark.parametrize(
    "name,value",
    [
        ("lookback_bars", 0),
        ("lookback_bars", 12.5),
        ("lookback_bars", True),
        ("enforce_stops", "sí"),
        ("pending_order_timeout_hours", 0),
        ("pending_order_timeout_hours", "120"),
        ("allocated_capital", "10000"),
        ("reentry_cooldown_hours", -1),
        ("reentry_cooldown_hours", "24"),
        ("direction_pause_stops", 1.5),
        ("earnings_blackout_days", -1),
        ("earnings_blackout_days", True),
    ],
)
def test_un_ajuste_del_motor_mal_escrito_no_arranca_y_dice_cual(name: str, value: object) -> None:
    with pytest.raises(ValueError, match=name.removesuffix("_hours")):
        EngineConfig.from_dict({name: value})


def test_el_motor_no_arranca_con_activos_o_estrategias_repetidos_ni_con_poca_historia() -> None:
    w = World({AAA: FLAT_MARKET}, config=NO_STOPS)

    def build_with(**change: Any) -> Engine:
        parts: dict[str, Any] = {
            "reader": w.reader,
            "universe": [AAA],
            "strategies": w.strategies,
            "director": w.director,
            "risk": w.risk,
            "broker": w.broker,
            "journal": w.journal,
            "kill_switch": w.kill,
            "allocated_capital": 10_000.0,
            "mode": "paper",
        }
        return Engine(**(parts | change))

    build_with()
    votes = ScriptedStrategy("s1", {})
    wrong: list[tuple[str, dict[str, Any]]] = [
        ("vacío", {"universe": []}),
        ("activos repetidos", {"universe": [AAA, AAA]}),
        ("al menos una estrategia", {"strategies": []}),
        ("estrategia repetidos", {"strategies": [votes, votes]}),
        ("historia mínima", {"strategies": [ScriptedStrategy("s1", {}, min_history=301)]}),
        ("mode", {"mode": "real"}),
        ("allocated_capital", {"allocated_capital": 0.0}),
    ]
    for message, change in wrong:
        with pytest.raises(ValueError, match=message):
            build_with(**change)
