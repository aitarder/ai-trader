"""Stop vivo en el simulador (decisión #29, S15): nivel fijo y trailing, gap, orden dentro de la vela y splits."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from backtest_and_sim.sim_broker import SimBroker
from core.contracts import Bar, Direction, Instrument, StopKind
from data.corporate_actions import ActionKind, CorporateAction, MemoryCorporateActions
from data.store import BarStore, MemoryBackend, PointInTimeReader
from risk.quantity import QuantityRules
from tests.helpers_backtest_and_sim import AAPL, DAY, T0, FakeCosts, SpyReader, at, verdict

CASH = 100_000.0
NO_COSTS = FakeCosts(rate=0.0, fixed=0.0)
FIXED, TRAILING = StopKind.FIXED, StopKind.TRAILING


def candle(i: int, open_: float, high: float, low: float, close: float, inst: Instrument = AAPL) -> Bar:
    ts = T0 + i * DAY
    return Bar(inst, ts, ts, open_, high, low, close, 1e6)


def flat(i: int, price: float = 100.0) -> Bar:
    return candle(i, price, price, price, price)


def make(bars: list[Bar], *, stops: bool = True, costs: FakeCosts = NO_COSTS) -> SimBroker:
    return SimBroker(SpyReader({AAPL: bars}), costs, initial_cash=CASH, broker_stops=stops)


def enter(
    broker: SimBroker, quantity: float = 10, *, direction: Direction = Direction.LONG, kind: StopKind = FIXED
) -> None:
    broker.submit(verdict(AAPL, direction, quantity, stop_distance=0.05, stop_kind=kind), at(0))


def test_fixed_stop_fills_at_the_level_when_the_range_touches_it() -> None:
    broker = make([flat(0), flat(1), candle(2, 100, 101, 94, 96)])
    enter(broker)
    assert [f.quantity for f in broker.fills(at(1))] == [10]
    (fill,) = broker.fills(at(2))
    assert (fill.quantity, fill.price, fill.filled_at) == (-10, 95.0, at(2))
    assert broker.state(at(2)).positions == ()
    assert broker.state(at(2)).cash == pytest.approx(CASH - 10 * 100 + 10 * 95)


def test_stop_with_gap_fills_at_the_open() -> None:
    broker = make([flat(0), flat(1), candle(2, 90, 92, 88, 91)])
    enter(broker)
    broker.fills(at(1))
    (fill,) = broker.fills(at(2))
    assert fill.price == 90.0  # abre por debajo del stop: no se llega a 95


def test_no_fill_while_the_range_stays_above_the_level() -> None:
    broker = make([flat(0), flat(1), candle(2, 100, 103, 95.5, 99), candle(3, 99, 100, 96, 97)])
    enter(broker)
    broker.fills(at(1))
    assert broker.fills(at(2)) == [] and broker.fills(at(3)) == []
    assert broker.state(at(3)).positions[0].quantity == 10


def test_stop_can_fire_on_the_entry_candle_itself() -> None:
    broker = make([flat(0), candle(1, 100, 100, 94, 96)])
    enter(broker)
    entry, stop = broker.fills(at(1))
    assert (entry.quantity, entry.price) == (10, 100.0)
    assert (stop.quantity, stop.price, stop.filled_at) == (-10, 95.0, at(1))


def test_stop_pays_costs_like_any_other_fill() -> None:
    costs = FakeCosts(rate=0.001, fixed=1.0)
    broker = make([flat(0), flat(1), candle(2, 100, 100, 94, 96)], costs=costs)
    enter(broker)
    broker.fills(at(1))
    (fill,) = broker.fills(at(2))
    assert fill.costs == pytest.approx(1.0 + 0.001 * 10 * 95.0)
    assert costs.calls[-1] == (AAPL, -10, 95.0)


def test_trailing_stop_follows_the_best_price() -> None:
    bars = [flat(0), flat(1), candle(2, 100, 120, 100, 118), candle(3, 118, 119, 112, 113)]
    broker = make(bars)
    enter(broker, kind=TRAILING)
    broker.fills(at(1))
    assert broker.fills(at(2)) == []
    assert broker.stop_orders[AAPL][0] is TRAILING
    assert broker.stop_orders[AAPL][2] == pytest.approx(120 * 0.95)
    (fill,) = broker.fills(at(3))
    assert fill.price == pytest.approx(114.0)  # 120 × 0,95: un stop fijo (95) no habría saltado


def test_fixed_stop_does_not_follow_the_price() -> None:
    bars = [flat(0), flat(1), candle(2, 100, 120, 100, 118), candle(3, 118, 119, 112, 113)]
    broker = make(bars)
    enter(broker, kind=FIXED)
    broker.fills(at(1))
    assert broker.fills(at(2)) == [] and broker.fills(at(3)) == []


def test_the_high_of_a_candle_only_moves_the_level_for_the_next_ones() -> None:
    """Dentro de una vela no se sabe si el máximo llegó antes que el mínimo: con máximo 120 y mínimo 100 el stop
    trailing (nivel 114 si el máximo fuera anterior) no salta en esa misma vela."""
    broker = make([flat(0), flat(1), candle(2, 100, 120, 100, 100)])
    enter(broker, kind=TRAILING)
    broker.fills(at(1))
    assert broker.fills(at(2)) == []


def test_short_stop_goes_up_and_gaps_the_other_way() -> None:
    broker = make([flat(0), flat(1), candle(2, 100, 106, 99, 104)])
    enter(broker, direction=Direction.SHORT)
    broker.fills(at(1))
    (fill,) = broker.fills(at(2))
    assert (fill.quantity, fill.price) == (10, 105.0)
    gap = make([flat(0), flat(1), candle(2, 108, 109, 107, 108)])
    enter(gap, direction=Direction.SHORT)
    gap.fills(at(1))
    assert gap.fills(at(2))[0].price == 108.0


def test_short_trailing_follows_the_lowest_price() -> None:
    bars = [flat(0), flat(1), candle(2, 100, 100, 80, 82), candle(3, 82, 86, 81, 85)]
    broker = make(bars)
    enter(broker, direction=Direction.SHORT, kind=TRAILING)
    broker.fills(at(1))
    broker.fills(at(2))
    (fill,) = broker.fills(at(3))
    assert fill.price == pytest.approx(84.0)  # 80 × 1,05


def test_a_pending_flat_executes_at_the_open_before_the_stop_of_that_candle() -> None:
    broker = make([flat(0), flat(1), candle(2, 99, 100, 90, 92)])
    enter(broker)
    broker.fills(at(1))
    broker.submit(verdict(AAPL, Direction.FLAT, 10), at(1))
    (fill,) = broker.fills(at(2))
    assert fill.price == 99.0 and broker.fills(at(2)) == []  # el stop no duplica el cierre
    assert broker.stop_orders == {}


def test_a_stop_already_fired_makes_the_late_flat_a_no_op() -> None:
    bars = [flat(0), flat(1), candle(2, 100, 100, 90, 92), flat(3, 92)]
    broker = make(bars)
    enter(broker)
    broker.fills(at(1))
    broker.submit(verdict(AAPL, Direction.FLAT, 10), at(2))  # el motor decide con la vela 2... que la publicó tarde
    fills = broker.fills(at(3))
    assert [(f.quantity, f.price) for f in fills] == [(-10, 95.0)]  # solo el stop, sin segundo cierre


def test_catching_up_several_candles_fires_on_the_first_that_touches() -> None:
    bars = [flat(0), flat(1), candle(2, 100, 100, 94, 96), candle(3, 96, 97, 80, 85)]
    broker = make(bars)
    enter(broker)
    broker.fills(at(1))
    (fill,) = broker.fills(at(3))
    assert (fill.price, fill.filled_at) == (95.0, at(2))


def test_fills_come_out_in_chronological_order() -> None:
    bars = [flat(0), candle(1, 100, 100, 100, 100), candle(2, 100, 100, 94, 95)]
    broker = make(bars)
    enter(broker)
    broker.submit(verdict(AAPL, Direction.LONG, 5), at(0))  # ignorada: ya hay una pendiente
    fills = broker.fills(at(2))
    assert [f.filled_at for f in fills] == sorted(f.filled_at for f in fills)
    assert [f.quantity for f in fills] == [10, -10]


def test_adding_to_the_position_replaces_the_stop_with_the_new_average() -> None:
    bars = [flat(0), flat(1), candle(2, 110, 110, 110, 110), candle(3, 110, 110, 100, 101)]
    broker = make(bars)
    enter(broker)
    broker.fills(at(1))
    broker.submit(verdict(AAPL, Direction.LONG, 10, stop_distance=0.1), at(1))
    broker.fills(at(2))
    # precio medio 105 y distancia 10 % → 94,5; la vela 3 no lo toca (mínimo 100)
    _, distance, level = broker.stop_orders[AAPL]
    assert distance == 0.1 and level == pytest.approx(94.5)
    assert broker.fills(at(3)) == []


def test_closing_by_flat_removes_the_stop() -> None:
    broker = make([flat(0), flat(1), flat(2), candle(3, 100, 100, 50, 60)])
    enter(broker)
    broker.fills(at(1))
    broker.submit(verdict(AAPL, Direction.FLAT, 10), at(1))
    broker.fills(at(2))
    assert broker.stop_orders == {}
    assert broker.fills(at(3)) == []


def test_kill_switch_keeps_the_stop_alive() -> None:
    broker = make([flat(0), flat(1), candle(2, 100, 100, 94, 96)])
    enter(broker)
    broker.fills(at(1))
    broker.configure(allocated_capital=CASH, kill_switch_active=True)
    assert broker.fills(at(2))[0].price == 95.0


def test_broker_stops_can_be_turned_off() -> None:
    broker = make([flat(0), flat(1), candle(2, 100, 100, 50, 60)], stops=False)
    enter(broker)
    broker.fills(at(1))
    assert broker.fills(at(2)) == [] and broker.stop_orders == {}


def test_stop_fill_is_in_the_history_and_the_equity_adds_up() -> None:
    broker = make([flat(0), flat(1), candle(2, 100, 100, 94, 96)])
    enter(broker)
    broker.fills(at(1))
    broker.state(at(1))
    broker.fills(at(2))
    state = broker.state(at(2))
    assert [f.quantity for f in broker.fill_history] == [10, -10]
    assert state.equity == pytest.approx(CASH - 10 * 5)


def test_pending_instruments_ignore_stops() -> None:
    broker = make([flat(0), flat(1)])
    enter(broker)
    broker.fills(at(1))
    assert broker.pending_instruments() == frozenset()  # el stop no es una orden "en curso" para el motor


def test_a_candle_unknown_yet_does_not_trigger_the_stop() -> None:
    late = Bar(AAPL, at(2), at(2) + DAY, 100, 100, 50, 60, 1e6)  # se publica un día tarde
    broker = make([flat(0), flat(1), late])
    enter(broker)
    broker.fills(at(1))
    assert broker.fills(at(2)) == []
    assert broker.fills(at(3))[0].price == 95.0


# ----------------------------------------------------------------------------------------------- con splits


def ex(i: int) -> datetime:
    return at(i) - timedelta(hours=12)


def with_split(bars: list[Bar], ratio: float, i: int) -> SimBroker:
    store = BarStore(MemoryBackend())
    store.write(bars)
    action = CorporateAction(AAPL, ActionKind.SPLIT, ex(i), ex(i), ratio)
    return SimBroker(
        PointInTimeReader(store),
        NO_COSTS,
        initial_cash=CASH,
        actions=MemoryCorporateActions([action]),
        quantity_rules=QuantityRules(),
    )


@pytest.mark.parametrize("ratio", [4.0, 0.1])
def test_a_split_does_not_fire_the_stop_and_the_level_follows_the_new_units(ratio: float) -> None:
    pre = [flat(0, 400), flat(1, 400), candle(2, 404, 405, 400, 404)]
    post = [flat(i, 404 / ratio) for i in (3, 4)]
    final = candle(5, 404 / ratio, 404 / ratio, 404 / ratio * 0.9, 404 / ratio * 0.92)
    broker = with_split([*pre, *post, final], ratio, 3)
    broker.submit(verdict(AAPL, Direction.LONG, 100, stop_distance=0.05), at(0))
    assert [f.quantity for f in broker.fills(at(1))] == [100]
    assert broker.fills(at(2)) == []
    assert broker.fills(at(4)) == []  # cruza el split sin falso disparo
    (pos,) = broker.state(at(4)).positions
    assert pos.quantity == pytest.approx(100 * ratio)
    (fill,) = broker.fills(at(5))
    assert fill.price == pytest.approx(400 / ratio * 0.95)  # el nivel sigue al precio medio ya convertido
    assert fill.quantity == pytest.approx(-100 * ratio)


def test_trailing_extreme_is_converted_by_the_split() -> None:
    bars = [flat(0, 400), flat(1, 400), candle(2, 400, 440, 400, 440), flat(3, 110), candle(4, 110, 110, 100, 101)]
    broker = with_split(bars, 4.0, 3)
    broker.submit(verdict(AAPL, Direction.LONG, 100, stop_distance=0.05, stop_kind=TRAILING), at(0))
    broker.fills(at(1))
    broker.fills(at(2))
    assert broker.fills(at(3)) == []
    (fill,) = broker.fills(at(4))
    assert fill.price == pytest.approx(110 * 0.95)  # máximo 440 / 4 = 110
