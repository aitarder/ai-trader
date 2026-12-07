"""SimBroker con acciones corporativas (C3): splits, contra-splits y dividendos aplicados a posiciones y órdenes."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from backtest_and_sim.sim_broker import SimBroker
from core.contracts import AssetClass, Bar, Direction, Instrument
from data.corporate_actions import ActionKind, CorporateAction, CorporateActionError, MemoryCorporateActions
from data.store import BarStore, MemoryBackend, PointInTimeReader
from risk.quantity import QuantityRule, QuantityRules
from tests.helpers_backtest_and_sim import AAPL, BTC, MSFT, FakeCosts, at, series, verdict

CASH = 100_000.0
NO_COSTS = FakeCosts(rate=0.0, fixed=0.0)


def ex(i: int) -> datetime:
    """Instante "ex" entre el cierre de la vela ``i - 1`` y la vela ``i``."""
    return at(i) - timedelta(hours=12)


def split(i: int, ratio: float, *, inst: Instrument = AAPL, available: datetime | None = None) -> CorporateAction:
    return CorporateAction(inst, ActionKind.SPLIT, ex(i), available or ex(i), ratio)


def dividend(i: int, amount: float, *, available: datetime | None = None) -> CorporateAction:
    return CorporateAction(AAPL, ActionKind.DIVIDEND, ex(i), available or ex(i), amount)


def make(bars: list[Bar], actions: list[CorporateAction], quantity_rules: QuantityRules | None = None) -> SimBroker:
    store = BarStore(MemoryBackend())
    store.write(bars)
    return SimBroker(
        PointInTimeReader(store),
        NO_COSTS,
        initial_cash=CASH,
        actions=MemoryCorporateActions(actions),
        quantity_rules=quantity_rules if quantity_rules is not None else QuantityRules(),
    )


# AAPL con split 4×1 antes de la vela 3: precios continuos en términos económicos.
SPLIT_BARS = series(AAPL, [(400.0, 400.0), (400.0, 404.0), (404.0, 408.0), (102.0, 103.0), (103.0, 104.0)])


def test_split_multiplies_position_and_keeps_equity() -> None:
    broker = make(SPLIT_BARS, [split(3, 4.0)])
    broker.submit(verdict(AAPL, Direction.LONG, 100), at(0))
    broker.fills(at(1))  # compra 100 a 400
    before = broker.state(at(2))
    assert before.positions[0].quantity == 100
    broker.fills(at(3))
    after = broker.state(at(3))
    (pos,) = after.positions
    assert (pos.quantity, pos.avg_price, pos.last_price) == (400, 100.0, 103.0)
    assert after.cash == before.cash  # un split no mueve dinero
    assert after.equity == pytest.approx(before.cash + 400 * 103.0)
    # sin el split, la equity habría caído un 75 % de la posición en un día
    assert after.equity / before.equity - 1 > -0.02
    assert broker.applied_actions == [split(3, 4.0)]


def test_split_is_applied_once_even_with_many_calls() -> None:
    broker = make(SPLIT_BARS, [split(3, 4.0)])
    broker.submit(verdict(AAPL, Direction.LONG, 100), at(0))
    for i in range(1, 5):
        broker.fills(at(i))
        broker.state(at(i))
        broker.state(at(i))
    assert broker.state(at(4)).positions[0].quantity == 400
    assert len(broker.applied_actions) == 1


def test_state_alone_applies_the_split() -> None:
    broker = make(SPLIT_BARS, [split(3, 4.0)])
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    broker.fills(at(1))
    assert broker.state(at(3)).positions[0].quantity == 40


def test_reverse_split_rounds_down_and_pays_cash_in_lieu() -> None:
    bars = series(AAPL, [(2.0, 2.0), (2.0, 2.0), (2.0, 2.0), (20.0, 20.5)])
    broker = make(bars, [split(3, 0.1)])
    broker.submit(verdict(AAPL, Direction.LONG, 15), at(0))
    broker.fills(at(1))
    cash_before = broker.state(at(2)).cash
    state = broker.state(at(3))
    (pos,) = state.positions
    assert pos.quantity == 1  # 15 antiguas = 1,5 nuevas → 1 entera
    assert pos.avg_price == pytest.approx(20.0)
    assert state.cash == pytest.approx(cash_before + 0.5 * 20.0)  # 0,5 nuevas al último precio convertido (2 × 10)


def test_reverse_split_to_zero_closes_position_in_cash() -> None:
    bars = series(AAPL, [(2.0, 2.0), (2.0, 2.0), (2.0, 2.0), (20.0, 20.0)])
    broker = make(bars, [split(3, 0.1)])
    broker.submit(verdict(AAPL, Direction.LONG, 5), at(0))
    broker.fills(at(1))
    cash_before = broker.state(at(2)).cash
    state = broker.state(at(3))
    assert state.positions == ()
    assert state.cash == pytest.approx(cash_before + 5 * 2.0)


def test_short_position_split() -> None:
    broker = make(SPLIT_BARS, [split(3, 4.0)])
    broker.submit(verdict(AAPL, Direction.SHORT, 10), at(0))
    broker.fills(at(1))
    (pos,) = broker.state(at(3)).positions
    assert (pos.quantity, pos.avg_price) == (-40, 100.0)


def test_float_noise_does_not_lose_a_share() -> None:
    bars = series(AAPL, [(10.0, 10.0), (10.0, 10.0), (10.0, 10.0), (34.0, 34.0)])
    broker = make(bars, [split(3, 0.29)])  # 100 × 0,29 = 28,999999999999996 en coma flotante
    broker.submit(verdict(AAPL, Direction.LONG, 100), at(0))
    broker.fills(at(1))
    assert broker.state(at(3)).positions[0].quantity == 29


def test_pending_order_crossing_split_is_converted() -> None:
    broker = make(SPLIT_BARS, [split(3, 4.0)])
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(2))  # decidida con precios pre-split
    (fill,) = broker.fills(at(3))  # se ejecuta en la apertura post-split
    assert (fill.quantity, fill.price) == (40, 102.0)
    assert broker.state(at(3)).positions[0].quantity == 40  # el split no se aplica dos veces


def test_pending_order_crossing_reverse_split_to_zero_is_cancelled() -> None:
    bars = series(AAPL, [(2.0, 2.0), (2.0, 2.0), (20.0, 20.0)])
    broker = make(bars, [split(2, 0.1)])
    broker.submit(verdict(AAPL, Direction.LONG, 7), at(1))
    assert broker.fills(at(2)) == []
    assert broker.pending_instruments() == frozenset()
    assert broker.state(at(2)).positions == ()


def test_order_filled_before_ex_then_split_in_same_call() -> None:
    broker = make(SPLIT_BARS, [split(3, 4.0)])
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(1))
    (fill,) = broker.fills(at(4))  # se ejecuta en la vela 2 (antes del ex-date); el split de la 3 va después
    assert (fill.quantity, fill.price) == (10, 404.0)
    (pos,) = broker.state(at(4)).positions
    assert (pos.quantity, pos.avg_price) == (40, 101.0)


def test_flat_after_split_closes_everything() -> None:
    broker = make(SPLIT_BARS, [split(3, 4.0)])
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    broker.fills(at(1))
    broker.submit(verdict(AAPL, Direction.FLAT, 0), at(3))
    (fill,) = broker.fills(at(4))
    assert fill.quantity == -40
    assert broker.state(at(4)).positions == ()


def test_dividend_credits_longs_and_debits_shorts() -> None:
    bars = series(AAPL, [(100.0, 100.0), (100.0, 100.0), (100.0, 100.0), (98.0, 98.0)])
    long_broker = make(bars, [dividend(3, 2.0)])
    long_broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    long_broker.fills(at(1))
    before = long_broker.state(at(2))
    after = long_broker.state(at(3))
    assert after.cash == pytest.approx(before.cash + 20.0)
    assert after.equity == pytest.approx(before.equity)  # precio −2 × 10 + dividendo 20

    short_broker = make(bars, [dividend(3, 2.0)])
    short_broker.submit(verdict(AAPL, Direction.SHORT, 10), at(0))
    short_broker.fills(at(1))
    cash = short_broker.state(at(2)).cash
    assert short_broker.state(at(3)).cash == pytest.approx(cash - 20.0)


def test_actions_without_position_do_nothing() -> None:
    broker = make(SPLIT_BARS, [split(3, 4.0), dividend(4, 1.0)])
    state = broker.state(at(4))
    assert (state.cash, state.positions) == (CASH, ())
    assert broker.applied_actions == []


def test_action_of_other_instrument_does_not_touch_position() -> None:
    bars = SPLIT_BARS + series(MSFT, [(50.0, 50.0)] * 5)
    broker = make(bars, [split(3, 4.0, inst=MSFT)])
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    broker.fills(at(1))
    assert broker.state(at(4)).positions[0].quantity == 10


def test_late_published_dividend_is_paid_on_ex_date() -> None:
    """El broker (el mundo real) paga en el ex-date aunque nuestra fuente se entere dos días después."""
    bars = series(AAPL, [(100.0, 100.0), (100.0, 100.0), (100.0, 100.0), (98.0, 98.0), (98.0, 98.0), (99.0, 99.0)])
    broker = make(bars, [dividend(3, 2.0, available=at(5))])
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    broker.fills(at(1))
    cash = broker.state(at(2)).cash
    assert broker.state(at(3)).cash == pytest.approx(cash + 20.0)
    assert broker.state(at(5)).cash == pytest.approx(cash + 20.0)  # una sola vez


def test_late_published_split_is_applied_on_ex_date_without_fake_crash() -> None:
    broker = make(SPLIT_BARS, [split(3, 4.0, available=at(4) + timedelta(hours=1))])
    broker.submit(verdict(AAPL, Direction.LONG, 100), at(0))
    broker.fills(at(1))
    before = broker.state(at(2))
    after = broker.state(at(3))
    assert after.positions[0].quantity == 400
    assert after.equity / before.equity - 1 > -0.02  # sin desplome falso del −75 % de la posición


def test_buy_after_late_published_split_works() -> None:
    broker = make(SPLIT_BARS, [split(3, 4.0, available=at(4) + timedelta(hours=1))])
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(3))  # decidida ya con precios post-split
    (fill,) = broker.fills(at(4))
    assert fill.quantity == 10
    assert broker.state(at(4) + timedelta(hours=2)).positions[0].quantity == 10


def test_valuation_between_ex_date_and_first_new_bar() -> None:
    """Entre el ex-date y la primera vela posterior, el último cierre conocido es pre-split: se convierte."""
    broker = make(SPLIT_BARS, [split(3, 4.0)])
    broker.submit(verdict(AAPL, Direction.LONG, 100), at(0))
    broker.fills(at(1))
    before = broker.state(at(2))
    window = broker.state(ex(3) + timedelta(hours=1))
    (pos,) = window.positions
    assert pos.quantity == 400
    assert pos.last_price == pytest.approx(102.0)  # 408 / 4
    assert window.equity == pytest.approx(before.equity)
    assert window.peak_equity == pytest.approx(before.peak_equity)


def test_dividend_valuation_between_ex_date_and_first_new_bar() -> None:
    bars = series(AAPL, [(100.0, 100.0), (100.0, 100.0), (100.0, 100.0), (98.0, 98.0)])
    broker = make(bars, [dividend(3, 2.0)])
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    broker.fills(at(1))
    before = broker.state(at(2))
    window = broker.state(ex(3) + timedelta(hours=1))
    assert window.positions[0].last_price == pytest.approx(98.0)
    assert window.equity == pytest.approx(before.equity)  # el dividendo no se cuenta dos veces


def test_split_added_after_the_fact_with_later_fills_raises() -> None:
    source = MemoryCorporateActions()
    store = BarStore(MemoryBackend())
    store.write(SPLIT_BARS)
    broker = SimBroker(PointInTimeReader(store), NO_COSTS, initial_cash=CASH, actions=source)
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    broker.fills(at(1))
    broker.submit(verdict(AAPL, Direction.LONG, 5), at(3))
    broker.fills(at(4))  # compra tras el ex-date sin saber nada del split
    source.add([split(3, 4.0)])  # alguien lo añade a mano después
    with pytest.raises(CorporateActionError, match="reconstruir"):
        broker.state(at(4) + timedelta(hours=2))


def test_split_added_after_the_fact_without_position_at_ex_is_ignored() -> None:
    source = MemoryCorporateActions()
    store = BarStore(MemoryBackend())
    store.write(SPLIT_BARS)
    broker = SimBroker(PointInTimeReader(store), NO_COSTS, initial_cash=CASH, actions=source)
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(3))
    broker.fills(at(4))
    source.add([split(3, 4.0)])
    assert broker.state(at(4) + timedelta(hours=2)).positions[0].quantity == 10


def test_announced_split_is_not_applied_before_ex_date() -> None:
    broker = make(SPLIT_BARS, [split(3, 4.0, available=at(0))])
    broker.submit(verdict(AAPL, Direction.LONG, 10), at(0))
    broker.fills(at(1))
    assert broker.state(at(2)).positions[0].quantity == 10
    assert broker.state(ex(3)).positions[0].quantity == 40


def test_crypto_and_no_actions_behave_as_before() -> None:
    bars = series(BTC, [(100.0, 100.0), (101.0, 102.0)])
    store = BarStore(MemoryBackend())
    store.write(bars)
    with_source = SimBroker(PointInTimeReader(store), NO_COSTS, initial_cash=CASH, actions=MemoryCorporateActions())
    without = SimBroker(PointInTimeReader(store), NO_COSTS, initial_cash=CASH)
    for broker in (with_source, without):
        broker.submit(verdict(BTC, Direction.LONG, 0.5), at(0))
    assert with_source.fills(at(1)) == without.fills(at(1))
    assert with_source.state(at(1)) == without.state(at(1))


def test_fractional_approved_quantity_untouched_without_split() -> None:
    fractional = QuantityRules(by_symbol={(AssetClass.STOCK, "AAPL"): QuantityRule(step=0.5, min_quantity=0.5)})
    broker = make(SPLIT_BARS, [], fractional)
    broker.submit(verdict(AAPL, Direction.LONG, 2.5), at(0))  # acciones fraccionadas configuradas
    (fill,) = broker.fills(at(1))
    assert fill.quantity == 2.5


def test_simbroker_refuses_adjusted_reader() -> None:
    store = BarStore(MemoryBackend())
    adjusted = PointInTimeReader(store, adjusted=True, actions=MemoryCorporateActions())
    with pytest.raises(ValueError, match="SIN ajustar"):
        SimBroker(adjusted, NO_COSTS, initial_cash=CASH)


def test_short_reverse_split_pays_its_fraction_in_cash() -> None:
    """Revisión adversarial: con un corto, la fracción que no llega al paso se RECOMPRA en efectivo (resta cash)."""
    bars = series(AAPL, [(2.0, 2.0), (2.0, 2.0), (2.0, 2.0), (20.0, 20.0)])
    broker = make(bars, [split(3, 0.1)])
    broker.submit(verdict(AAPL, Direction.SHORT, 15), at(0))
    broker.fills(at(1))
    before = broker.state(at(2))
    state = broker.state(at(3))
    (pos,) = state.positions
    assert pos.quantity == -1  # −15 antiguas = −1,5 nuevas → −1
    assert state.cash == pytest.approx(before.cash - 0.5 * 20.0)
    assert state.equity == pytest.approx(before.equity)  # el split no crea ni destruye valor


def test_split_rounds_to_the_configured_lot_step() -> None:
    """Revisión adversarial (PR 15 + PR 24): el split redondea al paso configurado del símbolo, no a 1 unidad;
    la posición y la orden pendiente que cruza el split quedan en múltiplos del paso y el resto va a efectivo."""
    lots = QuantityRules(by_symbol={(AssetClass.STOCK, "AAPL"): QuantityRule(step=10.0, min_quantity=10.0)})
    bars = series(AAPL, [(30.0, 30.0), (30.0, 30.0), (30.0, 30.0), (20.0, 20.0), (20.0, 20.0)])
    broker = make(bars, [split(3, 1.5)], lots)
    broker.submit(verdict(AAPL, Direction.LONG, 30), at(0))
    broker.fills(at(1))
    before = broker.state(at(2))
    broker.submit(verdict(AAPL, Direction.LONG, 30), at(2))  # cruza el split: 45 → 40
    (fill,) = broker.fills(at(3))
    assert fill.quantity == 40
    state = broker.state(at(3))
    (pos,) = state.positions
    assert pos.quantity == 40 + 40  # 30 × 1,5 = 45 → 40 (5 en efectivo) + la orden convertida
    assert state.cash == pytest.approx(before.cash + 5 * 20.0 - 40 * 20.0)


def test_cash_in_lieu_al_ultimo_cierre_antes_del_ex_date_aunque_no_hubo_state() -> None:
    """Revisión: la fracción se paga al último cierre anterior al ex-date, no a la apertura de la compra (que es
    el ``last_price`` si no hubo ningún ``state`` entre la compra y el split)."""
    bars = series(AAPL, [(2.0, 2.0), (2.0, 2.0), (3.0, 3.0), (30.0, 30.0)])
    broker = make(bars, [split(3, 0.1)])
    broker.submit(verdict(AAPL, Direction.LONG, 15), at(0))
    broker.fills(at(1))  # compra 15 a 2
    broker.fills(at(3))  # sin state(2): el último cierre antes del ex-date (3) solo está en el lector
    state = broker.state(at(3))
    assert state.positions[0].quantity == 1.0
    assert state.cash == pytest.approx(CASH - 15 * 2.0 + 0.5 * 30.0)  # 0,5 acciones nuevas × (3 × 10)


def test_contra_split_por_debajo_del_minimo_de_orden_conserva_la_posicion() -> None:
    """Revisión: el mínimo es de órdenes, no de posiciones; tras el split solo se redondea al paso."""
    bars = series(AAPL, [(2.0, 2.0), (2.0, 2.0), (2.0, 2.0), (20.0, 20.0)])
    rules = QuantityRules(by_symbol={(AssetClass.STOCK, "AAPL"): QuantityRule(step=1.0, min_quantity=10.0)})
    broker = make(bars, [split(3, 0.1)], rules)
    broker.submit(verdict(AAPL, Direction.LONG, 35), at(0))
    broker.fills(at(1))
    state = broker.state(at(3))
    assert [p.quantity for p in state.positions] == [3.0]
    assert state.cash == pytest.approx(CASH - 35 * 2.0 + 0.5 * 20.0)
