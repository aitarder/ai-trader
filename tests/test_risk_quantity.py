"""Tests de ``risk/quantity.py`` (paso y mínimo por activo), del tope de comisión y de su uso en ``RiskEngine``."""

from __future__ import annotations

import math
import random

import pytest

from core.config import load_config
from core.contracts import AssetClass, Direction, Instrument, Position, RiskDecision
from risk.costs import CostModel, CostParams
from risk.quantity import DEFAULT_RULES, QuantityRule, QuantityRules
from risk.risk_engine import RiskEngine, round_quantity
from tests.helpers_risk import AAPL, BTC, NOW, SPY, ZeroCosts, limits, proposal, state

EUR = Instrument("EUR/USD", AssetClass.FOREX)
ES = Instrument("ES", AssetClass.FUTURE)
SPX = Instrument("SPX", AssetClass.INDEX)
ETH = Instrument("ETH-USD", AssetClass.CRYPTO)

# Un broker hipotético que sí admitiera fracciones de acción por API (p. ej. para un segundo broker futuro).
FRACTIONAL_STOCKS = QuantityRules.from_dict({"stock": {"step": 0.0001, "min": 0.0001}})

# ------------------------------------------------------------------ QuantityRule


@pytest.mark.parametrize(
    ("step", "minimum", "quantity", "expected"),
    [
        (1, 1, 0.6, 0.0),  # el caso de Sebas: 0,6 acciones → 0 con acciones enteras
        (1, 1, 1.0, 1.0),
        (1, 1, 10.999, 10.0),
        (1, 1, 9.9999999999, 10.0),  # error de coma flotante: cuenta como 10
        (0.0001, 0.0001, 0.6, 0.6),
        (0.0001, 0.0001, 0.12345678, 0.1234),
        (0.0001, 0.0001, 0.00009, 0.0),
        (1e-8, 1e-8, 0.123456789, 0.12345678),
        (0.1, 0.1, 0.3, 0.3),  # 0,1 × 3 no da 0,30000000000000004 ni 0,2
        (0.001, 0.01, 0.0099, 0.0),  # paso fino pero mínimo mayor
        (0.001, 0.01, 0.0123, 0.012),
        (1e-8, 1e-8, 10.0, 10.0),
        (1e-8, 1e-8, 100_000.0, 100_000.0),
        (1, 1, 9.9999995, 9.0),  # demasiado lejos del entero para ser error de coma flotante
        (5, 5, 14, 10.0),
    ],
)
def test_round_down(step: float, minimum: float, quantity: float, expected: float) -> None:
    assert QuantityRule(step, minimum).round_down(quantity) == expected


@pytest.mark.parametrize("bad", [0.0, -1.0, math.nan, math.inf, -math.inf])
def test_round_down_invalid_is_zero(bad: float) -> None:
    assert QuantityRule(1, 1).round_down(bad) == 0.0


def test_round_down_never_goes_up_random() -> None:
    rng = random.Random(7)
    for step in (1.0, 0.0001, 1e-8, 0.5, 25.0):
        rule = QuantityRule(step, step)
        for _ in range(2000):
            q = rng.uniform(0, 1000) * rng.choice([1e-6, 1e-3, 1, 10])
            r = rule.round_down(q)
            assert r <= q * (1 + 1e-9)
            assert r == 0 or rule.accepts(r)
            assert q - r < step * (1 + 1e-6) or r == 0


@pytest.mark.parametrize("quantity", [5.0, 10.0, 100.0, 100_000.0, 123_456.78901234])
def test_round_down_many_steps_never_adds_one(quantity: float) -> None:
    """Con paso 1e-8 hay millones de pasos: la tolerancia no puede colar un paso de más (hallazgo de revisión)."""
    assert QuantityRule(1e-8, 1e-8).round_down(quantity) == quantity
    assert QuantityRule(1e-8, 1e-8).round_down(quantity * (1 - 1e-12)) <= quantity


def test_accepts_rejects_off_step_large_quantities() -> None:
    crypto = QuantityRule(1e-8, 1e-8)
    assert not crypto.accepts(5.000000005) and not crypto.accepts(10.0000000049)
    assert crypto.accepts(5.00000001) and crypto.accepts(123_456.78901234)


