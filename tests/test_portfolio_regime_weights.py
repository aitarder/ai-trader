"""Pesos por tipo de mercado aprendidos (portfolio/regime_weights.py) y su uso en el director (market_type.weights)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from core.contracts import Direction
from portfolio.director import VotingDirector
from portfolio.market_context import MarketTypeConfig, market_type_label, market_type_multipliers
from portfolio.regime_weights import (
    LearnSettings,
    RegimeOutcome,
    learn_weights,
    multiplier_from_t,
    regime_stats,
    t_statistic,
    weights_yaml,
)
from tests.helpers_portfolio import NOW, FakeCosts, params, sig, state
from tests.test_portfolio_gestion_pro import AAA, noisy_up, reader
from tests.test_portfolio_s36 import type_event

T0 = datetime(2020, 1, 1, tzinfo=UTC)


def outcomes(label: str, sid: str, values: list[float]) -> list[RegimeOutcome]:
    return [RegimeOutcome(label, sid, v, T0 + timedelta(days=i)) for i, v in enumerate(values)]


def test_t_y_multiplicador() -> None:
    assert t_statistic([]) == 0.0 and t_statistic([1.0, 1.0]) == 0.0
    assert t_statistic([0.01, 0.03]) > 0
    s = LearnSettings(min_samples=5)
    assert multiplier_from_t(10.0, 4, s) == 1.0  # pocos votos: no se toca
    assert multiplier_from_t(0.0, 50, s) == 1.0
    assert multiplier_from_t(10.0, 50, s) == pytest.approx(1.5, abs=0.01)
    assert multiplier_from_t(-10.0, 50, s) == pytest.approx(0.5, abs=0.01)
    assert 1.0 < multiplier_from_t(1.0, 50, s) < 1.5


def test_aprende_quien_gana_en_cada_tipo() -> None:
    good = [0.01 + 0.002 * (i % 3) for i in range(40)]
    bad = [-v for v in good]
    data = (
        outcomes("tendencia", "trend_v1", good)
        + outcomes("lateral", "trend_v1", bad)
        + outcomes("lateral", "mean_reversion_v1", good)
        + outcomes("tendencia", "mean_reversion_v1", good[:3])  # muy pocos: queda en 1
    )
    absolute = LearnSettings(min_samples=30, relative=False)
    table = learn_weights(data, absolute)
    assert table["tendencia"]["trend_v1"] > 1.4 and table["lateral"]["trend_v1"] < 0.6
    assert table["lateral"]["mean_reversion_v1"] > 1.4 and table["tendencia"]["mean_reversion_v1"] == 1.0
    stats = {(s.label, s.strategy_id): s for s in regime_stats(data, absolute)}
    assert stats[("lateral", "trend_v1")].hit_rate == 0.0 and stats[("tendencia", "trend_v1")].n == 40
    assert learn_weights(data, absolute) == learn_weights(
        list(reversed(data)), absolute
    )  # determinista, sin depender del orden
    text = weights_yaml(table)
    assert "lateral: {mean_reversion_v1: " in text and text.startswith("    ")


def test_relativo_compara_con_las_demas_del_mismo_tipo() -> None:
    noise = [0.002 * ((i % 5) - 2) for i in range(40)]
    worse = [-0.02 + v for v in noise]
    less_bad = [-0.005 + v for v in noise]
    data = outcomes("lateral", "trend_v1", worse) + outcomes("lateral", "tsmom_v1", less_bad)
    absolute = learn_weights(data, LearnSettings(relative=False))["lateral"]
    relative = learn_weights(data)["lateral"]
    assert absolute["trend_v1"] < 1 and absolute["tsmom_v1"] < 1  # las dos pierden: las dos bajan (no cambia nada)
    assert relative["tsmom_v1"] > 1 > relative["trend_v1"]  # la que pierde menos pesa más que la otra


def test_ajustes_invalidos() -> None:
    with pytest.raises(ValueError):
        LearnSettings(min_samples=1)
    with pytest.raises(ValueError):
        LearnSettings(weight_min=0)
    with pytest.raises(ValueError):
        LearnSettings(weight_max=0.9)


def test_tabla_de_la_config_manda_sobre_el_reparto_fijo() -> None:
    cfg = MarketTypeConfig.from_dict(
        {
            "enabled": True,
            "strategies": {"tendencia": ["trend_v1"], "lateral": ["mean_reversion_v1"]},
            "weights": {"tendencia": {"trend_v1": 0.6, "momentum_v1": 1.4}, "panico": {"panic_rebound_v1": 1.3}},
        }
    )
    assert market_type_multipliers("tendencia", cfg) == {"trend_v1": 0.6, "momentum_v1": 1.4}
    assert market_type_multipliers("lateral", cfg) == {"mean_reversion_v1": 1.5, "trend_v1": 0.5}  # sin tabla: fijo
    assert market_type_label([type_event("panico")], NOW, cfg) == "panico"  # solo está en la tabla
    only_weights = MarketTypeConfig.from_dict({"enabled": True, "weights": {"lateral": {"trend_v1": 0.5}}})
    assert market_type_multipliers("lateral", only_weights) == {"trend_v1": 0.5}
    assert market_type_multipliers("tendencia", only_weights) == {}
    assert market_type_multipliers("lateral", MarketTypeConfig(weights={"lateral": {"trend_v1": 0.5}})) == {}


def test_tabla_invalida() -> None:
    with pytest.raises(ValueError):
        MarketTypeConfig.from_dict({"enabled": True, "weights": {"lateral": {"trend_v1": "mucho"}}})
    with pytest.raises(ValueError):
        MarketTypeConfig.from_dict({"enabled": True, "weights": {"lateral": {"trend_v1": 11}}})
    with pytest.raises(ValueError):
        MarketTypeConfig.from_dict({"enabled": True, "weights": {"lateral": ["trend_v1"]}})
    with pytest.raises(ValueError):
        MarketTypeConfig.from_dict({"enabled": True})


def test_el_director_usa_la_tabla_aprendida() -> None:
    votes = [sig("trend_v1", AAA, Direction.LONG), sig("mean_reversion_v1", AAA, Direction.SHORT)]
    market = {"enabled": True, "weights": {"lateral": {"trend_v1": 0.5, "mean_reversion_v1": 1.5}}}
    d = VotingDirector(reader(noisy_up()), FakeCosts(), params(market_type=market))
    p = d.propose(AAA, votes, [type_event("lateral")], state(), NOW)
    assert d.last_market_type == "lateral"
    assert p is None or p.direction is Direction.SHORT  # en lateral pesa más la reversión que la tendencia
    flipped = {"enabled": True, "weights": {"lateral": {"trend_v1": 1.5, "mean_reversion_v1": 0.5}}}
    d2 = VotingDirector(reader(noisy_up()), FakeCosts(), params(market_type=flipped))
    p2 = d2.propose(AAA, votes, [type_event("lateral")], state(), NOW)
    assert p2 is not None and p2.direction is Direction.LONG and "mercado lateral" in p2.reason
