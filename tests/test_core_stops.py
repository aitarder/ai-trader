"""Trailing que se acerca al precio según crece la ganancia (decisión #60): fórmula, motor, simulador e IBKR."""

from __future__ import annotations

import random
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from backtest_and_sim.sim_broker import _StopOrder
from core.contracts import Direction, StopKind
from core.stops import TrailTighten
from engine.state import StopInfo
from execution.ibkr_client import OrderStatus
from execution.ledger import StopSpec, _stop_in, _stop_out
from portfolio.params import load_params
from portfolio.trade_plan import PartialExitConfig
from tests.helpers_engine import T0, make_bars
from tests.helpers_execution import SPY
from tests.test_engine_review import avail, sim_world
from tests.test_engine_stop_rules import AAA, _plan
from tests.test_execution_ibkr_stops import SPY_C, T2, T3, enter, live_stops, stop_world

T = TrailTighten()


def test_distance_goes_from_the_initial_one_to_half() -> None:
    assert T.distance(0.06, None, long=True) == 0.06
    for ratio, expected in ((0.9, 0.06), (1.06, 0.06), (1.12, 0.045), (1.18, 0.03), (1.9, 0.03)):
        assert T.distance(0.06, ratio, long=True) == pytest.approx(expected)
    assert T.distance(0.06, 0.88, long=False) == pytest.approx(0.045)
    assert T.distance(0.008, 1.5, long=True) == 0.005  # nunca más cerca del 0,5 %
    assert T.distance(0.004, 1.5, long=True) == 0.004  # ni más lejos que el inicial


@pytest.mark.parametrize(
    "bad", [{"start_r": 3.0}, {"end_fraction": 0.0}, {"min_distance": 0.0}, {"end_r": float("nan")}]
)
def test_bad_values_are_rejected(bad: dict[str, float]) -> None:
    with pytest.raises(ValueError):
        TrailTighten(**bad)


def test_the_level_never_goes_back_and_all_three_agree() -> None:
    rng = random.Random(7)
    for direction in (Direction.LONG, Direction.SHORT):
        long = direction is Direction.LONG
        for _ in range(200):
            initial, price, level = rng.uniform(0.006, 0.3), 1.0, None
            info = StopInfo(direction, initial, StopKind.TRAILING, None, True, T)
            spec = StopSpec(initial, True, True, None, T)
            for _ in range(40):
                price *= rng.uniform(0.95, 1.05)
                info, spec = info.advanced(1.0, price), spec.advanced(price, long=long)
                now = info.level(1.0)
                assert now == pytest.approx(spec.level(1.0, long=long))
                assert level is None or (now >= level - 1e-12 if long else now <= level + 1e-12)
                level = now


def test_config_and_saved_state() -> None:
    raw = {"enabled": True, "tighten": {"enabled": True, "end_r": 4.0}}
    assert PartialExitConfig.from_dict(raw).tighten == TrailTighten(end_r=4.0)
    assert PartialExitConfig.from_dict({"enabled": True}).tighten is None
    assert PartialExitConfig.from_dict({"enabled": True, "tighten": {"enabled": False}}).tighten is None
    spec = StopSpec(0.05, True, True, 1.2, T)
    assert _stop_in(_stop_out(spec)) == spec
    old = _stop_out(spec)
    del old["tighten"]
    assert _stop_in(old).tighten is None  # libro de una versión anterior
    assert _StopOrder(0.05, True, 1.0, T0).tighten is None


@pytest.mark.parametrize("on", [True, False])
def test_engine_and_simulator_sell_closer_to_the_top(on: bool) -> None:
    # Entra a 100, +1R a 106 (vende la mitad), sube a 114 (+2,8R) y cae a 107.
    closes = [100.0] * 5 + [106.0, 110.0, 114.0, 114.0, 107.0, 107.0]
    engine, broker, journal = sim_world(
        make_bars(AAA, closes), {T0 + timedelta(days=3): Direction.LONG}, [AAA], broker_stops=True
    )
    engine.director.plans = {AAA: _plan(True)}  # type: ignore[attr-defined]
    cfg = PartialExitConfig(enabled=True, trail_after_first=True, tighten=T if on else None)
    engine.director.params = replace(load_params(), partial_exits=cfg)  # type: ignore[attr-defined]
    for i in range(8):
        engine.step(avail(i))
    _, _, sim_level = broker.stop_orders[AAA]
    backup = engine.stops[AAA].level(100.0)
    for i in range(8, len(closes)):
        engine.step(avail(i))
    stop = journal.fills[-1]
    assert (sim_level > 110.0 and backup > 110.0) is on
    assert (stop.price > 109.5) is on  # sin estrecharse sale cerca de 108,3
    assert any("más cerca del precio" in n.message for n in journal.notes) is on


def _trailing(tmp: Path | None = None):  # type: ignore[no-untyped-def]
    broker, client = stop_world(tmp=tmp) if tmp else stop_world()
    enter(broker, client, kind=StopKind.TRAILING)
    assert broker.trail_stop(SPY)
    broker.tighten_trail(SPY, T)
    return broker, client


def test_ibkr_replaces_the_trail_as_the_gain_grows_and_keeps_only_one() -> None:
    """Largo a 100 con trailing del 5 %: a 110 (+2R) toca el 3,75 %."""
    broker, client = _trailing()
    sent = len(client.placed)
    client.prices[SPY_C.key] = 105.5  # +1,1R: casi no cambia, no se toca la orden
    broker.state(T2)
    broker.state(T2)
    assert len(client.placed) == sent
    client.prices[SPY_C.key] = 110.0
    broker.state(T2)
    broker.state(T2)
    broker.state(T3)
    stop = client.placed[-1]
    assert (stop.order_type, stop.trailing_percent, stop.trail_stop_price) == ("TRAIL", 3.75, 105.88)
    assert len(live_stops(broker)) == 1
    placed = len(client.placed)
    client.prices[SPY_C.key] = 107.0  # baja: ni se aleja ni se repone
    broker.state(T3)
    broker.state(T3)
    assert len(client.placed) == placed


def test_ibkr_tightening_survives_a_restart(tmp_path: Path) -> None:
    _, client = _trailing(tmp_path)
    again, _ = stop_world(client, tmp=tmp_path)
    client.prices[SPY_C.key] = 120.0
    for _ in range(3):
        again.state(T3)
    assert (client.placed[-1].trailing_percent, client.placed[-1].trail_stop_price) == (2.5, 117.0)
    client.finish(client.last_ref(), OrderStatus.CANCELLED)
    again.fills(T3)
    assert client.placed[-1].trail_stop_price == 117.0


def test_ibkr_does_nothing_with_a_fixed_stop() -> None:
    broker, client = stop_world()
    enter(broker, client, kind=StopKind.FIXED)
    broker.tighten_trail(SPY, T)
    client.prices[SPY_C.key] = 130.0
    sent = len(client.placed)
    broker.state(T2)
    broker.state(T3)
    assert len(client.placed) == sent
