"""Tests del director de cartera (bloque S2): votación, Monte Carlo, stop y propuestas."""

from __future__ import annotations

import math
from datetime import timedelta

import pytest

from core.contracts import Direction, Horizon, Instrument, LookAheadError, MarketEvent, Signal
from core.interfaces import Director
from portfolio.director import VotingDirector
from portfolio.monte_carlo import simple_returns, simulate
from portfolio.params import CorrelationGroup, load_params
from portfolio.stops import atr, stop_distance
from portfolio.voting import group_weight, signal_vote, tally
from risk.quantity import QuantityRules
from tests.helpers_portfolio import NOW, FakeCosts, params, position, sig, state
from tests.helpers_strategies import FakeReader, geometric, make_bars, stock

AAA = stock("AAA")
BBB = stock("BBB")
L, S, F = Direction.LONG, Direction.SHORT, Direction.FLAT
NO_GROUPS: tuple[CorrelationGroup, ...] = ()


def bars_for(closes: list[float]) -> FakeReader:
    """Velas diarias de AAA que terminan exactamente en ``NOW``."""
    start = NOW - timedelta(days=len(closes) - 1)
    return FakeReader({AAA: make_bars(AAA, closes, start)})


def uptrend(n: int = 300) -> list[float]:
    return geometric(100.0, 0.01, n)


def downtrend(n: int = 300) -> list[float]:
    return geometric(100.0, -0.01, n)


def zigzag(n: int = 300) -> list[float]:
    """Sube 2 % y baja ~1,96 %: sin deriva, retornos simétricos en log."""
    out = [100.0]
    for i in range(1, n):
        out.append(out[-1] * (1.02 if i % 2 else 1 / 1.02))
    return out


def all_long() -> list[Signal]:
    return [sig("trend_v1", AAA, L), sig("momentum_v1", AAA, L), sig("mean_reversion_v1", AAA, L)]


# --- parámetros ----------------------------------------------------------------------------------------------


def test_example_config_loads_and_validates() -> None:
    p = load_params()
    assert p.min_probability == 0.55 and p.full_probability == 0.65  # #40, #43
    assert p.min_risk == 0.01 and p.base_risk == 0.02
    assert p.mc_horizons == {Horizon.SHORT: 5, Horizon.MEDIUM: 20, Horizon.LONG: 60}
    assert p.correlation_groups == (
        CorrelationGroup(frozenset({"trend_v1", "momentum_v1", "tsmom_v1", "breakout_v1", "squeeze_v1"}), 0.5),
        CorrelationGroup(frozenset({"mean_reversion_v1", "panic_rebound_v1"}), 0.4),
    )
    assert (p.atr_period, p.atr_multiple, p.stop_min, p.stop_max) == (14, 3.0, 0.025, 0.30)
    assert p.max_bar_age_days == 5
    assert p.max_exposure == 0.20  # el max_exposure_per_asset de config/risk_limits


