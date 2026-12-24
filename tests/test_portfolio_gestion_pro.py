"""Gestión profesional del director (bloque S35): presupuesto diario, plan 2R, volatilidad, parciales, apertura."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from core.config import load_config
from core.contracts import AssetClass, Bar, Direction, Instrument
from portfolio.director import VotingDirector
from portfolio.params import load_params, params_from_dict
from portfolio.trade_budget import BudgetConfig, TradeOutcome, compute_budget
from portfolio.trade_plan import PartialExitConfig, VolSizingConfig, build_plan, volatility_scale
from tests.helpers_portfolio import NOW, FakeCosts, params, sig, state
from tests.helpers_risk import session_bars
from tests.helpers_strategies import FakeReader, make_bars, stock

AAA = stock("AAA")
L = Direction.LONG
T = datetime(2026, 3, 2, 15, 0, tzinfo=UTC)


def noisy_up(n: int = 300, drift: float = 0.004, noise: float = 0.006, seed: int = 3) -> list[float]:
    rng = random.Random(seed)
    out = [100.0]
    for _ in range(n - 1):
        out.append(out[-1] * (1 + drift + rng.gauss(0, noise)))
    return out


def reader(closes: list[float], days_after: int = 0) -> FakeReader:
    start = NOW - timedelta(days=len(closes) - 1)
    return FakeReader({AAA: make_bars(AAA, closes, start)})


def longs(instrument: Instrument = AAA, at: datetime | None = None) -> list[Any]:
    return [sig(s, instrument, L, at=at) for s in ("trend_v1", "momentum_v1", "mean_reversion_v1")]


def director(closes: list[float] | None = None, **overrides: Any) -> VotingDirector:
    return VotingDirector(reader(closes or noisy_up()), FakeCosts(), params(**overrides))


def outcomes(rs: list[float], start: datetime = T - timedelta(days=60)) -> list[TradeOutcome]:
    return [TradeOutcome(start + timedelta(days=i), r * 100.0, 100.0) for i, r in enumerate(rs)]


# --- presupuesto diario ----------------------------------------------------------------------------------------


def cfg(**kw: Any) -> BudgetConfig:
    return BudgetConfig(enabled=True, **kw)


def test_budget_without_history_is_the_prudent_initial() -> None:
    d = compute_budget(cfg(), outcomes([1.0] * 3), T)
    assert d.max_trades == 3 and d.n_trades == 3 and d.mean_r is None
    assert "solo 3 operaciones" in d.reason and "presupuesto inicial" in d.reason


def test_budget_without_proven_edge_is_the_floor() -> None:
    d = compute_budget(cfg(), outcomes([-1.0, 0.5] * 10), T)
    assert d.max_trades == 1 and "no demostrada" in d.reason and d.mean_r is not None and d.mean_r < 0


def test_budget_grows_with_net_edge_and_never_passes_the_caps() -> None:
    weak = compute_budget(cfg(), outcomes([0.5, 0.1, 0.4, 0.2, 0.3] * 4), T)
    strong = compute_budget(cfg(), outcomes([1.0, 1.1, 0.9, 1.0, 1.2] * 4), T)
    assert 1 < weak.max_trades <= strong.max_trades == 8
    capped = compute_budget(cfg(), outcomes([1.0, 1.1, 0.9, 1.0, 1.2] * 4), T, hard_cap=5)
    assert capped.max_trades == 5 and "techo fijo de risk/ 5" in capped.reason


def test_budget_ignores_trades_not_closed_yet_point_in_time() -> None:
    past = outcomes([-1.0, 0.5] * 10)
    future = [TradeOutcome(T + timedelta(days=i + 1), 500.0, 100.0) for i in range(30)]
    assert compute_budget(cfg(), past + future, T) == compute_budget(cfg(), past, T)


def test_budget_is_deterministic_and_uses_net_results() -> None:
    data = outcomes([0.3, -0.2, 0.5, 0.1, 0.4] * 4)
    assert compute_budget(cfg(), data, T) == compute_budget(cfg(), list(reversed(data)), T)


def test_budget_config_validation_and_defaults() -> None:
    assert BudgetConfig.from_dict(None).enabled is False
    with pytest.raises(ValueError, match="floor_trades"):
        BudgetConfig(floor_trades=5, max_trades=3)
    with pytest.raises(ValueError, match="entero"):
        BudgetConfig.from_dict({"max_trades": 2.5})
    with pytest.raises(ValueError, match="true o false"):
        BudgetConfig.from_dict({"enabled": "si"})


def test_director_stops_proposing_when_the_budget_is_spent_and_logs_why() -> None:
    d = VotingDirector(
        reader(noisy_up()),
        FakeCosts(),
        params(daily_budget={"enabled": True, "initial_trades": 1, "floor_trades": 1, "max_trades": 2}),
    )
    first = d.propose(AAA, longs(), [], state(), NOW)
    assert first is not None
    second = d.propose(AAA, longs(), [], state(), NOW)  # sin posición abierta: otra entrada el mismo día
    assert second is None and d.last_skip_reason is not None and "presupuesto diario agotado (1/1" in d.last_skip_reason
    assert len(d.budget_log) == 1 and d.budget_log[0].max_trades == 1 and "inicial" in d.budget_log[0].reason


def test_director_budget_resets_next_day_and_closes_do_not_count() -> None:
    from tests.helpers_portfolio import position

    closes = noisy_up()
    d = VotingDirector(
        FakeReader({AAA: make_bars(AAA, closes + [closes[-1]], NOW - timedelta(days=len(closes) - 1))}),
        FakeCosts(),
        params(daily_budget={"enabled": True, "initial_trades": 1, "floor_trades": 1, "max_trades": 1}),
    )
    assert d.propose(AAA, longs(), [], state(), NOW) is not None
    bearish = [sig("trend_v1", AAA, Direction.SHORT), sig("momentum_v1", AAA, Direction.SHORT)]
    close = d.propose(AAA, bearish, [], state(position(AAA, 10)), NOW)
    assert close is not None and close.direction is Direction.FLAT  # el cierre sale aunque no quede presupuesto
    assert d.propose(AAA, longs(), [], state(), NOW) is None
    tomorrow = NOW + timedelta(days=1)
    next_day = [sig("trend_v1", AAA, L, at=NOW), sig("momentum_v1", AAA, L, at=NOW)]
    assert d.propose(AAA, next_day, [], state(), tomorrow) is not None


def test_budget_hard_cap_from_risk_limits_is_respected() -> None:
    data = {**load_config("portfolio"), "daily_budget": {"enabled": True, "initial_trades": 4, "max_trades": 8}}
    p = params_from_dict(data, hard_max_trades=2)
    d = VotingDirector(reader(noisy_up()), FakeCosts(), p)
    d.update_outcomes([])
    assert d.propose(AAA, longs(), [], state(), NOW) is not None
    assert d.propose(AAA, longs(), [], state(), NOW) is not None
    assert d.propose(AAA, longs(), [], state(), NOW) is None
    assert d.budget_log[-1].max_trades == 2 and "techo fijo de risk/ 2" in d.budget_log[-1].reason


def test_director_uses_the_measured_edge() -> None:
    p = params(daily_budget={"enabled": True, "initial_trades": 1, "floor_trades": 1, "max_trades": 6})
    d = VotingDirector(reader(noisy_up()), FakeCosts(), p)
    d.update_outcomes(outcomes([1.0, 1.1, 0.9, 1.0, 1.2] * 4, start=NOW - timedelta(days=90)))
    d.propose(AAA, longs(), [], state(), NOW)
    assert d.budget_log[-1].max_trades == 6 and "ventaja neta de costes" in d.budget_log[-1].reason


def test_budget_state_survives_restart() -> None:
    p = params(daily_budget={"enabled": True, "initial_trades": 1, "floor_trades": 1, "max_trades": 1})
    a = VotingDirector(reader(noisy_up()), FakeCosts(), p)
    assert a.propose(AAA, longs(), [], state(), NOW) is not None
    b = VotingDirector(reader(noisy_up()), FakeCosts(), p)
    b.load_dict(a.to_dict())
    assert b.propose(AAA, longs(), [], state(), NOW) is None and b.budget_log == a.budget_log


# --- plan por operación ----------------------------------------------------------------------------------------


def test_plan_has_entry_stop_target_and_is_in_the_reason() -> None:
    d = director(trade_plan={"enabled": True, "min_reward_risk": 0.1})
    proposal = d.propose(AAA, longs(), [], state(), NOW)
    assert proposal is not None
    plan = d.plans[AAA]
    assert plan.stop < plan.entry < plan.target
    assert plan.stop == pytest.approx(plan.entry * (1 - proposal.stop_distance))
    assert plan.reward_risk >= 0.1 and "plan: entrada" in proposal.reason and "beneficio/riesgo" in proposal.reason


def test_entry_is_rejected_below_the_required_reward_to_risk() -> None:
    d = director(trade_plan={"enabled": True, "min_reward_risk": 50.0})
    assert d.propose(AAA, longs(), [], state(), NOW) is None
    assert d.last_skip_reason is not None and "menos de las 50 exigidas" in d.last_skip_reason
    assert AAA not in d.plans


def test_reward_to_risk_threshold_is_exactly_the_parameter() -> None:
    d = director(trade_plan={"enabled": True, "min_reward_risk": 0.0001})
    assert d.propose(AAA, longs(), [], state(), NOW) is not None
    rr = d.plans[AAA].reward_risk
    ok = director(trade_plan={"enabled": True, "min_reward_risk": rr - 1e-6})
    no = director(trade_plan={"enabled": True, "min_reward_risk": rr + 1e-6})
    assert ok.propose(AAA, longs(), [], state(), NOW) is not None
    assert no.propose(AAA, longs(), [], state(), NOW) is None


def test_build_plan_short_and_costs() -> None:
    plan = build_plan(AAA, NOW, Direction.SHORT, 100.0, 0.05, 0.20, 0.01, PartialExitConfig())
    assert plan.stop == pytest.approx(105.0) and plan.target == pytest.approx(80.0)
    assert plan.reward_risk == pytest.approx((0.20 - 0.01) / (0.05 + 0.01))


def test_partial_exits_are_described_only_when_enabled() -> None:
    cfgp = PartialExitConfig.from_dict({"enabled": True, "levels": [{"at_r": 1.0, "close_fraction": 0.5}]})
    plan = build_plan(AAA, NOW, L, 100.0, 0.05, 0.20, 0.0, cfgp)
    assert len(plan.partials) == 1 and plan.partials[0].at_price == pytest.approx(105.0)
    assert plan.move_stop_to_breakeven and "parciales: 50% a +1R" in plan.summary()
    assert build_plan(AAA, NOW, L, 100.0, 0.05, 0.20, 0.0, PartialExitConfig()).partials == ()
    with pytest.raises(ValueError, match="close_fraction"):
        PartialExitConfig.from_dict({"enabled": True, "levels": [{"at_r": 1.0, "close_fraction": 1.0}]})


# --- tamaño según volatilidad ----------------------------------------------------------------------------------


def test_volatility_scale_only_reduces() -> None:
    cfgv = VolSizingConfig(enabled=True, short_window=20, min_scale=0.5)
    calm = [0.001, -0.001] * 50
    assert volatility_scale(calm, cfgv)[0] == 1.0
    wild = calm + [0.03, -0.03] * 10
    scale, why = volatility_scale(wild, cfgv)
    assert 0.5 <= scale < 1.0 and "riesgo ×" in why
    assert volatility_scale(wild, VolSizingConfig())[0] == 1.0  # desactivado


def test_director_risks_less_when_recent_volatility_spikes() -> None:
    calm = noisy_up(300, noise=0.004)
    wild_tail = calm[:-20]
    for i in range(20):
        wild_tail.append(wild_tail[-1] * (1.05 if i % 2 else 0.955))
    off = director(wild_tail).propose(AAA, longs(), [], state(), NOW)
    on = director(wild_tail, vol_sizing={"enabled": True, "short_window": 20, "min_scale": 0.5}).propose(
        AAA, longs(), [], state(), NOW
    )
    assert off is not None and on is not None
    assert on.proposed_fraction <= off.proposed_fraction and "volatilidad reciente" in on.reason


# --- evitar la apertura (velas de 1 h) -------------------------------------------------------------------------


NYSE_AAA = Instrument("AAA", AssetClass.STOCK, exchange="NYSE")


MARGIN = timedelta(minutes=5)  # retraso con el que se publica una vela intradía (config/data: intraday)


def hourly(last_start: datetime, n: int = 300) -> tuple[FakeReader, datetime]:
    """Velas de 1 h fechadas por su cierre (la última, en ``last_start``) y la hora a la que se conoce la última."""
    closes = noisy_up(n)
    bars: list[Bar] = []
    prev = closes[0]
    for i, close in enumerate(closes):
        ts = last_start - timedelta(hours=n - 1 - i)
        bars.append(
            Bar(
                NYSE_AAA,
                ts,
                ts + MARGIN,
                prev,
                max(prev, close) * 1.002,
                min(prev, close) * 0.998,
                close,
                1000.0,
            )
        )
        prev = close
    return FakeReader({NYSE_AAA: bars}), last_start + MARGIN


def intraday_director(last_start: datetime, minutes: int = 30) -> tuple[VotingDirector, datetime]:
    data = {**load_config("portfolio"), "avoid_open": {"enabled": True, "minutes": minutes}}
    p = params_from_dict(data, session_close=load_config("data")["session_close"])
    rd, now = hourly(last_start)
    return VotingDirector(rd, FakeCosts(), p), now


def test_no_entry_when_the_order_would_fill_at_the_open() -> None:
    # Enero: NYSE abre 14:30 UTC. El sello de la vela es su CIERRE: una vela que cierra a las 14:40 UTC (9:40 ET) saca
    # la orden dentro de los primeros 30 min de la sesión.
    d, now = intraday_director(datetime(2026, 1, 13, 14, 40, tzinfo=UTC))
    assert d.propose(NYSE_AAA, longs(NYSE_AAA, now), [], state(), now) is None
    assert d.last_skip_reason is not None and "apertura" in d.last_skip_reason


def test_no_entry_after_the_last_bar_of_the_day() -> None:
    # Vela que cierra con la sesión (21:00 UTC = 16:00 ET) → la orden se ejecuta en la apertura del día siguiente
    d, now = intraday_director(datetime(2026, 1, 13, 21, 0, tzinfo=UTC))
    assert d.propose(NYSE_AAA, longs(NYSE_AAA, now), [], state(), now) is None
    assert d.last_skip_reason is not None and "apertura" in d.last_skip_reason


def test_entry_allowed_mid_session_and_window_is_configurable() -> None:
    d, now = intraday_director(datetime(2026, 1, 13, 15, 30, tzinfo=UTC))  # cierra a las 15:30 UTC = 10:30 ET
    assert d.propose(NYSE_AAA, longs(NYSE_AAA, now), [], state(), now) is not None
    # la vela de las 20:30 UTC (15:30 ET) tampoco se bloquea: aún quedan 30 min de sesión
    last, now = intraday_director(datetime(2026, 1, 13, 20, 30, tzinfo=UTC))
    assert last.propose(NYSE_AAA, longs(NYSE_AAA, now), [], state(), now) is not None
    wide, now = intraday_director(datetime(2026, 1, 13, 15, 30, tzinfo=UTC), minutes=90)
    assert wide.propose(NYSE_AAA, longs(NYSE_AAA, now), [], state(), now) is None


@pytest.mark.parametrize("day", [datetime(2026, 1, 12, tzinfo=UTC), datetime(2026, 1, 13, tzinfo=UTC)])
def test_no_entry_at_the_open_of_a_monday_either(day: datetime) -> None:
    """Los lunes la vela anterior es de hace 66 h: parecían velas diarias y se entraba a las 9:45."""
    now = day.replace(hour=14, minute=45)  # 9:45 de Nueva York: cierra la primera vela de 15 min
    data = {**load_config("portfolio"), "avoid_open": {"enabled": True, "minutes": 30}}
    p = params_from_dict(data, session_close=load_config("data")["session_close"])
    bars = session_bars(NYSE_AAA, noisy_up(20), timedelta(minutes=15), now)
    d = VotingDirector(FakeReader({NYSE_AAA: bars}), FakeCosts(), p)
    assert d.propose(NYSE_AAA, longs(NYSE_AAA, now), [], state(), now) is None
    assert d.last_skip_reason is not None and "apertura" in d.last_skip_reason


def utc(day: int, hour: int, minute: int = 0, month: int = 12) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC)


@pytest.mark.parametrize(
    ("last_close", "allowed"),
    [
        (utc(23, 18, 30), True),  # víspera de Nochebuena, 13:30 en Nueva York: sesión normal
        (utc(24, 17, 45), True),  # Nochebuena, 12:45: aún queda un cuarto de hora
        (utc(24, 18), False),  # 13:00: acaba de cerrar
        (utc(24, 18, 30), False),  # la vela de 1 h que data/ fecha a las 13:30
        (utc(27, 18, month=11), False),  # viernes tras Acción de Gracias: también cierra a las 13:00
        (utc(28, 18, 30), True),  # el lunes siguiente, normal
    ],
)
def test_no_entry_after_an_early_close(last_close: datetime, allowed: bool) -> None:
    """El 24 de diciembre Nueva York cierra a las 13:00: una entrada decidida a las 13:05 se quedaba en cola en IBKR
    hasta la apertura del lunes, que es justo lo que ``avoid_open`` evita los demás días."""
    d, now = intraday_director(last_close)
    proposal = d.propose(NYSE_AAA, longs(NYSE_AAA, now), [], state(), now)
    assert (proposal is not None) is allowed
    if not allowed:
        assert d.last_skip_reason is not None and "apertura" in d.last_skip_reason


def test_no_entry_if_the_decision_comes_after_the_close() -> None:
    """Un corte de red a las 15:30: la vela llega con la bolsa cerrada y la orden esperaría a la apertura siguiente."""
    d, now = intraday_director(utc(22, 20, 30))
    assert d.propose(NYSE_AAA, longs(NYSE_AAA, now), [], state(), now) is not None  # a su hora, 15:35, sí
    late = utc(22, 21, 10)  # 16:10
    assert d.propose(NYSE_AAA, longs(NYSE_AAA, late), [], state(), late) is None
    assert d.last_skip_reason is not None and "apertura" in d.last_skip_reason


def test_open_window_of_each_market() -> None:
    config = params_from_dict(load_config("portfolio"), session_close=load_config("data")["session_close"]).avoid_open
    asks = config.fills_in_open_window
    madrid = Instrument("SAN", AssetClass.STOCK, "EUR", "BME")
    assert not asks(madrid, utc(24, 15))  # Madrid no sigue el calendario de Nueva York
    assert asks(madrid, utc(24, 8, 10)) and asks(madrid, utc(24, 17)) and asks(madrid, utc(26, 11))  # sábado
    assert asks(NYSE_AAA, utc(25, 16)) and asks(NYSE_AAA, utc(26, 16))  # Navidad y sábado
    # Una bolsa sin horario propio (el escáner de IBKR también da AMEX y BATS) usa el de por defecto, como en data/.
    amex = Instrument("AAA", AssetClass.STOCK, exchange="AMEX")
    assert asks(amex, utc(22, 14, 35)) and not asks(amex, utc(22, 16))
    # Cripto y forex no tienen apertura: sin bolsa heredaban el horario de Nueva York.
    assert not asks(Instrument("BTC/USD", AssetClass.CRYPTO), utc(26, 3))
    assert not asks(Instrument("EUR/USD", AssetClass.FOREX), utc(22, 3))


def test_daily_bars_are_not_affected_by_avoid_open() -> None:
    data = {**load_config("portfolio"), "avoid_open": {"enabled": True, "minutes": 600}}
    p = params_from_dict(data, session_close=load_config("data")["session_close"])
    assert VotingDirector(reader(noisy_up()), FakeCosts(), p).propose(AAA, longs(), [], state(), NOW) is not None


# --- configuración ---------------------------------------------------------------------------------------------


def test_config_without_the_new_sections_changes_nothing() -> None:
    data = {
        k: v
        for k, v in load_config("portfolio").items()
        if k not in ("daily_budget", "trade_plan", "vol_sizing", "partial_exits", "avoid_open")
    }
    p = params_from_dict(data)
    assert not (p.daily_budget.enabled or p.trade_plan.enabled or p.vol_sizing.enabled or p.avoid_open.enabled)
    assert VotingDirector(reader(noisy_up()), FakeCosts(), p).propose(AAA, longs(), [], state(), NOW) is not None


def test_example_config_loads_the_new_sections() -> None:
    p = load_params()
    assert p.daily_budget.enabled and p.daily_budget.max_trades <= (p.hard_max_trades or 99)
    assert p.trade_plan.min_reward_risk == 2.0 and p.partial_exits.enabled is True  # encendido el 14 dic
    assert p.avoid_open.enabled and "NYSE" in p.avoid_open.sessions
    assert p.hard_max_trades == load_config("risk_limits")["max_trades_per_day"]


def test_decision_35_takes_effect_with_base_risk_two_percent() -> None:
    d = director(base_risk=0.02)
    proposal = d.propose(AAA, longs(), [], state(), NOW)
    assert proposal is not None and proposal.proposed_fraction == pytest.approx(0.02)


def test_partials_exist_even_with_trade_plan_off() -> None:
    """Fallo visto en la Surface (21 dic): con trade_plan apagado no había niveles de salida parcial y el parcial a
    +1R con stop a la entrada nunca podía saltar. Ahora hay niveles, sin objetivo ni filtro de beneficio/riesgo."""
    on = {"enabled": True, "levels": [{"at_r": 0.5, "close_fraction": 0.5}], "trail_after_first": True}
    d = director(trade_plan={"enabled": False}, partial_exits=on)
    proposal = d.propose(AAA, longs(), [], state(), NOW)
    assert proposal is not None
    plan = d.plans[AAA]
    assert plan.partials[0].at_r == 0.5
    assert plan.partials[0].at_price == pytest.approx(plan.entry * (1 + 0.5 * proposal.stop_distance))
    assert plan.move_stop_to_breakeven and plan.trail_after_partial
    assert "parciales: 50% a +0.5R" in proposal.reason and "objetivo" not in proposal.reason
    # La entrada es la misma que sin parciales: solo cambian las salidas.
    off = director(trade_plan={"enabled": False}, partial_exits={"enabled": False})
    other = off.propose(AAA, longs(), [], state(), NOW)
    assert other is not None and other.proposed_fraction == proposal.proposed_fraction and AAA not in off.plans
