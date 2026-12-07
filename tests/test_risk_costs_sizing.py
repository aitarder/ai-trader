"""Decisión #30: la cantidad aprobada descuenta los costes (pérdida al stop + costes <= riesgo por operación)."""

from __future__ import annotations

from core.contracts import Direction, Instrument, RiskDecision
from risk.costs import CostModel
from risk.quantity import QuantityRules
from risk.risk_engine import RiskEngine
from tests.helpers_risk import AAPL, NOW, SPY, ZeroCosts, limits, proposal, state

PRICE = 100.0
# Capital 10 000, riesgo 0,5 % = 50; stop 5 % → 5 por unidad: sin costes caben 10 unidades.


class ProportionalCosts:
    """1 % del valor de la operación."""

    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        return 0.01 * abs(quantity) * price


class FixedCosts:
    """Coste fijo por operación (como una comisión mínima), si hay cantidad."""

    def __init__(self, amount: float) -> None:
        self.amount = amount

    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        return self.amount if quantity != 0 else 0.0


class SignRecorder:
    """Coste mayor en compras (impuesto) y guarda los signos recibidos."""

    def __init__(self) -> None:
        self.signs: set[float] = set()

    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        self.signs.add(1.0 if quantity > 0 else -1.0)
        return (0.02 if quantity > 0 else 0.0) * abs(quantity) * price


def test_sin_costes_no_cambia_nada() -> None:
    verdict = RiskEngine(limits(), ZeroCosts()).evaluate(proposal(), state(), PRICE, NOW)
    assert verdict.decision is RiskDecision.APPROVE
    assert verdict.approved_quantity == 10


def test_los_costes_reducen_la_cantidad() -> None:
    gate = RiskEngine(limits(), ProportionalCosts())
    verdict = gate.evaluate(proposal(), state(), PRICE, NOW)
    # 5q + 1q = 6q <= 50 → 8,33 → 8 unidades enteras
    assert verdict.decision is RiskDecision.REDUCE
    assert verdict.approved_quantity == 8
    assert any("costes" in r for r in verdict.reasons)
    total = verdict.approved_quantity * PRICE * 0.05 + verdict.estimated_costs
    assert total <= 10_000 * 0.005 + 1e-9


def test_con_costes_reales_el_riesgo_total_no_pasa_del_marcado() -> None:
    model = CostModel.from_config()
    rules = QuantityRules.from_config()
    gate = RiskEngine(limits(), model, quantity_rules=rules)
    for instrument in (SPY, AAPL):
        for stop in (0.02, 0.05, 0.10):
            verdict = gate.evaluate(proposal(instrument, stop=stop), state(), PRICE, NOW)
            if verdict.approved_quantity > 0:
                total = verdict.approved_quantity * PRICE * stop + model.estimate(
                    instrument, verdict.approved_quantity, PRICE
                )
                assert total <= 10_000 * 0.005 + 1e-9


def test_los_costes_se_estiman_con_el_signo_de_la_operacion() -> None:
    recorder = SignRecorder()
    gate = RiskEngine(limits(allow_short=True), recorder)
    long_v = gate.evaluate(proposal(), state(), PRICE, NOW)
    assert recorder.signs == {1.0}
    # compra con impuesto del 2 %: 5q + 2q <= 50 → 7 unidades
    assert long_v.approved_quantity == 7
    recorder.signs.clear()
    short_v = gate.evaluate(proposal(direction=Direction.SHORT), state(), PRICE, NOW)
    assert -1.0 in recorder.signs
    assert short_v.approved_quantity == 10  # la venta no paga impuesto


def test_si_con_costes_no_cabe_ni_el_minimo_se_bloquea_con_motivo() -> None:
    # Sin costes caben 10 unidades; con 60 de comisión fija, ni 1 unidad (5 + 60 > 50).
    assert RiskEngine(limits(), ZeroCosts()).evaluate(proposal(), state(), PRICE, NOW).approved_quantity == 10
    verdict = RiskEngine(limits(), FixedCosts(60.0)).evaluate(proposal(), state(), PRICE, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    assert verdict.approved_quantity == 0
    text = " ".join(verdict.reasons)
    assert "costes" in text and "mínimo operable" in text
