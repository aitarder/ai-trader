"""Tests del director v2 (bloque S9): salida por tiempo, abstención, régimen y grupos de I4."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from core.contracts import Direction, Horizon, Instrument, LookAheadError, MarketEvent
from engine.state import EngineState, load_state, save_state
from portfolio.director import EntryMemory, VotingDirector
from portfolio.params import CorrelationGroup, load_params
from portfolio.voting import tally
from tests.helpers_portfolio import NOW, FakeCosts, params, position, sig, state
from tests.helpers_strategies import FakeReader, geometric, make_bars, stock

AAA = stock("AAA")
L, S, F = Direction.LONG, Direction.SHORT, Direction.FLAT
NO_GROUPS: tuple[CorrelationGroup, ...] = ()


def reader(days_after: int = 0) -> FakeReader:
    """Velas diarias de AAA hasta ``NOW + days_after``."""
    n = 300 + days_after
    return FakeReader({AAA: make_bars(AAA, geometric(100.0, 0.01, n), NOW - timedelta(days=299))})


def regime_event(direction: Direction, at: timedelta = timedelta(0)) -> MarketEvent:
    return MarketEvent(f"reg-{direction.value}", NOW - at, "regimen", (), 0.5, direction, 0.5, 0.5, "régimen")


# --- configuración ---------------------------------------------------------------------------------------------


def test_example_config_v2_values() -> None:
    p = load_params()
    assert p.abstain_zero_confidence is False  # DECISIÓN pendiente: por defecto, la regla de S2 tal cual
    assert p.time_exit_enabled and p.time_exit_multiple == 2
    assert p.max_holding_bars["seasonality_v1"] == 4
    assert p.regime_multipliers[S]["mean_reversion_v1"] == 1.25 and p.regime_base_risk[S] == 0.5


def test_missing_v2_sections_keep_v1_behaviour() -> None:
    p = params(time_exit=None, regime=None, abstain_zero_confidence=False)
    assert not p.time_exit_enabled and p.regime_multipliers == {}


def test_regime_cannot_raise_base_risk() -> None:
    with pytest.raises(ValueError):
        params(regime={"risk_on": {"base_risk_multiplier": 1.5}})


# --- abstención ------------------------------------------------------------------------------------------------


def test_abstention_is_off_by_default_and_configurable() -> None:
    votes = [sig("a", AAA, L, 1.0, 0.5)] + [sig(f"x{i}", AAA, F, 0.0, 0.0) for i in range(9)]
    assert tally(votes, NO_GROUPS).score == pytest.approx(0.05)
    assert tally(votes, NO_GROUPS, abstain_zero_confidence=True).score == pytest.approx(0.5)
    # un FLAT con confianza > 0 es un FLAT de verdad: sigue contando
    real_flat = [sig("a", AAA, L, 1.0, 0.5), sig("b", AAA, F, 0.0, 0.5)]
    assert tally(real_flat, NO_GROUPS, abstain_zero_confidence=True).score == pytest.approx(0.25)


def test_only_abstentions_give_zero_score() -> None:
    assert tally([sig("x", AAA, F, 0.0, 0.0)], NO_GROUPS, abstain_zero_confidence=True).score == 0.0


# --- régimen ---------------------------------------------------------------------------------------------------


def test_multipliers_change_group_weights() -> None:
    votes = [sig("trend_v1", AAA, L), sig("mean_reversion_v1", AAA, S)]
    assert tally(votes, NO_GROUPS).score == pytest.approx(0.0)
    on = tally(votes, NO_GROUPS, multipliers={"trend_v1": 1.25, "mean_reversion_v1": 0.75})
    assert on.score == pytest.approx((1.25 - 0.75) / 2.0)


def test_risk_off_halves_base_risk_and_risk_on_changes_nothing_with_one_group() -> None:
    p = replace(params(), time_exit_enabled=False)
    signals = [sig("trend_v1", AAA, L), sig("momentum_v1", AAA, L)]
    neutral = VotingDirector(reader(), FakeCosts(), p).propose(AAA, signals, [], state(), NOW)
    off = VotingDirector(reader(), FakeCosts(), p).propose(AAA, signals, [regime_event(S)], state(), NOW)
    on = VotingDirector(reader(), FakeCosts(), p).propose(AAA, signals, [regime_event(L)], state(), NOW)
    assert neutral is not None and off is not None and on is not None
    assert off.proposed_fraction == pytest.approx(neutral.proposed_fraction * 0.5)
    assert on.proposed_fraction == pytest.approx(neutral.proposed_fraction)


def test_old_or_other_events_are_neutral_and_future_one_raises() -> None:
    p = params()
    signals = [sig("trend_v1", AAA, L), sig("momentum_v1", AAA, L)]
    neutral = VotingDirector(reader(), FakeCosts(), p).propose(AAA, signals, [], state(), NOW)
    old = regime_event(S, timedelta(days=11))
    other = replace(regime_event(S), category="miedo")
    same = VotingDirector(reader(), FakeCosts(), p).propose(AAA, signals, [old, other], state(), NOW)
    assert neutral is not None and same is not None
    assert same.proposed_fraction == pytest.approx(neutral.proposed_fraction)
    future = regime_event(S, timedelta(seconds=-1))
    with pytest.raises(LookAheadError):
        VotingDirector(reader(), FakeCosts(), p).propose(AAA, signals, [future], state(), NOW)


def test_latest_regime_event_wins() -> None:
    p = params()
    signals = [sig("trend_v1", AAA, L), sig("momentum_v1", AAA, L)]
    events = [regime_event(L, timedelta(days=1)), regime_event(S)]
    off = VotingDirector(reader(), FakeCosts(), p).propose(AAA, signals, events, state(), NOW)
    base = VotingDirector(reader(), FakeCosts(), p).propose(AAA, signals, [], state(), NOW)
    assert off is not None and base is not None
    assert off.proposed_fraction == pytest.approx(base.proposed_fraction * 0.5)


# --- salida por tiempo -----------------------------------------------------------------------------------------


def open_then(director: VotingDirector, opening: list, days: int, later: list) -> object:  # type: ignore[type-arg]
    entry = director.propose(AAA, opening, [], state(), NOW)
    assert entry is not None and entry.direction is L
    held = replace(state(position(AAA, 10)), as_of=NOW + timedelta(days=days))
    return director.propose(AAA, later, [], held, NOW + timedelta(days=days))


def short_signals(direction: Direction) -> list:  # type: ignore[type-arg]
    return [sig("mean_reversion_v1", AAA, direction, 1.0, 1.0 if direction is L else 0.0, Horizon.SHORT)]


def test_time_exit_after_two_horizons_when_openers_stop_voting() -> None:
    d = VotingDirector(reader(20), FakeCosts(), params())
    # SHORT = 5 velas × 2 = 10: a las 9 velas no sale, a las 10 sí
    assert open_then(d, short_signals(L), 9, short_signals(F)) is None
    d = VotingDirector(reader(20), FakeCosts(), params())
    out = open_then(d, short_signals(L), 10, short_signals(F))
    assert out is not None and out.direction is F  # type: ignore[attr-defined]
    assert "salida por tiempo" in out.reason and "mean_reversion_v1" in out.reason  # type: ignore[attr-defined]


def test_no_time_exit_while_openers_still_vote_in_favour() -> None:
    d = VotingDirector(reader(30), FakeCosts(), params())
    assert open_then(d, short_signals(L), 25, short_signals(L)) is None


def test_other_strategies_in_favour_do_not_keep_a_short_trade_open() -> None:
    d = VotingDirector(reader(20), FakeCosts(), params())
    later = short_signals(F) + [sig("trend_v1", AAA, L, 0.1, 0.5)]
    out = open_then(d, short_signals(L), 10, later)
    assert out is not None and out.direction is F  # type: ignore[attr-defined]


def test_per_strategy_max_holding_bars() -> None:
    p = replace(params(), max_holding_bars={"mean_reversion_v1": 3})
    d = VotingDirector(reader(20), FakeCosts(), p)
    assert open_then(d, short_signals(L), 3, short_signals(F)) is not None


def test_time_exit_disabled() -> None:
    p = replace(params(), time_exit_enabled=False)
    d = VotingDirector(reader(30), FakeCosts(), p)
    assert open_then(d, short_signals(L), 25, short_signals(F)) is None


def test_unknown_entry_counts_from_first_sight() -> None:
    d = VotingDirector(reader(60), FakeCosts(), params())
    held = state(position(AAA, 10))
    assert d.propose(AAA, [sig("x", AAA, F, 0.0, 0.0)], [], held, NOW) is None  # primera vez: empieza a contar
    later = NOW + timedelta(days=39)  # MEDIUM (20) × 2 = 40 → aún no
    assert d.propose(AAA, [], [], replace(held, as_of=later), later) is None
    later = NOW + timedelta(days=40)
    out = d.propose(AAA, [], [], replace(held, as_of=later), later)
    assert out is not None and out.direction is F and "ninguna estrategia" in out.reason


def test_memory_survives_restart() -> None:
    d = VotingDirector(reader(20), FakeCosts(), params())
    assert d.propose(AAA, short_signals(L), [], state(), NOW) is not None
    held = state(position(AAA, 10))
    assert d.propose(AAA, short_signals(L), [], held, NOW) is None
    restarted = VotingDirector(reader(20), FakeCosts(), params())
    restarted.load_dict(d.to_dict())
    later = NOW + timedelta(days=10)
    out = restarted.propose(AAA, short_signals(F), [], replace(held, as_of=later), later)
    assert out is not None and out.direction is F


def test_closing_forgets_the_entry() -> None:
    d = VotingDirector(reader(20), FakeCosts(), params())
    assert d.propose(AAA, short_signals(L), [], state(), NOW) is not None
    d.propose(AAA, short_signals(L), [], state(position(AAA, 10)), NOW)
    d.propose(AAA, [], [], state(), NOW)  # sin posición: se olvida
    assert d.to_dict()["open"] == []


def test_instrument_round_trip_in_memory() -> None:
    eur = Instrument("SAN", stock("SAN").asset_class, "EUR", "BME")
    d = VotingDirector(reader(), FakeCosts(), params())
    d._pending[eur] = EntryMemory(NOW, L, Horizon.SHORT, ("a",))
    again = VotingDirector(reader(), FakeCosts(), params())
    again.load_dict(d.to_dict())
    assert eur in again._pending


def test_engine_state_keeps_director_memory(tmp_path: Path) -> None:
    d = VotingDirector(reader(20), FakeCosts(), params())
    assert d.propose(AAA, short_signals(L), [], state(), NOW) is not None
    saved = EngineState(allocated_capital=10_000.0, director=d.to_dict())
    save_state(saved, tmp_path / "s.json")
    loaded = load_state(tmp_path / "s.json")
    assert loaded is not None and loaded.director == d.to_dict()