def test_accepts() -> None:
    whole = QuantityRule(1, 1)
    assert whole.accepts(3) and not whole.accepts(2.5) and not whole.accepts(0) and not whole.accepts(-1)
    crypto = QuantityRule(1e-8, 1e-4)
    assert crypto.accepts(0.12345678) and not crypto.accepts(0.00001) and not crypto.accepts(0.123456789)
    assert QuantityRule(0.1, 0.1).accepts(0.1 + 0.2)


def test_fractional_flag() -> None:
    assert not QuantityRule(1, 1).fractional and not QuantityRule(5, 5).fractional
    assert QuantityRule(0.5, 0.5).fractional and QuantityRule(1.5, 1.5).fractional
    assert QuantityRule(1e-8, 1e-8).fractional and QuantityRule(1e-6, 1e-6).fractional


def test_numpy_scalars() -> None:
    np = pytest.importorskip("numpy")
    rule = QuantityRule(1e-8, 1e-8)
    assert rule.round_down(np.float64(0.123456789)) == 0.12345678
    assert rule.accepts(np.float64(0.12345678))
    assert QuantityRule(np.float64(1.0), np.float64(1.0)).round_down(np.float64(3.5)) == 3.0


@pytest.mark.parametrize(
    ("step", "minimum"), [(0, 1), (-1, 1), (1, 0.5), (math.nan, 1), (1, math.inf), (2, 3), (1e-8, 1.5e-8)]
)
def test_rule_validation(step: float, minimum: float) -> None:
    with pytest.raises(ValueError):
        QuantityRule(step, minimum)


# ------------------------------------------------------------------ QuantityRules (config)


def test_defaults_without_section() -> None:
    rules = QuantityRules.from_dict(None)
    for instrument in (AAPL, SPY, ES, SPX):
        assert rules.rule_for(instrument) == QuantityRule(1, 1)
    for instrument in (BTC, EUR):
        assert rules.rule_for(instrument) == QuantityRule(1e-8, 1e-8)
    assert QuantityRules().by_class == DEFAULT_RULES


def test_config_file_matches_ibkr_reality() -> None:
    """La config de ejemplo: acciones y ETF enteras (IBKR no acepta fracciones por API), cripto con 8 decimales."""
    rules = QuantityRules.from_config()
    assert not rules.rule_for(AAPL).fractional and not rules.rule_for(SPY).fractional
    assert rules.rule_for(BTC).step == 1e-8
    assert QuantityRules.from_dict(load_config("risk_limits")["quantity"]) == rules


def test_partial_section_keeps_defaults_and_symbol_override() -> None:
    rules = QuantityRules.from_dict(
        {"crypto": {"step": 1e-8, "min": 1e-8, "symbols": {"BTC-USD": {"step": 1e-8, "min": 0.0001}}}}
    )
    assert rules.rule_for(BTC).min_quantity == 0.0001
    assert rules.rule_for(ETH).min_quantity == 1e-8
    assert rules.rule_for(AAPL) == QuantityRule(1, 1)  # clase no mencionada → por defecto
    # el mismo símbolo en otra clase no hereda la excepción
    assert rules.rule_for(Instrument("BTC-USD", AssetClass.STOCK)) == QuantityRule(1, 1)


def test_min_defaults_to_step() -> None:
    assert QuantityRules.from_dict({"stock": {"step": 0.01}}).rule_for(AAPL) == QuantityRule(0.01, 0.01)


@pytest.mark.parametrize(
    "section",
    [
        {"bonds": {"step": 1}},
        {"stock": {"step": 1, "lot": 100}},
        {"stock": {"step": "1"}},
        {"stock": {"step": True}},
        {"stock": {"step": 1, "min": 0.5}},
        {"stock": {}},
        {"stock": 1},
        {"stock": {"step": 1, "symbols": [1]}},
        {"stock": {"step": 1, "symbols": {"AAPL": {"step": 1, "symbols": {}}}}},
        [1, 2],
    ],
)
def test_invalid_sections(section: object) -> None:
    with pytest.raises(ValueError):
        QuantityRules.from_dict(section)  # type: ignore[arg-type]


# ------------------------------------------------------------------ tope de comisión (IBKR Pro Fixed)


