"""Tope de exposición por clase de activo y bajada de riesgo en rachas malas (propuesta del 14 dic)."""

from __future__ import annotations

import pytest

from core.contracts import RiskDecision
from risk.risk_engine import RiskEngine
from tests.helpers_risk import AAPL, SPY, ZeroCosts, limits, proposal, state


def test_tope_por_clase_deja_mas_a_un_etf_que_a_una_accion() -> None:
    lim = limits(risk_per_trade=0.02, max_exposure_by_class={"etf": 0.35})
    gate = RiskEngine(lim, ZeroCosts())
    etf = gate.evaluate(proposal(SPY, fraction=0.02, stop=0.03), state(), 100.0, state().as_of)
    stock = gate.evaluate(proposal(AAPL, fraction=0.02, stop=0.03), state(), 100.0, state().as_of)
    assert etf.approved_quantity == pytest.approx(35)  # 35 % de 10.000 a 100
    assert stock.approved_quantity == pytest.approx(20)  # sin entrada propia: max_exposure_per_asset
    assert "exposición por activo limitada a 35%" in etf.reasons[-1]


def test_rachas_bajan_el_riesgo_de_las_entradas_nuevas() -> None:
    lim = limits(
        risk_per_trade=0.005,
        drawdown_scaling=[{"at": 0.05, "scale": 0.5}, {"at": 0.075, "scale": 0.25}],
    )
    gate = RiskEngine(lim, ZeroCosts())
    p = proposal(SPY, fraction=0.005, stop=0.05)
    normal = gate.evaluate(p, state(equity=9_700, peak=10_000, day_start=9_700), 100.0, p.created_at)
    half = gate.evaluate(p, state(equity=9_400, peak=10_000, day_start=9_400), 100.0, p.created_at)
    quarter = gate.evaluate(p, state(equity=9_200, peak=10_000, day_start=9_200), 100.0, p.created_at)
    assert normal.approved_quantity == pytest.approx(10)
    assert half.approved_quantity == pytest.approx(5) and half.decision is RiskDecision.REDUCE
    assert quarter.approved_quantity == pytest.approx(2) or quarter.approved_quantity == pytest.approx(2.5)
    assert any("racha mala" in r for r in half.reasons)


def test_limites_mal_escritos_no_arrancan() -> None:
    with pytest.raises(ValueError):
        limits(max_exposure_by_class={"etf": 1.5})
    with pytest.raises(ValueError):
        limits(drawdown_scaling=[{"at": 0.05}])
    assert limits().drawdown_scale(0.5) == 1.0
