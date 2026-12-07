"""Tests de deslistados en el motor (bloque S13): de punta a punta con el simulador y el evento de C17."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from core.contracts import Bar, Instrument
from data.delisting import DelistingEvent, delisting_event
from data.universe import Listing, MemoryUniverse
from engine.backtest import BacktestResult, run_backtest
from engine.delisting import MemoryDelistings, UniverseDelistings, describe, is_known, settlement_price
from tests.helpers_engine import T0, make_bars, memory_reader, random_walk, stock

UNIVERSE = [stock(s) for s in ("AAA", "BBB", "CCC")]
N = 420
START = T0 + timedelta(days=170)
END = T0 + timedelta(days=N + 5)
CAPITAL = 1_000_000.0
AAA = UNIVERSE[0]
LAST = 229  # último día de cotización de AAA (tiene posición abierta en ese momento con esta semilla)
DEFAULTS = {"NASDAQ": -0.55, "NYSE": -0.30, "default": -0.55}


class ZeroCosts:
    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        return 0.0


def market(*, cut: bool) -> list[Bar]:
    bars = [
        b
        for i, inst in enumerate(UNIVERSE)
        for b in make_bars(inst, random_walk(N, seed=11 + i, drift=(0.002, -0.0015, 0.001)[i], vol=0.02))
    ]
    if cut:
        bars = [b for b in bars if not (b.instrument == AAA and b.timestamp > T0 + timedelta(days=LAST))]
    return bars


def last_day() -> date:
    return (T0 + timedelta(days=LAST)).date()


def event(reason: str = "quiebra", **kw: float) -> DelistingEvent:
    listing = Listing("aaa-1", AAA, T0.date(), last_day(), reason)
    return delisting_event(listing, DEFAULTS, **kw)


def backtest(source: MemoryDelistings | None) -> BacktestResult:
    return run_backtest(
        base_reader=memory_reader(market(cut=True)),
        universe=UNIVERSE,
        start=START,
        end=END,
        capital=CAPITAL,
        costs=ZeroCosts(),
        delistings=source,
    )


@pytest.fixture(scope="module")
def delisted() -> BacktestResult:
    return backtest(MemoryDelistings([event()]))


@pytest.fixture(scope="module")
def ignored() -> BacktestResult:
    return backtest(None)


def held_at_delisting(result: BacktestResult) -> float:
    cutoff = T0 + timedelta(days=LAST + 1)
    return sum(f.quantity for f in result.fills if f.instrument == AAA and f.filled_at < cutoff)


def test_scenario_has_open_position_at_delisting(ignored: BacktestResult) -> None:
    assert held_at_delisting(ignored) > 0


def test_position_closed_at_last_price_with_default_return(delisted: BacktestResult) -> None:
    held = held_at_delisting(delisted)
    after = [f for f in delisted.fills if f.instrument == AAA and f.filled_at > T0 + timedelta(days=LAST)]
    assert len(after) == 1
    last_close = next(b.close for b in reversed(market(cut=True)) if b.instrument == AAA)
    assert after[0].quantity == -held
    assert after[0].price == pytest.approx(last_close * 0.70)  # NYSE: −30 % PROVISIONAL
    assert after[0].costs == 0


def test_without_delisting_the_position_stays_open_forever(ignored: BacktestResult) -> None:
    sells = [f for f in ignored.fills if f.instrument == AAA and f.filled_at > T0 + timedelta(days=LAST)]
    assert sells == []  # el sesgo que S13 corrige: la caída final no aparece nunca


def test_no_decisions_on_delisted_asset(delisted: BacktestResult) -> None:
    late = [d for d in delisted.decisions if d.verdict.proposal.instrument == AAA and d.decided_at.date() > last_day()]
    assert late == []


def test_settlement_price_rules() -> None:
    assert settlement_price(event(), 10.0) == pytest.approx(7.0)
    assert settlement_price(event(last_price=12.0), 10.0) == pytest.approx(8.4)
    assert settlement_price(event(final_return=-1.0), 10.0) > 0  # −100 %: precio mínimo positivo
    takeover = event("compra")
    assert takeover.final_return is None and settlement_price(takeover, 10.0) == 10.0
    assert "falta el dato real" in describe(takeover) and "por defecto" in describe(event())


def test_point_in_time() -> None:
    on_last_day = datetime.combine(last_day(), datetime.min.time(), tzinfo=UTC) + timedelta(hours=23)
    assert not is_known(event(), on_last_day)
    assert is_known(event(), on_last_day + timedelta(hours=1))
    assert MemoryDelistings([event()]).delistings(as_of=on_last_day) == []


def test_universe_adapter_uses_c17() -> None:
    uni = MemoryUniverse([Listing("aaa-1", AAA, T0.date(), last_day(), "quiebra")])
    src = UniverseDelistings(uni, DEFAULTS)
    later = datetime.combine(last_day() + timedelta(days=1), datetime.min.time(), tzinfo=UTC)
    out = src.delistings(as_of=later)
    assert len(out) == 1 and out[0].final_return == -0.30 and out[0].return_is_estimated