def test_commission_max_rate_caps_small_orders() -> None:
    model = CostModel(
        {AssetClass.STOCK: CostParams(commission_per_unit=0.005, commission_min=1.0, commission_max_rate=0.01)}
    )
    # 1 acción de 50 $: mínimo 1 $ pero tope 1 % de 50 = 0,50 $ (IBKR cobra el tope si es menor que el mínimo)
    assert model.estimate(AAPL, 1, 50.0) == pytest.approx(0.5)
    # 10 acciones de 200 $: 0,05 $ → mínimo 1 $, por debajo del tope de 20 $
    assert model.estimate(AAPL, 10, 200.0) == pytest.approx(1.0)
    # 1000 acciones de 0,10 $: 5 $ por acción, tope 1 % de 100 $ = 1 $
    assert model.estimate(AAPL, 1000, 0.10) == pytest.approx(1.0)


def test_commission_max_rate_from_config() -> None:
    model = CostModel.from_config()
    assert model.params_for(AAPL).commission_max_rate == 0.01
    assert model.params_for(SPY).commission_max_rate == 0.01
    assert model.params_for(BTC).commission_max_rate == 0.01
    assert model.params_for(Instrument("ES", AssetClass.FUTURE)).commission_max_rate == 0.0
    with pytest.raises(ValueError):
        CostModel.from_dict({"stock": {"commission_max_rate": -0.01}})


# ------------------------------------------------------------------ RiskEngine con reglas


def test_round_quantity_compatible_default() -> None:
    assert round_quantity(AAPL, 10.7, QuantityRules()) == 10.0
    assert round_quantity(BTC, 0.123456789, QuantityRules()) == 0.12345678
    assert round_quantity(AAPL, 0.6, FRACTIONAL_STOCKS) == 0.6


