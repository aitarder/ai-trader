"""Salidas parciales en el motor (S38): vender una parte en +xR y subir el stop a la entrada."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from core.contracts import Bar, Direction, Instrument
from engine.partial_exits import PartialState
from engine.state import EngineState, PendingOrder
from portfolio.trade_plan import PartialExit, TradePlan
from tests.helpers_engine import T0, make_bars, stock
from tests.test_engine_review import avail, sim_world

AAA = stock("AAA")


def _plan(instrument: Instrument, *, breakeven: bool = True, levels: tuple[PartialExit, ...] = ()) -> TradePlan:
    return TradePlan(
        instrument=instrument,
        created_at=T0,
        direction=Direction.LONG,
        entry=100.0,
        stop=95.0,
        target=115.0,
        stop_distance=0.05,
        target_distance=0.15,
        cost_fraction=0.001,
        reward_risk=2.9,
        partials=levels or (PartialExit(at_price=105.0, at_r=1.0, close_fraction=0.5),),
        move_stop_to_breakeven=breakeven,
    )


def _run(closes: list[float], wicks: dict[int, tuple[float, float]] | None = None, **plan: Any) -> Any:
    bars = make_bars(AAA, closes)
    for i, (high, low) in (wicks or {}).items():
        b = bars[i]
        bars[i] = Bar(AAA, b.timestamp, b.available_at, b.open, high, low, b.close, b.volume)
    engine, broker, journal = sim_world(bars, {T0 + timedelta(days=3): Direction.LONG}, [AAA], broker_stops=True)
    engine.director.plans = {AAA: _plan(AAA, **plan)}  # type: ignore[attr-defined]
    for i in range(len(closes)):
        engine.step(avail(i))
    return engine, broker, journal


def test_partial_state_levels_and_rounding() -> None:
    state = PartialState.from_plan(_plan(AAA), 11.0)
    assert state is not None and state.levels == ((105.0, 0.5),)
    assert state.next_exit(104.9, 11.0, 1.0) is None
    assert state.next_exit(105.0, 11.0, 1.0) == (5.0, 105.0)  # 5,5 hacia abajo
    assert state.next_exit(106.0, 1.0, 1.0) is None  # nunca la posición entera (la mitad de 1 no llega a 1)
    assert state.next_exit(106.0, 5.0, 1.0) == (2.0, 105.0)  # la mitad de lo que queda
    assert state.next_exit(106.0, -11.0, 1.0) is None  # otro sentido
    assert state.advanced().next_exit(120.0, 11.0, 1.0) is None  # ya hecho
    assert PartialState.from_dict(state.to_dict()) == state
    assert PartialState.from_plan(_plan(AAA), 0.0) is None


def test_partial_levels_follow_the_real_entry_and_splits() -> None:
    """Los niveles se miden desde el precio medio de la posición, como el stop: tras un split 2:1 (precio a la
    mitad, cantidad doble) el parcial salta en el mismo punto y cierra la misma parte."""
    state = PartialState.from_plan(_plan(AAA), 11.0)
    assert state is not None and state.entry == 100.0
    assert state.next_exit(52.4, 22.0, 1.0, avg_price=50.0) is None
    assert state.next_exit(52.5, 22.0, 1.0, avg_price=50.0) == (11.0, 52.5)
    assert state.next_exit(105.0, 11.0, 1.0, avg_price=101.0) is None  # la entrada real fue peor: falta +1R desde 101
    old = {k: v for k, v in state.to_dict().items() if k != "entry"}  # estado guardado antes de este cambio
    assert PartialState.from_dict(old).next_exit(105.0, 11.0, 1.0, avg_price=101.0) == (5.0, 105.0)


def test_short_partial_crosses_downwards() -> None:
    state = PartialState(Direction.SHORT, 10.0, ((95.0, 0.3),))
    assert state.next_exit(96.0, -10.0, 1.0) is None
    assert state.next_exit(94.0, -10.0, 1.0) == (3.0, 95.0)


def test_engine_sells_half_at_plus_1r_and_keeps_the_rest_with_its_stop() -> None:
    closes = [100.0] * 5 + [106.0] * 5
    engine, broker, journal = _run(closes)
    entry, partial = journal.fills
    assert entry.quantity > 0 and partial.quantity == -(entry.quantity // 2)
    reasons = [d.verdict.proposal.reason for d in journal.decisions]
    assert any(r.startswith("salida parcial 1/1") for r in reasons)
    assert AAA in engine.stops  # el resto sigue protegido
    held = broker.state(avail(9)).positions
    assert len(held) == 1 and held[0].quantity == entry.quantity + partial.quantity
    assert any("stop subido a la entrada" in n.message for n in journal.notes)
    assert len([r for r in reasons if r.startswith("salida parcial")]) == 1  # una sola vez


def test_after_the_partial_the_broker_stop_is_at_breakeven() -> None:
    closes = [100.0] * 5 + [106.0] * 3 + [101.0, 99.0, 99.0]
    engine, broker, journal = _run(closes, wicks={9: (101.0, 98.0)})
    entry, partial, stop = journal.fills
    assert stop.quantity == -(entry.quantity + partial.quantity)
    assert stop.price >= entry.price  # salió en la entrada, no a −5 %
    assert engine.stops == {} and broker.state(avail(10)).positions == ()


def test_without_breakeven_the_stop_stays_where_it_was() -> None:
    closes = [100.0] * 5 + [106.0] * 3 + [101.0, 99.0, 99.0]
    engine, broker, journal = _run(closes, wicks={9: (101.0, 98.0)}, breakeven=False)
    assert len(journal.fills) == 2  # 98 no toca el stop del 5 %
    assert not any("stop subido" in n.message for n in journal.notes)


def test_state_round_trip_keeps_partials() -> None:
    state = EngineState(allocated_capital=1000.0)
    state.partials[AAA] = PartialState(Direction.LONG, 10.0, ((105.0, 0.5),), 1, True).to_dict()
    state.pending[AAA] = PendingOrder(T0, Direction.FLAT, 5.0, 105.0, 0.0, partial=True)
    back = EngineState.from_dict(state.to_dict())
    assert back.partials == state.partials and back.pending[AAA].partial
    old = state.to_dict()
    del old["partials"]
    assert EngineState.from_dict(old).partials == {}


def test_partials_survive_a_restart_between_the_order_and_its_fill() -> None:
    """22-12: el motor se reinició entre el envío de HII, XPEV y RBLX y su ejecución; el plan del director (en
    memoria) se perdió y las salidas parciales no se guardaron. Ahora van guardadas con la orden pendiente."""
    closes = [100.0] * 5 + [106.0] * 5
    bars = make_bars(AAA, closes)
    engine, broker, journal = sim_world(bars, {T0 + timedelta(days=3): Direction.LONG}, [AAA], broker_stops=True)
    engine.director.plans = {AAA: _plan(AAA)}  # type: ignore[attr-defined]
    forgotten = False
    for i in range(len(closes)):
        engine.step(avail(i))
        order = engine.pending.get(AAA)
        if order is not None and order.direction is Direction.LONG:
            assert order.partials is not None  # guardado con la orden (y en disco)
            engine.director.plans = {}  # type: ignore[attr-defined]  # reinicio: el plan en memoria se pierde
            forgotten = True
    assert forgotten
    entry, partial = journal.fills
    assert partial.quantity == -(entry.quantity // 2)


def test_open_position_without_partials_recovers_them_from_its_stop() -> None:
    """Posición abierta por una versión anterior (sin niveles guardados): con ``partial_exits`` encendido se
    recuperan desde su stop (+1R = precio medio × (1 + distancia del stop)) y se apunta en el diario."""
    from types import SimpleNamespace

    from portfolio.trade_plan import PartialExitConfig

    closes = [100.0] * 5 + [106.0] * 5
    bars = make_bars(AAA, closes)
    engine, broker, journal = sim_world(bars, {T0 + timedelta(days=3): Direction.LONG}, [AAA], broker_stops=True)
    engine.director.params = SimpleNamespace(partial_exits=PartialExitConfig(enabled=True))  # type: ignore[attr-defined]
    for i in range(len(closes)):
        engine.step(avail(i))  # FakeDirector no tiene plan: la posición se abre sin niveles guardados
    entry, partial = journal.fills
    assert partial.quantity == -(entry.quantity // 2)
    assert any("salidas parciales recuperadas" in n.message for n in journal.notes)
    assert len([d for d in journal.decisions if d.verdict.proposal.reason.startswith("salida parcial")]) == 1


def test_no_recovery_when_partial_exits_are_off() -> None:
    from types import SimpleNamespace

    from portfolio.trade_plan import PartialExitConfig

    closes = [100.0] * 5 + [106.0] * 5
    bars = make_bars(AAA, closes)
    engine, broker, journal = sim_world(bars, {T0 + timedelta(days=3): Direction.LONG}, [AAA], broker_stops=True)
    engine.director.params = SimpleNamespace(partial_exits=PartialExitConfig(enabled=False))  # type: ignore[attr-defined]
    for i in range(len(closes)):
        engine.step(avail(i))
    assert len(journal.fills) == 1
    assert not any("recuperadas" in n.message for n in journal.notes)


def test_pending_round_trip_keeps_its_partials() -> None:
    state = EngineState(allocated_capital=1000.0)
    saved = PartialState(Direction.LONG, 10.0, ((105.0, 0.5),), 0, True, True, 100.0).to_dict()
    state.pending[AAA] = PendingOrder(T0, Direction.LONG, 10.0, 100.0, 0.05, partials=saved)
    back = EngineState.from_dict(state.to_dict())
    assert back.pending[AAA].partials == saved
    old = state.to_dict()
    for entry in old["pending"]:
        del entry["partials"]  # estado guardado por una versión anterior
    assert EngineState.from_dict(old).pending[AAA].partials is None


# --- 23-12: la salida parcial pendiente no borra la posición entera del estado proyectado ---------------------------


def _portfolio(*positions: tuple[Instrument, float, float]) -> Any:
    from core.contracts import PortfolioState, Position

    return PortfolioState(
        as_of=T0,
        allocated_capital=10_000.0,
        cash=5_000.0,
        equity=10_000.0,
        peak_equity=10_000.0,
        day_start_equity=10_000.0,
        positions=tuple(Position(i, q, p, p) for i, q, p in positions),
    )


def _partial_order(quantity: float, base: float, price: float = 135.0) -> PendingOrder:
    return PendingOrder(T0, Direction.FLAT, quantity, price, 0.0, costs=1.0, base_quantity=base, partial=True)


def test_la_salida_parcial_pendiente_deja_el_resto_en_el_estado_proyectado() -> None:
    from engine.runner import Engine

    dis, bac = stock("DIS"), stock("BAC")
    state = _portfolio((dis, 9.0, 129.08), (bac, -30.0, 47.0))
    projected = Engine._project(state, {dis: _partial_order(4, 9), bac: _partial_order(15, -30, 45.6)})
    left = {p.instrument.symbol: p.quantity for p in projected.positions}
    assert left == {"DIS": 5.0, "BAC": -15.0}  # antes: las dos desaparecían, como si se cerraran enteras
    assert abs(projected.cash - (5_000.0 - 2.0 + 4 * 135.0 - 15 * 45.6)) < 1e-9
    # con parte ya ejecutada (quedan 7 de 9), solo se proyecta lo que falta por vender
    half_done = Engine._project(_portfolio((dis, 7.0, 129.08)), {dis: _partial_order(4, 9)})
    assert [p.quantity for p in half_done.positions] == [5.0]
    # un cierre de verdad (no parcial) sí quita la posición entera
    close = PendingOrder(T0, Direction.FLAT, 9, 135.0, 0.0, base_quantity=9.0)
    assert Engine._project(state, {dis: close}).positions == (state.positions[1],)


def test_el_tope_por_sentido_cuenta_la_posicion_con_venta_parcial_pendiente() -> None:
    from engine.runner import Engine
    from risk.entry_filters import EntryFilterParams, EntryFilters
    from tests.helpers_strategies import FakeReader

    longs = [stock(s) for s in ("DIS", "SHOP", "HII", "RBLX", "RDDT")]
    state = _portfolio(*((i, 5.0, 100.0) for i in longs))
    projected = Engine._project(state, {longs[1]: _partial_order(4, 9, 176.0)})
    filters = EntryFilters(FakeReader({}), longs, EntryFilterParams(min_days=2, sma_days=2, max_same_direction=5))
    reason = filters.check(projected, stock("PLTR"), Direction.LONG, T0)
    assert reason is not None and "ya hay 5 posiciones en largo" in reason