@pytest.mark.parametrize(
    "overrides",
    [
        {"min_probability": 0.8},  # mayor que full_probability
        {"min_probability": 0.4},
        {"base_risk": 0.0},
        {"exit_threshold": 1.5},
        {"correlation_groups": [{"strategies": ["a"], "rho": 1.2}]},
        {"correlation_groups": [{"strategies": ["a", "b"], "rho": 0.5}, {"strategies": ["b"], "rho": 0.5}]},
        {"monte_carlo": {"min_returns": 1000}},
        {"monte_carlo": {"n_paths": 0}},
        {"monte_carlo": {"seed": 1.5}},
        {"monte_carlo": {"horizons": {"short": 5, "medium": 20}}},
        {"stop": {"min_distance": 0.4}},
        {"base_risk": True},
        {"max_bar_age_days": 0},
    ],
)
def test_invalid_params_are_rejected(overrides: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        params(**overrides)


# --- votación (pasos 1–3) --------------------------------------------------------------------------------------


def test_vote_is_sign_times_strength_times_confidence() -> None:
    assert signal_vote(sig("a", AAA, L, 0.8, 0.5)) == pytest.approx(0.4)
    assert signal_vote(sig("a", AAA, S, 0.8, 0.5)) == pytest.approx(-0.4)
    assert signal_vote(sig("a", AAA, F, 1.0, 1.0)) == 0.0


def test_group_weight_formula() -> None:
    assert group_weight(1, 0.7) == 1.0
    assert group_weight(2, 0.5) == pytest.approx(4 / 3)
    assert group_weight(3, 1.0) == pytest.approx(1.0)  # perfectamente correlacionadas = un voto
    assert group_weight(3, 0.0) == pytest.approx(3.0)  # independientes = tres votos
    with pytest.raises(ValueError):
        group_weight(0, 0.5)


def test_flat_counts_in_the_denominator() -> None:
    """6 de 10 a favor no es lo mismo que 1 de 1 (requisito 3 de ARQUITECTURA)."""
    six_of_ten = [sig(f"s{i}", AAA, L if i < 6 else F) for i in range(10)]
    one_of_one = [sig("s0", AAA, L)]
    assert tally(six_of_ten, NO_GROUPS).score == pytest.approx(0.6)
    assert tally(six_of_ten, NO_GROUPS).probability == pytest.approx(0.8)
    assert tally(one_of_one, NO_GROUPS).score == pytest.approx(1.0)
    six_vs_four = [sig(f"s{i}", AAA, L if i < 6 else S) for i in range(10)]
    assert tally(six_vs_four, NO_GROUPS).score == pytest.approx(0.2)


def test_correlated_strategies_are_discounted() -> None:
    """Dos de tendencia a favor y una de reversión en contra: el resultado depende de rho."""
    signals = [sig("trend_v1", AAA, L), sig("momentum_v1", AAA, L), sig("mean_reversion_v1", AAA, S)]

    def group(rho: float) -> tuple[CorrelationGroup, ...]:
        return (CorrelationGroup(frozenset({"trend_v1", "momentum_v1"}), rho),)

    assert tally(signals, group(1.0)).score == pytest.approx(0.0)  # el grupo cuenta como 1 voto: empate
    assert tally(signals, group(0.0)).score == pytest.approx(1 / 3)  # 2 contra 1
    w = 4 / 3
    assert tally(signals, group(0.5)).score == pytest.approx((w - 1) / (w + 1))


def test_group_averages_its_members_and_only_counts_who_voted() -> None:
    groups = (CorrelationGroup(frozenset({"trend_v1", "momentum_v1"}), 0.5),)
    t = tally([sig("trend_v1", AAA, L, 1.0, 1.0), sig("momentum_v1", AAA, F)], groups)
    assert t.groups[0].vote == pytest.approx(0.5) and t.groups[0].weight == pytest.approx(4 / 3)
    only_trend = tally([sig("trend_v1", AAA, L, 0.5, 1.0)], groups)
    assert only_trend.groups[0].weight == 1.0 and only_trend.score == pytest.approx(0.5)


def test_two_versions_of_a_strategy_are_not_two_independent_votes() -> None:
    """Si la validación aprueba ``trend_v2`` vota sola, sin tocar la config: contaba como otra idea distinta."""
    groups = (CorrelationGroup(frozenset({"trend_v1", "momentum_v1"}), 1.0),)
    signals = [sig("trend_v1", AAA, L, 1.0, 1.0), sig("trend_v2", AAA, L, 1.0, 1.0), sig("x_v1", AAA, S, 1.0, 1.0)]
    votes = tally(signals, groups)
    assert votes.score == pytest.approx(0.0)  # una idea a favor y una en contra
    assert votes.groups[0].strategies == ("trend_v1", "trend_v2")
    # Si la config la nombra en otro grupo, manda la config.
    named = (*groups, CorrelationGroup(frozenset({"trend_v2", "y_v1"}), 1.0))
    assert [g.strategies for g in tally(signals, named).groups] == [("trend_v1",), ("trend_v2",), ("x_v1",)]


def test_tally_edge_cases() -> None:
    empty = tally([], NO_GROUPS)
    assert (empty.score, empty.probability, empty.direction) == (0.0, 0.5, F)
    assert tally([sig("a", AAA, F)], NO_GROUPS).direction is F
    assert tally([sig("a", AAA, S)], NO_GROUPS).direction is S
    with pytest.raises(ValueError, match="misma estrategia"):
        tally([sig("a", AAA, L), sig("a", AAA, S)], NO_GROUPS)


def test_score_always_in_range() -> None:
    import random

    rng = random.Random(7)
    groups = (CorrelationGroup(frozenset({"s0", "s1", "s2"}), 0.3),)
    for _ in range(500):
        signals = [sig(f"s{i}", AAA, rng.choice([L, S, F]), rng.random(), rng.random()) for i in range(6)]
        t = tally(signals, groups)
        assert -1.0 <= t.score <= 1.0 and 0.5 <= t.probability <= 1.0


# --- Monte Carlo (paso 4) --------------------------------------------------------------------------------------


def run(returns: list[float], direction: Direction = L, **kw: float) -> tuple[float, float, float]:
    args: dict[str, float] = {"horizon": 20, "stop_distance": 0.05, "cost_fraction": 0.0, "n_paths": 2000}
    args.update(kw)
    r = simulate(
        returns,
        direction=direction,
        horizon=int(args["horizon"]),
        stop_distance=args["stop_distance"],
        cost_fraction=args["cost_fraction"],
        n_paths=int(args["n_paths"]),
        seed=42,
    )
    return r.probability, r.mean_return, r.stop_rate


def test_monte_carlo_is_reproducible() -> None:
    rets = simple_returns(make_bars(AAA, zigzag(100)))
    assert run(rets) == run(rets)
    a = simulate(rets, direction=L, horizon=5, stop_distance=0.5, cost_fraction=0, n_paths=500, seed=1)
    b = simulate(rets, direction=L, horizon=5, stop_distance=0.5, cost_fraction=0, n_paths=500, seed=2)
    assert a.probability != b.probability  # la semilla importa: no hay estado global oculto


def test_monte_carlo_known_cases() -> None:
    assert run([0.01]) == pytest.approx((1.0, 1.01**20 - 1, 0.0))
    p_short, mean_short, stop_short = run([0.01], S)  # un corto en subida constante: salta el stop
    assert (p_short, stop_short) == (0.0, 1.0)
    assert mean_short == pytest.approx(-(1.01**5 - 1))  # sale al cierre de la 5ª vela (+5,1 % > 5 %)
    assert run([0.0], cost_fraction=0.002) == pytest.approx((0.0, -0.002, 0.0))


def test_monte_carlo_gap_through_stop_is_not_hidden() -> None:
    p, mean, stop_rate = run([-0.10], stop_distance=0.05, cost_fraction=0.001)
    assert (p, stop_rate) == (0.0, 1.0)
    assert mean == pytest.approx(-0.101)  # pierde el salto (10 %), no el stop (5 %), más costes


def test_monte_carlo_costs_reduce_probability() -> None:
    rets = simple_returns(make_bars(AAA, zigzag(200)))
    p0, m0, _ = run(rets, horizon=5, stop_distance=0.5)
    p1, m1, _ = run(rets, horizon=5, stop_distance=0.5, cost_fraction=0.01)
    assert p1 <= p0 and m1 == pytest.approx(m0 - 0.01)


def test_monte_carlo_statistics_match_theory() -> None:
    """Retornos ±r equiprobables, horizonte 1: la probabilidad converge a 0,5 (error < 4 sigmas)."""
    n = 20_000
    p, mean, _ = run([0.01, -0.01], horizon=1, stop_distance=0.5, n_paths=n)
    assert abs(p - 0.5) < 4 * math.sqrt(0.25 / n)
    assert abs(mean) < 4 * 0.01 / math.sqrt(n)
    # 1 de 4 retornos positivos → p ≈ 0,25 en un paso
    p, _, _ = run([0.03, -0.01, -0.01, -0.01], horizon=1, stop_distance=0.5, n_paths=n)
    assert abs(p - 0.25) < 4 * math.sqrt(0.25 * 0.75 / n)
    # horizonte 5 con ±1 %: gana el LONG si hay >= 3 subidas → binomial(5, 0,5) = 0,5
    p, _, _ = run([0.01, -0.01], horizon=5, stop_distance=0.5, n_paths=n)
    assert abs(p - 0.5) < 4 * math.sqrt(0.25 / n)


def test_monte_carlo_stop_rate_matches_theory() -> None:
    """±1 %, stop al 1,5 %, 2 velas: solo salta con bajada-bajada (−1,99 %), probabilidad 1/4."""
    n = 20_000
    _, _, stop_rate = run([0.01, -0.01], horizon=2, stop_distance=0.015, n_paths=n)
    assert abs(stop_rate - 0.25) < 4 * math.sqrt(0.25 * 0.75 / n)


@pytest.mark.parametrize(
    "kw",
    [
        {"direction": F},
        {"horizon": 0},
        {"n_paths": 0},
        {"stop_distance": 0.0},
        {"stop_distance": 1.0},
        {"cost_fraction": -0.1},
    ],
)
def test_monte_carlo_rejects_bad_input(kw: dict[str, object]) -> None:
    args: dict[str, object] = {
        "direction": L,
        "horizon": 5,
        "stop_distance": 0.05,
        "cost_fraction": 0.0,
        "n_paths": 10,
        "seed": 1,
    }
    args.update(kw)
    with pytest.raises(ValueError):
        simulate([0.01], **args)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        simulate([], direction=L, horizon=5, stop_distance=0.05, cost_fraction=0, n_paths=1, seed=1)


# --- stop (paso 7) ---------------------------------------------------------------------------------------------


def test_atr_on_known_bars() -> None:
    bars = make_bars(AAA, [100.0, 102.0, 101.0])
    # TR1 = max(102,5100−99,5 = 3,01; ...) ; TR2 = 102,51 − 100,495
    tr1 = bars[1].high - bars[1].low
    tr2 = max(bars[2].high - bars[2].low, abs(bars[2].high - 102.0), abs(bars[2].low - 102.0))
    assert atr(bars, 2) == pytest.approx((tr1 + tr2) / 2)
    with pytest.raises(ValueError):
        atr(bars, 3)


def test_atr_uses_previous_close_for_gaps() -> None:
    from core.contracts import Bar

    b0 = make_bars(AAA, [100.0])[0]
    gap = Bar(AAA, b0.timestamp + timedelta(days=1), b0.timestamp + timedelta(days=1), 120, 121, 119, 120, 1.0)
    assert atr([b0, gap], 1) == pytest.approx(21.0)  # |high − cierre anterior|, no high − low


def test_stop_distance_is_clipped() -> None:
    calm = make_bars(AAA, [100.0] * 20)  # rango 1 % → ATR ≈ 1 → 2 % de stop
    assert stop_distance(calm, period=14, multiple=2.0, minimum=0.005, maximum=0.3) == pytest.approx(0.02, rel=1e-3)
    assert stop_distance(calm, period=14, multiple=0.1, minimum=0.005, maximum=0.3) == 0.005
    assert stop_distance(calm, period=14, multiple=100.0, minimum=0.005, maximum=0.3) == 0.3


# --- director: entradas ----------------------------------------------------------------------------------------


def test_voting_director_satisfies_the_interface() -> None:
    director: Director = VotingDirector(bars_for(uptrend()), FakeCosts(), params())
    assert director.propose(AAA, [], [], state(), NOW) is None


def test_long_consensus_in_uptrend_gives_full_size_proposal() -> None:
    costs = FakeCosts(0.001)
    director = VotingDirector(bars_for(uptrend()), costs, params())
    proposal = director.propose(AAA, all_long(), [], state(), NOW)
    assert proposal is not None
    assert proposal.direction is L and proposal.created_at == NOW
    assert proposal.probability == pytest.approx(1.0)  # votación unánime y MC con 100 % de caminos ganadores
    assert proposal.proposed_fraction == pytest.approx(0.02)
    assert 0.005 <= proposal.stop_distance <= 0.3
    assert len(proposal.contributing_signals) == 3 and "Monte Carlo" in proposal.reason
    # costes pedidos con la cantidad propuesta: capital × fracción / stop / precio (S8: compra + venta)
    (_, qty, price), (_, sold, _) = costs.calls[-2:]
    assert sold == pytest.approx(-qty)
    assert price == pytest.approx(uptrend()[-1])
    # con 2 % pueden mandar otros topes del director: el tamaño nunca pasa de capital × riesgo / stop
    assert 0 < qty * price <= min(10_000 * 0.02 / proposal.stop_distance, 10_000) + 1e-6


def test_short_consensus_in_downtrend_gives_short_proposal() -> None:
    director = VotingDirector(bars_for(downtrend()), FakeCosts(), params())
    signals = [sig("trend_v1", AAA, S), sig("momentum_v1", AAA, S), sig("mean_reversion_v1", AAA, S)]
    proposal = director.propose(AAA, signals, [], state(), NOW)
    assert proposal is not None and proposal.direction is S  # risk/ lo bloqueará si allow_short es false


def test_sin_cortos_no_se_propone_short_ni_se_lee_el_monte_carlo() -> None:
    director = VotingDirector(ExplodingReader(), FakeCosts(), params(), allow_short=False)  # type: ignore[arg-type]
    signals = [sig("trend_v1", AAA, S), sig("momentum_v1", AAA, S), sig("mean_reversion_v1", AAA, S)]
    assert director.propose(AAA, signals, [], state(), NOW) is None  # no llegó a leer velas


def test_sin_cortos_los_largos_no_cambian() -> None:
    signals = [sig("trend_v1", AAA, L), sig("momentum_v1", AAA, L), sig("mean_reversion_v1", AAA, L)]
    on = VotingDirector(bars_for(uptrend()), FakeCosts(), params()).propose(AAA, signals, [], state(), NOW)
    off = VotingDirector(bars_for(uptrend()), FakeCosts(), params(), allow_short=False).propose(
        AAA, signals, [], state(), NOW
    )
    assert on is not None and on == off


def test_final_probability_is_the_minimum_and_sizes_linearly() -> None:
    """Votación p = 0,65 (puntuación 0,3), MC = 1 → p final 0,65 → mitad del riesgo base (escala lineal con 0,75)."""
    director = VotingDirector(bars_for(uptrend()), FakeCosts(), params(full_probability=0.75, min_risk=0.0))
    signals = [sig("x", AAA, L, 0.3, 1.0)]
    proposal = director.propose(AAA, signals, [], state(), NOW)
    assert proposal is not None
    assert proposal.probability == pytest.approx(0.65)
    assert proposal.proposed_fraction == pytest.approx(0.02 * (0.65 - 0.55) / (0.75 - 0.55))


class FixedFeeCosts:
    """Comisión fija por operación (como la comisión mínima de un broker): pesa más cuanto menor es la orden."""

    def __init__(self, fee: float) -> None:
        self.fee = fee
        self.notionals: list[float] = []

    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        self.notionals.append(abs(quantity) * price)
        return self.fee


def test_costs_are_evaluated_at_the_size_actually_proposed() -> None:
    """Con el tamaño máximo la comisión fija cuesta 1,5 % (pasa); con la mitad, 3 % (más que la subida esperada).

    La votación da p = 0,65 → la mitad del riesgo base, así que la operación no compensa y no se propone.
    """
    closes = geometric(100.0, 0.001, 300)  # +2,02 % en 20 velas, sin azar
    reader = bars_for(closes)
    p = params(
        full_probability=0.75, min_risk=0.0, stop={"atr_multiple": 2.0, "min_distance": 0.005}
    )  # escala lineal desde 0
    stop = stop_distance(reader.latest(AAA, as_of=NOW, count=300), period=14, multiple=2.0, minimum=0.005, maximum=0.3)
    full_notional = min(10_000 * p.base_risk / stop, 10_000)
    costs = FixedFeeCosts(0.0075 * full_notional)
    # con fracciones, para que el nominal sea exactamente el teórico (el redondeo tiene su propio test)
    director = VotingDirector(reader, costs, p, QuantityRules.from_dict({"stock": {"step": 1e-8}}))
    assert director.propose(AAA, [sig("a", AAA, L, 0.3, 1.0)], [], state(), NOW) is None
    # S8: cada tamaño se pide dos veces (compra + venta de la ida y vuelta)
    assert costs.notionals == pytest.approx([full_notional] * 2 + [full_notional / 2] * 2)
    # con votación unánime el tamaño es el máximo, la comisión es 1,5 % y sí compensa
    unanimous = director.propose(AAA, all_long(), [], state(), NOW)
    assert unanimous is not None and unanimous.proposed_fraction == pytest.approx(p.base_risk)


def test_monte_carlo_vetoes_votes_against_the_market() -> None:
    """Unanimidad a favor del LONG en plena caída: el Monte Carlo lo frena."""
    director = VotingDirector(bars_for(downtrend()), FakeCosts(), params())
    assert director.propose(AAA, all_long(), [], state(), NOW) is None


def test_no_edge_market_gives_nothing() -> None:
    """Sin deriva y con costes, el MC queda por debajo de 0,55 aunque la votación sea unánime."""
    director = VotingDirector(bars_for(zigzag()), FakeCosts(0.001), params())
    assert director.propose(AAA, all_long(), [], state(), NOW) is None


def test_huge_costs_veto_the_trade() -> None:
    director = VotingDirector(bars_for(geometric(100.0, 0.001, 300)), FakeCosts(0.05), params())
    assert director.propose(AAA, all_long(), [], state(), NOW) is None


class ExplodingReader:
    def latest(self, *args: object, **kwargs: object) -> list[object]:
        raise AssertionError("no debería leer velas")


def test_weak_or_split_vote_returns_none_without_reading_prices() -> None:
    director = VotingDirector(ExplodingReader(), FakeCosts(), params())  # type: ignore[arg-type]
    one_long_many_flat = [sig("a", AAA, L)] + [sig(f"f{i}", AAA, F) for i in range(9)]  # puntuación 0,1 → 0,55?
    assert tally(one_long_many_flat, NO_GROUPS).probability == pytest.approx(0.55)
    weak = [sig("a", AAA, L)] + [sig(f"f{i}", AAA, F) for i in range(10)]  # 1/11 → p < 0,55
    assert director.propose(AAA, weak, [], state(), NOW) is None
    tie = [sig("a", AAA, L), sig("b", AAA, S)]
    assert director.propose(AAA, tie, [], state(), NOW) is None
    assert director.propose(AAA, [sig("a", AAA, F)], [], state(), NOW) is None


def test_probability_exactly_at_minimum_gives_nothing() -> None:
    """p = min_probability → fracción 0: no se propone (risk/ bloquearía una cantidad nula)."""
    director = VotingDirector(bars_for(uptrend()), FakeCosts(), params(min_risk=0.0))
    assert director.propose(AAA, [sig("a", AAA, L, 0.1, 1.0)], [], state(), NOW) is None


def test_not_enough_history_gives_nothing() -> None:
    p = params()
    short_history = uptrend(p.mc_min_returns)  # min_returns − 1 retornos
    director = VotingDirector(bars_for(short_history), FakeCosts(), p)
    assert director.propose(AAA, all_long(), [], state(), NOW) is None
    director = VotingDirector(bars_for(uptrend(p.mc_min_returns + 1)), FakeCosts(), p)
    assert director.propose(AAA, all_long(), [], state(), NOW) is not None
    assert VotingDirector(FakeReader({}), FakeCosts(), p).propose(AAA, all_long(), [], state(), NOW) is None


def test_reads_only_the_lookback_it_needs() -> None:
    p = params(monte_carlo={"lookback": 60, "min_returns": 60})
    closes = downtrend(200)[:100] + geometric(downtrend(200)[99], 0.01, 101)[1:]  # cae y luego sube 100 velas
    director = VotingDirector(bars_for(closes), FakeCosts(), p)
    assert director.propose(AAA, all_long(), [], state(), NOW) is not None


def test_horizon_comes_from_the_signals() -> None:
    signals = [
        sig("a", AAA, L, 0.5, 1.0, Horizon.SHORT),
        sig("b", AAA, L, 0.4, 1.0, Horizon.LONG),
        sig("c", AAA, S, 1.0, 1.0, Horizon.MEDIUM),  # en contra: no cuenta para el horizonte
    ]
    assert VotingDirector._horizon(signals, L) is Horizon.SHORT
    tie = [sig("a", AAA, L, 0.5, 1.0, Horizon.SHORT), sig("b", AAA, L, 0.5, 1.0, Horizon.LONG)]
    assert VotingDirector._horizon(tie, L) is Horizon.LONG
    assert VotingDirector._horizon([], L) is Horizon.MEDIUM


def test_horizon_changes_the_monte_carlo() -> None:
    """Retornos +4 %/−1 % al 25/75 % (deriva positiva pequeña): a 1 vela gana ~25 % de las veces, a 60 casi siempre."""
    closes = [100.0]
    for i in range(1, 300):
        closes.append(closes[-1] * (1.04 if i % 4 == 0 else 0.99))
    p = params(
        stop={"max_distance": 0.3, "min_distance": 0.25},  # stop lejano para aislar el horizonte
        monte_carlo={"horizons": {"short": 1, "medium": 20, "long": 60}},
    )
    director = VotingDirector(bars_for(closes), FakeCosts(0.0), p)
    short = director.propose(AAA, [sig("a", AAA, L, horizon=Horizon.SHORT)], [], state(), NOW)
    long_ = director.propose(AAA, [sig("a", AAA, L, horizon=Horizon.LONG)], [], state(), NOW)
    assert long_ is not None
    assert short is None and long_.probability > 0.75


def test_is_deterministic_and_ignores_events() -> None:
    director = VotingDirector(bars_for(geometric(100.0, 0.002, 300)), FakeCosts(), params())
    event = MarketEvent("e1", NOW, "miedo", (AAA,), 1.0, S, 1.0, 1.0, "pánico")
    a = director.propose(AAA, all_long(), [], state(), NOW)
    b = director.propose(AAA, all_long(), [event], state(), NOW)
    assert a == b


def test_position_in_another_asset_does_not_matter() -> None:
    director = VotingDirector(bars_for(uptrend()), FakeCosts(), params())
    assert director.propose(AAA, all_long(), [], state(position(BBB, 10)), NOW) is not None


# --- director: con posición abierta (paso 9) -------------------------------------------------------------------


def test_open_long_closes_when_vote_turns_against() -> None:
    director = VotingDirector(ExplodingReader(), FakeCosts(), params())  # type: ignore[arg-type]
    signals = [sig("trend_v1", AAA, S), sig("mean_reversion_v1", AAA, S)]
    proposal = director.propose(AAA, signals, [], state(position(AAA, 10)), NOW)
    assert proposal is not None and proposal.direction is F
    assert proposal.proposed_fraction == 0.0 and proposal.stop_distance == 0.0
    assert "cerrar posición larga" in proposal.reason


def test_open_short_closes_when_vote_turns_long() -> None:
    director = VotingDirector(ExplodingReader(), FakeCosts(), params())  # type: ignore[arg-type]
    proposal = director.propose(AAA, [sig("a", AAA, L)], [], state(position(AAA, -5)), NOW)
    assert proposal is not None and proposal.direction is F and "corta" in proposal.reason


def test_open_position_is_never_increased_or_flipped_without_threshold() -> None:
    director = VotingDirector(ExplodingReader(), FakeCosts(), params())  # type: ignore[arg-type]
    held = state(position(AAA, 10))
    assert director.propose(AAA, all_long(), [], held, NOW) is None  # a favor
    assert director.propose(AAA, [], [], held, NOW) is None
    # en contra pero sin pasar el umbral (0,2): puntuación −0,2 exacta → se mantiene
    assert director.propose(AAA, [sig("a", AAA, S, 0.2, 1.0)], [], held, NOW) is None
    assert director.propose(AAA, [sig("a", AAA, S, 0.21, 1.0)], [], held, NOW) is not None


# --- point-in-time y errores -----------------------------------------------------------------------------------


def test_signal_from_the_future_raises() -> None:
    director = VotingDirector(bars_for(uptrend()), FakeCosts(), params())
    future = sig("a", AAA, L, at=NOW + timedelta(seconds=1))
    with pytest.raises(LookAheadError):
        director.propose(AAA, [future], [], state(), NOW)


def test_reader_leaking_future_bars_raises() -> None:
    closes = uptrend(310)
    start = NOW - timedelta(days=299)  # las 10 últimas velas son posteriores a NOW
    leaky = FakeReader({AAA: make_bars(AAA, closes, start)}, leak_future=True)
    with pytest.raises(LookAheadError):
        VotingDirector(leaky, FakeCosts(), params()).propose(AAA, all_long(), [], state(), NOW)
    honest = FakeReader({AAA: make_bars(AAA, closes, start)})
    assert VotingDirector(honest, FakeCosts(), params()).propose(AAA, all_long(), [], state(), NOW) is not None


def test_signal_for_another_instrument_raises() -> None:
    director = VotingDirector(bars_for(uptrend()), FakeCosts(), params())
    with pytest.raises(ValueError, match="no para AAA"):
        director.propose(AAA, [sig("a", BBB, L)], [], state(), NOW)


def test_default_params_come_from_config() -> None:
    assert VotingDirector(bars_for(uptrend()), FakeCosts()).params == load_params()


# --- revisión del PR: exposición, datos parados y semilla -------------------------------------------------------


def test_costs_use_the_notional_risk_would_approve() -> None:
    """base_risk 5 % con stop ~2 %: pediría ~240 % del capital, pero risk/ solo deja el 20 % por activo."""
    from core.config import load_config
    from portfolio.params import params_from_dict

    p = params_from_dict({**load_config("portfolio"), "base_risk": 0.05}, max_exposure=0.2)
    costs = FakeCosts(0.0)
    director = VotingDirector(bars_for(geometric(100.0, 0.0005, 300)), costs, p)
    proposal = director.propose(AAA, all_long(), [], state(), NOW)
    assert proposal is not None and proposal.stop_distance < 0.05
    (_, qty, price), (_, sold, _) = costs.calls[-2:]  # S8: compra + venta de la ida y vuelta
    assert qty == math.floor(0.2 * 10_000 / price)  # acciones enteras, redondeo hacia abajo
    assert 0.2 * 10_000 - price < qty * price <= 0.2 * 10_000
    assert sold == pytest.approx(-qty)
    with pytest.raises(ValueError):
        params_from_dict(load_config("portfolio"), max_exposure=1.5)


def test_stale_data_gives_nothing() -> None:
    p = params()
    director = VotingDirector(bars_for(uptrend()), FakeCosts(), p)
    assert director.propose(AAA, all_long(), [], state(), NOW + timedelta(days=5)) is not None  # en el límite
    assert director.propose(AAA, all_long(), [], state(), NOW + timedelta(days=5, seconds=1)) is None
    # la salida con posición abierta no depende de las velas: se cierra aunque los datos estén parados
    late = NOW + timedelta(days=30)
    exit_ = director.propose(AAA, [sig("a", AAA, S, at=late)], [], state(position(AAA, 10)), late)
    assert exit_ is not None and exit_.direction is F


def test_monte_carlo_seed_depends_on_asset_and_time_but_is_reproducible() -> None:
    from portfolio.director import _path_seed

    assert _path_seed(42, AAA, NOW) == _path_seed(42, AAA, NOW)
    seeds = {_path_seed(42, AAA, NOW), _path_seed(42, BBB, NOW), _path_seed(42, AAA, NOW + timedelta(days=1))}
    assert len(seeds) == 3 and _path_seed(43, AAA, NOW) not in seeds
    assert _path_seed(42, AAA, NOW) == 4100733442597595019  # fijo entre ejecuciones (no usa hash())


# --- revisión de la auditoría: tope de riesgo por operación de risk/ ---------------------------------------------


def test_costs_use_the_risk_per_trade_cap_of_risk() -> None:
    """base_risk 2 % y risk_per_trade 0,5 %: risk/ recorta la fracción, así que el coste se estima sobre ese tamaño
    (con comisión mínima, estimarlo sobre uno 4 veces mayor daba un coste porcentual demasiado bajo)."""
    from core.config import load_config
    from portfolio.params import params_from_dict

    p = params_from_dict({**load_config("portfolio"), "base_risk": 0.02}, max_risk_per_trade=0.005)
    costs = FakeCosts(0.0)
    director = VotingDirector(bars_for(geometric(100.0, 0.0005, 300)), costs, p)
    proposal = director.propose(AAA, all_long(), [], state(), NOW)
    assert proposal is not None
    _, qty, price = costs.calls[-2]  # [-1] es la venta de la ida y vuelta (S8)
    assert qty == math.floor(10_000 * 0.005 / proposal.stop_distance / price)
    with pytest.raises(ValueError):
        params_from_dict(load_config("portfolio"), max_risk_per_trade=0.0)


def test_load_params_reads_risk_per_trade_from_risk_limits() -> None:
    from core.config import load_config

    assert load_params().max_risk_per_trade == load_config("risk_limits")["risk_per_trade"]


def test_decision_43_director_reparte_el_riesgo_entre_1_y_2_por_ciento() -> None:
    """Decisión #43: con la config de ejemplo el riesgo propuesto queda entre min_risk (1 %) y base_risk (2 %)."""
    p = params()
    assert p.min_risk == 0.01 and p.base_risk == 0.02
    for probability in (p.min_probability + 1e-6, (p.min_probability + p.full_probability) / 2, 0.9):
        scale = min(1.0, max(0.0, (probability - p.min_probability) / (p.full_probability - p.min_probability)))
        fraction = p.min_risk + (p.base_risk - p.min_risk) * scale
        assert 0.01 <= fraction <= 0.02
