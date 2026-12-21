"""Tests del margen: ``max_gross_exposure`` > 1 permite más posiciones a la vez sin subir el riesgo por operación."""

from __future__ import annotations

import pytest

from core.contracts import AssetClass, Direction, Instrument, PortfolioState, Position, RiskDecision
from risk.risk_engine import RiskEngine
from tests.helpers_risk import AAPL, NOW, ZeroCosts, limits, proposal


def _engine(gross: float) -> RiskEngine:
    return RiskEngine(limits(max_gross_exposure=gross, risk_per_trade=0.02, allow_short=True), ZeroCosts())


def _held(n: int, qty: float = 15, price: float = 100.0) -> tuple[Position, ...]:
    """``n`` largos de 1 500 cada uno (15 % de 10 000)."""
    return tuple(Position(Instrument(f"S{k}", AssetClass.STOCK), qty, price, price) for k in range(n))


def _state(cash: float, *positions: Position) -> PortfolioState:
    equity = cash + sum(p.quantity * p.last_price for p in positions)
    return PortfolioState(NOW, 10_000, cash, equity, equity, equity, positions)


def test_sin_margen_las_posiciones_no_pasan_del_capital() -> None:
    st = _state(10_000 - 6 * 1_500, *_held(6))  # 9 000 invertidos, 1 000 libres
    verdict = _engine(1.0).evaluate(proposal(AAPL, fraction=0.02, stop=0.1), st, 100.0, NOW)
    assert verdict.decision is RiskDecision.REDUCE
    assert verdict.approved_quantity == 10  # solo 1 000


def test_con_margen_cabe_otra_posicion_completa() -> None:
    st = _state(10_000 - 6 * 1_500, *_held(6))
    verdict = _engine(1.5).evaluate(proposal(AAPL, fraction=0.02, stop=0.1), st, 100.0, NOW)
    assert verdict.decision is RiskDecision.APPROVE
    assert verdict.approved_quantity == 20  # 2 % de riesgo con stop 10 % = 2 000, igual que sin margen


def test_el_margen_no_sube_el_riesgo_por_operacion() -> None:
    st = _state(10_000)
    sin = _engine(1.0).evaluate(proposal(AAPL, fraction=0.05, stop=0.2), st, 100.0, NOW)
    con = _engine(2.0).evaluate(proposal(AAPL, fraction=0.05, stop=0.2), st, 100.0, NOW)
    assert sin.approved_quantity == con.approved_quantity == 10  # 2 % de 10 000 / (100 × 20 %)


def test_el_total_nunca_pasa_de_las_veces_la_equity() -> None:
    # Tras pérdidas: equity 8 000; con 1,5 el total puede llegar a 12 000, no a 15 000 (capital asignado).
    held = _held(7, qty=15)  # 10 500
    st = _state(8_000 - 10_500, *held)
    verdict = _engine(1.5).evaluate(proposal(AAPL, fraction=0.02, stop=0.1), st, 100.0, NOW)
    assert verdict.approved_quantity == 15  # 12 000 − 10 500 = 1 500
    assert verdict.checks["gross_exposure"]
    assert any("poder de compra" in r for r in verdict.reasons)


def test_los_cortos_cuentan_para_el_margen() -> None:
    short = Position(Instrument("X", AssetClass.STOCK), -60, 100.0, 100.0)  # 6 000 en corto
    st = _state(16_000, short)  # equity 10 000
    verdict = _engine(1.5).evaluate(proposal(AAPL, Direction.SHORT, fraction=0.05, stop=0.01), st, 100.0, NOW)
    assert verdict.approved_quantity == 20  # tope por activo (20 %); hueco del margen 15 000 − 6 000 = 9 000
    st2 = _state(24_000, Position(Instrument("X", AssetClass.STOCK), -140, 100.0, 100.0))  # 14 000 en corto
    v2 = _engine(1.5).evaluate(proposal(AAPL, fraction=0.05, stop=0.01), st2, 100.0, NOW)
    assert v2.approved_quantity == 10  # 15 000 − 14 000


@pytest.mark.parametrize("bad", [2.01, 3.0])
def test_mas_del_doble_no_se_acepta(bad: float) -> None:
    with pytest.raises(ValueError, match="max_gross_exposure"):
        limits(max_gross_exposure=bad)
