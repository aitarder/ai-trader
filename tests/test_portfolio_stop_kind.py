"""Tipo de stop por operación (decisión #29, S15): regla del director, config y motivo en el diario."""

from __future__ import annotations

from typing import Any

import pytest

from core.config import load_config
from core.contracts import Direction, Horizon, StopKind
from portfolio.director import VotingDirector
from portfolio.params import params_from_dict
from portfolio.stops import StopPolicy, choose_stop_kind
from tests.helpers_portfolio import NOW, FakeCosts, params, sig, state
from tests.test_portfolio_director import AAA, all_long, bars_for, uptrend

L = Direction.LONG


def test_trend_votes_with_long_horizon_get_trailing() -> None:
    signals = [sig("trend_v1", AAA, L), sig("momentum_v1", AAA, L), sig("mean_reversion_v1", AAA, L, strength=0.2)]
    kind, why = choose_stop_kind(StopPolicy(), signals, L, Horizon.MEDIUM)
    assert kind is StopKind.TRAILING and "tendencia" in why


def test_short_horizon_gets_fixed_even_with_trend_votes() -> None:
    kind, why = choose_stop_kind(StopPolicy(), [sig("trend_v1", AAA, L)], L, Horizon.SHORT)
    assert kind is StopKind.FIXED and "short" in why


def test_non_trend_votes_get_fixed() -> None:
    signals = [sig("mean_reversion_v1", AAA, L), sig("trend_v1", AAA, L, strength=0.3)]
    kind, _ = choose_stop_kind(StopPolicy(), signals, L, Horizon.LONG)
    assert kind is StopKind.FIXED


def test_a_newer_version_of_a_trend_strategy_is_also_trend() -> None:
    """Si la validación aprueba ``trend_v2``, nadie la añade a la config: sus entradas perdían el stop trailing."""
    signals = [sig("trend_v2", AAA, L), sig("mean_reversion_v2", AAA, L, strength=0.3)]
    assert choose_stop_kind(StopPolicy(), signals, L, Horizon.MEDIUM)[0] is StopKind.TRAILING


def test_votes_against_do_not_count() -> None:
    signals = [sig("trend_v1", AAA, L), sig("mean_reversion_v1", AAA, Direction.SHORT, strength=1.0)]
    assert choose_stop_kind(StopPolicy(), signals, L, Horizon.LONG)[0] is StopKind.TRAILING


@pytest.mark.parametrize(("mode", "kind"), [("fixed", StopKind.FIXED), ("trailing", StopKind.TRAILING)])
def test_forced_modes_ignore_the_rule(mode: str, kind: StopKind) -> None:
    signals = [sig("mean_reversion_v1", AAA, L)]
    assert choose_stop_kind(StopPolicy(mode=mode), signals, L, Horizon.SHORT)[0] is kind


def test_choice_is_deterministic() -> None:
    signals = all_long()
    assert choose_stop_kind(StopPolicy(), signals, L, Horizon.MEDIUM) == choose_stop_kind(
        StopPolicy(), signals, L, Horizon.MEDIUM
    )


def test_invalid_mode_is_rejected() -> None:
    with pytest.raises(ValueError, match="mode"):
        StopPolicy(mode="raro")


def test_example_config_has_the_stop_kind_section() -> None:
    p = params()
    assert p.stop_policy.mode == "auto"
    assert p.stop_policy.trailing_horizons == {Horizon.MEDIUM, Horizon.LONG}
    assert "trend_v1" in p.stop_policy.trend_strategies


def test_config_without_the_section_uses_defaults() -> None:
    data: dict[str, Any] = load_config("portfolio")
    data["stop"] = {k: v for k, v in data["stop"].items() if k != "kind"}
    assert params_from_dict(data).stop_policy == StopPolicy()


def test_config_overrides_and_validates() -> None:
    p = params(stop={"kind": {"mode": "trailing", "trailing_horizons": ["long"], "trend_strategies": ["x_v1"]}})
    assert p.stop_policy == StopPolicy("trailing", frozenset({Horizon.LONG}), frozenset({"x_v1"}))
    with pytest.raises(ValueError, match="mode"):
        params(stop={"kind": {"mode": "a_veces"}})
    with pytest.raises(ValueError, match="sección"):
        params(stop={"kind": "trailing"})


def test_proposal_carries_the_kind_and_explains_it() -> None:
    director = VotingDirector(bars_for(uptrend()), FakeCosts(), params())
    proposal = director.propose(AAA, all_long(), [], state(), NOW)
    assert proposal is not None
    assert proposal.stop_kind is StopKind.TRAILING and "stop trailing" in proposal.reason


@pytest.mark.parametrize(("mode", "kind"), [("fixed", StopKind.FIXED), ("trailing", StopKind.TRAILING)])
def test_forced_mode_changes_only_the_kind(mode: str, kind: StopKind) -> None:
    auto = VotingDirector(bars_for(uptrend()), FakeCosts(), params()).propose(AAA, all_long(), [], state(), NOW)
    forced = VotingDirector(bars_for(uptrend()), FakeCosts(), params(stop={"kind": {"mode": mode}})).propose(
        AAA, all_long(), [], state(), NOW
    )
    assert auto is not None and forced is not None
    assert forced.stop_kind is kind
    assert (forced.stop_distance, forced.proposed_fraction, forced.probability) == (
        auto.stop_distance,
        auto.proposed_fraction,
        auto.probability,
    )


def test_close_proposals_keep_the_default_kind() -> None:
    from tests.helpers_portfolio import position

    director = VotingDirector(bars_for(uptrend()), FakeCosts(), params())
    against = [sig("trend_v1", AAA, Direction.SHORT), sig("momentum_v1", AAA, Direction.SHORT)]
    proposal = director.propose(AAA, against, [], state(position(AAA, 10)), NOW)
    assert proposal is not None and proposal.direction is Direction.FLAT
    assert proposal.stop_kind is StopKind.FIXED