def test_block_explains_minimum() -> None:
    """El caso que preguntó Sebas: 10 000 al 55 % → riesgo 20 $; stop a 30 $ por acción → 0,67 acciones → BLOCK."""
    gate = RiskEngine(limits(), ZeroCosts(), quantity_rules=QuantityRules.from_config())
    verdict = gate.evaluate(proposal(AAPL, fraction=0.002, stop=0.1), state(), 300.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    reason = verdict.reasons[0]
    assert "mínimo operable de AAPL (1" in reason
    assert "arriesgarían 30.00" in reason and "permitido es 20.00" in reason


def test_block_after_caps_also_explains_minimum() -> None:
    """Pide 2 acciones, el tope de riesgo por operación las deja en 0,2: el motivo también explica el mínimo."""
    gate = RiskEngine(limits(allocated_capital=1_000), ZeroCosts(), quantity_rules=QuantityRules.from_config())
    verdict = gate.evaluate(proposal(AAPL, fraction=0.05, stop=0.05), state(capital=1_000), 500.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    assert "riesgo por operación recortado" in verdict.reasons[0]
    assert (
        "cantidad aprobada redondeada es 0" in verdict.reasons[-1] and "mínimo operable de AAPL" in verdict.reasons[-1]
    )


def test_block_without_exposure_room_says_so() -> None:
    gate = RiskEngine(limits(), ZeroCosts(), quantity_rules=QuantityRules.from_config())
    held = Position(AAPL, 20, 100.0, 100.0)  # 2000 $ = 20 %: ya en el tope por activo
    verdict = gate.evaluate(proposal(AAPL), state(held), 100.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    assert verdict.reasons[-1] == "sin margen de exposición en AAPL: la cantidad aprobada es 0"


def test_block_with_small_exposure_room_reports_it() -> None:
    gate = RiskEngine(limits(), ZeroCosts(), quantity_rules=QuantityRules.from_config())
    held = Position(AAPL, 19, 100.0, 100.0)  # quedan 50 $ de margen a 150 $/acción
    verdict = gate.evaluate(proposal(AAPL), state(held), 150.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    # el activo propio se valora a 150: 19 × 150 = 2850 > 2000, así que ya no hay margen
    assert verdict.reasons[-1] == "sin margen de exposición en AAPL: la cantidad aprobada es 0"
    gate2 = RiskEngine(limits(max_exposure_per_asset=0.3), ZeroCosts(), quantity_rules=QuantityRules.from_config())
    # margen = 3000 − 2850 = 150 $, pero 1 acción vale 150 $ → cabe; con 151 $ no
    verdict2 = gate2.evaluate(proposal(AAPL), state(Position(AAPL, 19, 100.0, 100.0)), 157.0, NOW)
    assert verdict2.decision is RiskDecision.BLOCK
    assert "posición mínima valdría 157.00 y el margen de exposición es 17.00" in verdict2.reasons[-1]


def test_same_case_with_fractional_broker_approves_exact_risk() -> None:
    gate = RiskEngine(limits(), ZeroCosts(), quantity_rules=FRACTIONAL_STOCKS)
    verdict = gate.evaluate(proposal(AAPL, fraction=0.002, stop=0.1), state(), 300.0, NOW)
    assert verdict.decision is RiskDecision.APPROVE
    assert verdict.approved_quantity == 0.6666
    assert verdict.approved_quantity * 300.0 * 0.1 <= 20.0


def test_crypto_minimum_by_symbol_blocks() -> None:
    rules = QuantityRules.from_dict({"crypto": {"step": 1e-8, "symbols": {"BTC-USD": {"step": 1e-8, "min": 0.001}}}})
    gate = RiskEngine(limits(), ZeroCosts(), quantity_rules=rules)
    # 10 000 × 0,0001 / (100 000 × 0,05) = 0,0002 BTC < 0,001
    verdict = gate.evaluate(proposal(BTC, fraction=0.0001), state(), 100_000.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK and "mínimo operable de BTC-USD (0.001" in verdict.reasons[0]
    ok = gate.evaluate(proposal(BTC, fraction=0.005), state(), 100_000.0, NOW)
    assert ok.decision is RiskDecision.APPROVE and ok.approved_quantity == 0.01


def test_exposure_cap_rounds_down_to_step() -> None:
    rules = QuantityRules.from_dict({"stock": {"step": 0.0001}})
    gate = RiskEngine(limits(), ZeroCosts(), quantity_rules=rules)
    # stop 1 % → pediría 50 unidades de 100 $ = 5000 $; exposición 20 % → 2000 $ / 333,33 $ = 6,0000 acciones
    verdict = gate.evaluate(proposal(AAPL, stop=0.01), state(), 333.33, NOW)
    assert verdict.decision is RiskDecision.REDUCE
    assert verdict.approved_quantity * 333.33 <= 2000.0
    assert rules.accepts(AAPL, verdict.approved_quantity)


# ------------------------------------------------------------------ propiedades con 1k, 10k y 1M

CAPITALS = (1_000.0, 10_000.0, 1_000_000.0)
RULE_SETS = {
    "config (IBKR)": QuantityRules.from_config(),
    "acciones fraccionadas": FRACTIONAL_STOCKS,
    "lotes y mínimos": QuantityRules.from_dict(
        {"etf": {"step": 5}, "crypto": {"step": 1e-6, "min": 0.001}, "forex": {"step": 1000, "min": 1000}}
    ),
}
INSTRUMENTS = (AAPL, SPY, BTC, ETH, EUR, ES, SPX)


@pytest.mark.parametrize("capital", CAPITALS)
@pytest.mark.parametrize("rules_name", sorted(RULE_SETS))
def test_invariants_random_proposals(capital: float, rules_name: str) -> None:
    """Miles de propuestas al azar (semilla fija): nunca se arriesga ni se expone más de lo permitido, la
    cantidad siempre es operable, y lo que no llega al mínimo se bloquea explicando por qué."""
    rules = RULE_SETS[rules_name]
    lim = limits(allocated_capital=capital)
    gate = RiskEngine(lim, ZeroCosts(), quantity_rules=rules)
    rng = random.Random(f"{capital}-{rules_name}")
    decisions: dict[RiskDecision, int] = dict.fromkeys(RiskDecision, 0)
    for _ in range(3000):
        instrument = rng.choice(INSTRUMENTS)
        price = math.exp(rng.uniform(math.log(0.05), math.log(150_000)))
        stop = rng.uniform(0.005, 0.3)
        fraction = rng.choice([rng.uniform(0, 0.012), rng.uniform(0, 0.0005)])
        positions: list[Position] = []
        if rng.random() < 0.3:
            other = rng.choice([i for i in INSTRUMENTS if i != instrument])
            positions.append(Position(other, capital * rng.uniform(0, 0.9) / 100.0, 100.0, 100.0))
        if rng.random() < 0.2:
            positions.append(Position(instrument, capital * rng.uniform(0, 0.25) / price, price, price))
        st = state(*positions, capital=capital, equity=capital, peak=capital, day_start=capital)
        verdict = gate.evaluate(proposal(instrument, fraction=fraction, stop=stop), st, price, NOW)
        decisions[verdict.decision] += 1
        q = verdict.approved_quantity
        if verdict.decision is RiskDecision.BLOCK:
            assert q == 0
            continue
        rule = rules.rule_for(instrument)
        assert rules.accepts(instrument, q), (instrument, q, rule)
        allowed_risk = capital * min(fraction, lim.risk_per_trade)
        assert q * price * stop <= allowed_risk * (1 + 1e-9) + 1e-9
        own = sum(abs(p.quantity) for p in positions if p.instrument == instrument) * price
        others = sum(abs(p.quantity) * p.last_price for p in positions if p.instrument != instrument)
        assert own + q * price <= lim.max_exposure_per_asset * capital * (1 + 1e-9) + 1e-9
        assert others + own + q * price <= lim.max_gross_exposure * capital * (1 + 1e-9) + 1e-9
        # redondear hacia abajo: un paso más ya pasaría de algún límite o de lo pedido
        bigger = q + rule.step
        assert (
            bigger * price * stop > allowed_risk * (1 - 1e-9)
            or own + bigger * price > lim.max_exposure_per_asset * capital * (1 - 1e-9)
            or others + own + bigger * price > lim.max_gross_exposure * capital * (1 - 1e-9)
        )
    assert decisions[RiskDecision.APPROVE] > 0 and decisions[RiskDecision.BLOCK] > 0


@pytest.mark.parametrize("capital", CAPITALS)
def test_fraction_crypto_any_capital(capital: float) -> None:
    """Cripto con fracciones: con cualquier capital se aplica el riesgo exacto (salvo 8 decimales)."""
    gate = RiskEngine(limits(allocated_capital=capital), ZeroCosts(), quantity_rules=QuantityRules.from_config())
    verdict = gate.evaluate(proposal(BTC, fraction=0.00025, stop=0.04), state(capital=capital), 95_000.0, NOW)
    assert verdict.decision is RiskDecision.APPROVE
    risk = verdict.approved_quantity * 95_000.0 * 0.04
    assert capital * 0.00025 - 95_000.0 * 0.04 * 1e-8 <= risk <= capital * 0.00025


@pytest.mark.parametrize(
    ("capital", "expected"),
    [(1_000.0, RiskDecision.BLOCK), (10_000.0, RiskDecision.BLOCK), (1_000_000.0, RiskDecision.APPROVE)],
)
def test_whole_shares_at_low_probability_by_capital(capital: float, expected: RiskDecision) -> None:
    """Propuesta al 55-56 % (fracción 0,025 %) en una acción de 300 $ con stop del 10 % (30 $ por acción):
    con 1k y 10k no llega a 1 acción entera y se bloquea; con 1M son 8 acciones."""
    gate = RiskEngine(limits(allocated_capital=capital), ZeroCosts(), quantity_rules=QuantityRules.from_config())
    verdict = gate.evaluate(proposal(AAPL, fraction=0.00025, stop=0.1), state(capital=capital), 300.0, NOW)
    assert verdict.decision is expected
    if expected is RiskDecision.APPROVE:
        assert verdict.approved_quantity == 8  # 250 $ / 30 $ = 8,33 → 8


def test_flat_closes_whatever_fraction_is_held() -> None:
    """Cerrar siempre se permite, también una posición fraccionaria que no cumpla el paso (p. ej. adoptada)."""
    gate = RiskEngine(limits(), ZeroCosts(), quantity_rules=QuantityRules.from_config())
    verdict = gate.evaluate(proposal(AAPL, Direction.FLAT, 0.0, 0.0), state(Position(AAPL, 0.37, 100, 100)), 100, NOW)
    assert verdict.decision is RiskDecision.APPROVE and verdict.approved_quantity == 0.37
