"""S36: el director pondera por tipo de mercado (C30) y acepta el stop sugerido por key_levels_v1. Sin red."""

from __future__ import annotations

from datetime import timedelta

import pytest

from core.config import load_config
from core.contracts import Direction, Horizon, MarketEvent
from events.regime import STRATEGIES_BY_MARKET_TYPE
from portfolio.director import VotingDirector
from portfolio.market_context import (
    MarketTypeConfig,
    SuggestedStopConfig,
    market_type_label,
    market_type_multipliers,
    suggested_stop_distance,
)
from tests.helpers_portfolio import NOW, FakeCosts, params, sig, state
from tests.test_portfolio_gestion_pro import AAA, longs, noisy_up, reader

MAPPING = {k: list(v) for k, v in STRATEGIES_BY_MARKET_TYPE.items()}


def type_event(label: str, at=NOW - timedelta(hours=1)) -> MarketEvent:  # type: ignore[no-untyped-def]
    return MarketEvent(
        event_id=f"tipo_mercado:SPY:{label}:{at:%Y-%m-%d}",
        detected_at=at,
        category="tipo_mercado",
        instruments=(),
        impact=0.5,
        expected_direction=Direction.FLAT,
        urgency=0.0,
        confidence=0.5,
        summary="x",
    )


def test_el_reparto_de_la_config_coincide_con_events_regime() -> None:
    raw = load_config("portfolio")["market_type"]["strategies"]
    assert {k: tuple(v) for k, v in raw.items()} == dict(STRATEGIES_BY_MARKET_TYPE)


def test_apagado_por_defecto() -> None:
    p = params()
    assert p.market_type.enabled is False and p.suggested_stop.enabled is False
    d = VotingDirector(reader(noisy_up()), FakeCosts(), p)
    d.propose(AAA, longs(), [type_event("lateral")], state(), NOW)
    assert d.last_market_type is None


def test_etiqueta_vigente_y_multiplicadores() -> None:
    cfg = MarketTypeConfig(enabled=True, strategies={k: tuple(v) for k, v in MAPPING.items()})
    assert market_type_label([type_event("tendencia")], NOW, cfg) == "tendencia"
    assert market_type_label([], NOW, cfg) is None
    assert market_type_label([type_event("tendencia", NOW - timedelta(days=9))], NOW, cfg) is None
    mult = market_type_multipliers("tendencia", cfg)
    assert mult["trend_v1"] == 1.5 and mult["mean_reversion_v1"] == 0.5 and mult["panic_rebound_v1"] == 0.5
    assert "seasonality_v1" not in mult
    assert market_type_multipliers(None, cfg) == {}
    assert market_type_multipliers("tendencia", MarketTypeConfig()) == {}  # apagado


def test_evento_futuro_da_lookahead() -> None:
    from core.contracts import LookAheadError

    cfg = MarketTypeConfig(enabled=True, strategies={k: tuple(v) for k, v in MAPPING.items()})
    with pytest.raises(LookAheadError):
        market_type_label([type_event("lateral", NOW + timedelta(hours=1))], NOW, cfg)


def test_config_invalida() -> None:
    with pytest.raises(ValueError):
        MarketTypeConfig(enabled=True)  # sin estrategias
    with pytest.raises(ValueError):
        MarketTypeConfig.from_dict({"enabled": "si"})
    with pytest.raises(ValueError):
        SuggestedStopConfig.from_dict({"enabled": 1})


def test_el_director_pesa_las_estrategias_que_encajan() -> None:
    long_trend = [sig("trend_v1", AAA, Direction.LONG), sig("mean_reversion_v1", AAA, Direction.SHORT)]
    market = {"enabled": True, "strategies": MAPPING}
    d_trend = VotingDirector(reader(noisy_up()), FakeCosts(), params(market_type=market))
    d_range = VotingDirector(reader(noisy_up()), FakeCosts(), params(market_type=market))
    base = VotingDirector(reader(noisy_up()), FakeCosts(), params())
    p_trend = d_trend.propose(AAA, long_trend, [type_event("tendencia")], state(), NOW)
    p_range = d_range.propose(AAA, long_trend, [type_event("lateral")], state(), NOW)
    p_base = base.propose(AAA, long_trend, [], state(), NOW)
    assert d_trend.last_market_type == "tendencia" and d_range.last_market_type == "lateral"
    assert p_base is None  # empate sin contexto: no hay entrada
    assert p_trend is not None and p_trend.direction is Direction.LONG and "mercado tendencia" in p_trend.reason
    assert p_range is None or p_range.direction is Direction.SHORT


def test_stop_sugerido_valido_se_usa_y_se_explica() -> None:
    cfg = SuggestedStopConfig(enabled=True)
    s = sig("key_levels_v1", AAA, Direction.LONG)
    s = type(s)(
        s.strategy_id,
        s.instrument,
        s.generated_at,
        s.direction,
        s.strength,
        s.confidence,
        Horizon.MEDIUM,
        "cerca de soporte 98.00; stop sugerido 95.00 (-5.0%)",
    )
    got = suggested_stop_distance([s], Direction.LONG, 100.0, cfg, minimum=0.005, maximum=0.30)
    assert got is not None and got[0] == pytest.approx(0.05) and "key_levels_v1" in got[1]
    # del lado equivocado, fuera de rango, otra dirección o apagado → None
    assert suggested_stop_distance([s], Direction.LONG, 90.0, cfg, minimum=0.005, maximum=0.30) is None
    assert suggested_stop_distance([s], Direction.LONG, 100.0, cfg, minimum=0.005, maximum=0.04) is None
    assert suggested_stop_distance([s], Direction.SHORT, 100.0, cfg, minimum=0.005, maximum=0.30) is None
    assert (
        suggested_stop_distance([s], Direction.LONG, 100.0, SuggestedStopConfig(), minimum=0.005, maximum=0.3) is None
    )


def test_el_director_usa_el_stop_sugerido_en_la_propuesta() -> None:
    price = reader(noisy_up()).latest(AAA, as_of=NOW, count=1)[-1].close
    level = price * 0.93
    base_signals = longs()
    ks = sig("key_levels_v1", AAA, Direction.LONG)
    ks = type(ks)(
        ks.strategy_id,
        ks.instrument,
        ks.generated_at,
        ks.direction,
        ks.strength,
        ks.confidence,
        Horizon.MEDIUM,
        f"soporte; stop sugerido {level:.4f} (-7.0%)",
    )
    on = VotingDirector(reader(noisy_up()), FakeCosts(), params(suggested_stop={"enabled": True}))
    off = VotingDirector(reader(noisy_up()), FakeCosts(), params())
    p_on = on.propose(AAA, [*base_signals, ks], [], state(), NOW)
    p_off = off.propose(AAA, [*base_signals, ks], [], state(), NOW)
    assert p_on is not None and p_off is not None
    assert p_on.stop_distance == pytest.approx(0.07, abs=1e-3) and "stop sugerido por key_levels_v1" in p_on.reason
    assert p_off.stop_distance != p_on.stop_distance
