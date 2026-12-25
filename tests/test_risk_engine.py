"""Tests de ``risk/risk_engine.py``: una prueba por cada regla del docstring de ``RiskVerdict``."""

from __future__ import annotations

import pytest

from core.contracts import AssetClass, Direction, Instrument, PortfolioState, Position, RiskDecision
from core.interfaces import RiskGate
from risk.costs import CostModel
from risk.kill_switch import KillSwitch
from risk.risk_engine import CHECK_KEYS, RiskEngine
from tests.helpers_risk import AAPL, BTC, NOW, SPY, ZeroCosts, limits, proposal, state


def engine(**overrides: object) -> RiskEngine:
    return RiskEngine(limits(**overrides), ZeroCosts())


def test_engine_satisfies_risk_gate() -> None:
    gate: RiskGate = engine()
    assert gate.evaluate(proposal(), state(), 100.0, NOW).decision is RiskDecision.APPROVE


# ------------------------------------------------------------------ tamaño


def test_size_formula_approve() -> None:
    # 10 000 × 0,005 / (100 × 0,05) = 10 unidades (1000 $, 10 % < 20 %)
    verdict = engine().evaluate(proposal(), state(), 100.0, NOW)
    assert verdict.decision is RiskDecision.APPROVE
    assert verdict.approved_quantity == 10
    assert set(verdict.checks) == set(CHECK_KEYS)
    assert not any(verdict.checks.values())


def test_size_uses_allocated_capital_not_cash() -> None:
    verdict = engine().evaluate(proposal(), state(capital=20_000), 100.0, NOW)
    assert verdict.approved_quantity == 20


def test_risk_per_trade_caps_fraction_as_reduce() -> None:
    verdict = engine().evaluate(proposal(fraction=0.01), state(), 100.0, NOW)
    assert verdict.decision is RiskDecision.REDUCE
    assert verdict.approved_quantity == 10


def test_exposure_per_asset_reduces() -> None:
    # stop 1 % → 50 unidades = 5000 $ > 20 % de 10 000 → 20 unidades
    verdict = engine().evaluate(proposal(stop=0.01), state(), 100.0, NOW)
    assert verdict.decision is RiskDecision.REDUCE
    assert verdict.approved_quantity == 20
    assert verdict.checks["exposure_per_asset"]


def test_exposure_counts_existing_position_at_current_price() -> None:
    held = Position(SPY, 15, 90.0, 90.0)  # se valora a price=100, no a last_price
    verdict = engine().evaluate(proposal(), state(held), 100.0, NOW)
    assert verdict.decision is RiskDecision.REDUCE
    assert verdict.approved_quantity == 5


def test_gross_exposure_uses_last_price_of_other_positions() -> None:
    other = Position(AAPL, 95, 50.0, 100.0)  # 9500 $ a last_price
    verdict = engine().evaluate(proposal(), state(other), 100.0, NOW)
    assert verdict.decision is RiskDecision.REDUCE
    assert verdict.approved_quantity == 5
    assert verdict.checks["gross_exposure"]


def test_exposure_full_blocks() -> None:
    held = Position(SPY, 20, 100.0, 100.0)
    verdict = engine().evaluate(proposal(), state(held), 100.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    assert verdict.approved_quantity == 0
    assert verdict.checks["exposure_per_asset"]


# ------------------------------------------------------------------ valor mínimo de una entrada


@pytest.mark.parametrize(("capital", "shares"), [(10_000.0, 10), (9_000.0, 9)])
def test_min_trade_lets_big_enough_entries_pass(capital: float, shares: int) -> None:
    # 1.000 $ justos pasan; con 9.000 $ de capital el mínimo baja a 900 $
    verdict = engine(min_trade_value=1000).evaluate(proposal(), state(capital=capital), 100.0, NOW)
    assert verdict.decision is RiskDecision.APPROVE
    assert verdict.approved_quantity == shares


def test_min_trade_skips_small_entries_and_says_why() -> None:
    small = proposal(fraction=0.004)  # 800 $
    assert engine().evaluate(small, state(), 100.0, NOW).approved_quantity == 8  # apagado de fábrica
    verdict = engine(min_trade_value=1000).evaluate(small, state(), 100.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    assert "demasiado pequeña: 800.00" in verdict.reasons[-1] and "1,000.00" in verdict.reasons[-1]


def test_min_trade_fits_a_small_account() -> None:
    # 200 € (230 $): el mínimo es 23 $, no 1.000 $; una entrada de 40 $ pasa
    risk = engine(min_trade_value=1000, risk_per_trade=0.02)
    verdict = risk.evaluate(proposal(fraction=0.02), state(capital=230), 20.0, NOW)
    assert verdict.approved_quantity == 2


def test_min_trade_never_blocks_a_close() -> None:
    held = Position(SPY, 1, 100.0, 100.0)
    verdict = engine(min_trade_value=1000).evaluate(proposal(direction=Direction.FLAT), state(held), 100.0, NOW)
    assert verdict.decision is RiskDecision.APPROVE and verdict.approved_quantity == 1


@pytest.mark.parametrize(
    "bad", [{"min_trade_value": -1}, {"min_trade_value": True}, {"min_trade_capital_fraction": 1.5}]
)
def test_min_trade_rejects_bad_values(bad: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="min_trade"):
        limits(**bad)


# ------------------------------------------------------------------ redondeo


def test_rounding_alone_is_not_reduce() -> None:
    # 50 / (300 × 0,05) = 3,33 → 3
    verdict = engine().evaluate(proposal(), state(), 300.0, NOW)
    assert verdict.decision is RiskDecision.APPROVE
    assert verdict.approved_quantity == 3


def test_crypto_allows_fractions() -> None:
    verdict = engine().evaluate(proposal(BTC), state(), 50_000.0, NOW)
    assert verdict.decision is RiskDecision.APPROVE
    assert verdict.approved_quantity == pytest.approx(0.02)


def test_rounded_to_zero_blocks() -> None:
    verdict = engine().evaluate(proposal(), state(), 2_000.0, NOW)  # 0,5 acciones → 0
    assert verdict.decision is RiskDecision.BLOCK
    assert verdict.approved_quantity == 0


# ------------------------------------------------------------------ FLAT


def test_flat_closes_whole_position_even_with_kill_switch() -> None:
    switch = KillSwitch()
    switch.activate("manual", NOW)
    gate = RiskEngine(limits(), ZeroCosts(), switch)
    held = Position(SPY, -7, 100.0, 100.0)
    verdict = gate.evaluate(proposal(direction=Direction.FLAT), state(held, kill=True), 100.0, NOW)
    assert verdict.decision is RiskDecision.APPROVE
    assert verdict.approved_quantity == 7
    assert verdict.checks["kill_switch"]  # solo informa


def test_flat_with_limits_hit_still_approves() -> None:
    held = Position(SPY, 5, 100.0, 100.0)
    st = state(held, equity=9_700, peak=10_000, day_start=10_000)
    verdict = engine().evaluate(proposal(direction=Direction.FLAT), st, 100.0, NOW)
    assert verdict.decision is RiskDecision.APPROVE
    assert verdict.checks["daily_loss"]


def test_flat_without_position_blocks() -> None:
    verdict = engine().evaluate(proposal(direction=Direction.FLAT), state(), 100.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    assert verdict.checks["nothing_to_close"]
    assert "nada que cerrar" in verdict.reasons[0]


# ------------------------------------------------------------------ SHORT y posición contraria


def test_short_blocked_when_not_allowed() -> None:
    verdict = engine().evaluate(proposal(direction=Direction.SHORT), state(), 100.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    assert verdict.checks["short_not_allowed"]


def test_short_allowed_when_enabled() -> None:
    verdict = engine(allow_short=True).evaluate(proposal(direction=Direction.SHORT), state(), 100.0, NOW)
    assert verdict.decision is RiskDecision.APPROVE
    assert verdict.approved_quantity == 10


@pytest.mark.parametrize(("held_qty", "direction"), [(5.0, Direction.SHORT), (-5.0, Direction.LONG)])
def test_opposite_position_blocks(held_qty: float, direction: Direction) -> None:
    held = Position(SPY, held_qty, 100.0, 100.0)
    verdict = engine(allow_short=True).evaluate(proposal(direction=direction), state(held), 100.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    assert verdict.checks["opposite_position"]


# ------------------------------------------------------------------ kill-switch, pérdida diaria y drawdown


def test_kill_switch_object_blocks_entries() -> None:
    switch = KillSwitch()
    switch.activate("manual", NOW)
    verdict = RiskEngine(limits(), ZeroCosts(), switch).evaluate(proposal(), state(), 100.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    assert verdict.checks["kill_switch"]


def test_kill_switch_copy_in_state_blocks_entries() -> None:
    verdict = engine().evaluate(proposal(), state(kill=True), 100.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    assert verdict.checks["kill_switch"]


def test_daily_loss_at_limit_blocks() -> None:
    # pérdida exacta del 2 % (en el límite, con tolerancia)
    verdict = engine().evaluate(proposal(), state(equity=9_800, day_start=10_000), 100.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    assert verdict.checks["daily_loss"]
    assert not verdict.checks["kill_switch"]


def test_daily_loss_below_limit_allows() -> None:
    verdict = engine().evaluate(proposal(), state(equity=9_850, day_start=10_000), 100.0, NOW)
    assert verdict.decision is RiskDecision.APPROVE


def test_drawdown_activates_kill_switch_until_a_person_resets_it() -> None:
    gate = engine()
    hit = state(equity=9_000, peak=10_000, day_start=9_000)  # drawdown 10 %
    verdict = gate.evaluate(proposal(), hit, 100.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    assert verdict.checks["drawdown"] and verdict.checks["kill_switch"]
    assert gate.kill_switch.active
    # La cuenta se recupera, pero el kill-switch sigue activo hasta que una persona lo quite.
    assert gate.evaluate(proposal(), state(), 100.0, NOW).decision is RiskDecision.BLOCK
    gate.kill_switch.deactivate()
    assert gate.evaluate(proposal(), state(), 100.0, NOW).decision is RiskDecision.APPROVE


def test_check_state_activates_kill_switch_without_a_proposal() -> None:
    gate = engine()
    gate.check_state(state(equity=9_500, peak=10_000, day_start=9_500), NOW)  # 5 %: nada
    assert not gate.kill_switch.active
    gate.check_state(state(equity=9_000, peak=10_000, day_start=9_000), NOW)  # 10 %: en el límite
    assert gate.kill_switch.active and "drawdown" in gate.kill_switch.reason
    with pytest.raises(ValueError):
        gate.check_state(state(), NOW.replace(tzinfo=None))


# ------------------------------------------------------------------ costes y determinismo


def test_estimated_costs_come_from_cost_model() -> None:
    model = CostModel.from_config()
    gate = RiskEngine(limits(), model)
    verdict = gate.evaluate(proposal(), state(), 100.0, NOW)
    assert verdict.estimated_costs == pytest.approx(model.estimate(SPY, verdict.approved_quantity, 100.0))
    blocked = gate.evaluate(proposal(direction=Direction.SHORT), state(), 100.0, NOW)
    assert blocked.estimated_costs == 0


def test_deterministic() -> None:
    gate = engine()
    p, st = proposal(stop=0.01), state(Position(AAPL, 10, 100.0, 100.0))
    assert gate.evaluate(p, st, 100.0, NOW) == gate.evaluate(p, st, 100.0, NOW)


def test_invalid_price_raises() -> None:
    with pytest.raises(ValueError):
        engine().evaluate(proposal(), state(), 0.0, NOW)


# ------------------------------------------------------------------ sin apalancamiento (cash)


def _with_cash(cash: float, *positions: Position, equity: float = 9_100) -> PortfolioState:
    return PortfolioState(NOW, 10_000, cash, equity, 10_000, equity, tuple(positions))


def test_tras_perdidas_no_se_compra_a_credito() -> None:
    # Equity 9 100 < capital 10 000: los topes sobre el capital dejarían 5 × 2 000 = 10 000 en posiciones.
    held = tuple(Position(Instrument(f"S{k}", AssetClass.STOCK), 20, 100.0, 100.0) for k in range(4))
    st = _with_cash(1_100, *held)
    verdict = engine(risk_per_trade=0.05).evaluate(proposal(AAPL, fraction=0.05, stop=0.01), st, 100.0, NOW)
    assert verdict.decision is RiskDecision.REDUCE
    assert verdict.approved_quantity == 11  # solo lo que paga el cash (antes: 20, cash final −900)
    assert verdict.checks["gross_exposure"]
    assert any("efectivo" in r for r in verdict.reasons)


def test_la_compra_y_sus_costes_caben_en_el_cash() -> None:
    risk = RiskEngine(limits(risk_per_trade=0.05), CostModel.from_dict({"stock": {"commission_min": 5.0}}))
    verdict = risk.evaluate(proposal(AAPL, fraction=0.05, stop=0.01), _with_cash(1_000), 100.0, NOW)
    assert verdict.approved_quantity == 9  # 10 × 100 + 5 de comisión no cabe en 1 000
    assert verdict.approved_quantity * 100 + verdict.estimated_costs <= 1_000


def test_sin_cash_se_bloquea_la_compra() -> None:
    verdict = engine().evaluate(proposal(AAPL), _with_cash(-50), 100.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK
    assert verdict.checks["gross_exposure"]


def test_los_cierres_no_dependen_del_cash() -> None:
    held = Position(AAPL, 10, 100.0, 100.0)
    close = engine().evaluate(proposal(AAPL, Direction.FLAT), _with_cash(-500, held), 100.0, NOW)
    assert close.decision is RiskDecision.APPROVE


def test_el_cobro_de_un_corto_no_es_cash_libre() -> None:
    # Corto de 50 X vendido a 100 (cobró 5 000) que ya vale 150: cash 15 000, equity 7 500.
    short_x = Position(Instrument("X", AssetClass.STOCK), -50, 100.0, 150.0)
    st = PortfolioState(NOW, 10_000, 15_000, 7_500, 7_500, 7_500, (short_x,))
    risk = engine(allow_short=True, risk_per_trade=0.05)
    long_y = risk.evaluate(proposal(AAPL, fraction=0.05, stop=0.01), st, 100.0, NOW)
    assert long_y.approved_quantity == 0  # gross 7 500 = equity: sin margen sin apalancarse
    assert long_y.decision is RiskDecision.BLOCK
    more_short = risk.evaluate(proposal(SPY, Direction.SHORT, fraction=0.05, stop=0.01), st, 100.0, NOW)
    assert more_short.decision is RiskDecision.BLOCK


def test_un_corto_no_apalanca_la_cuenta() -> None:
    risk = engine(allow_short=True, risk_per_trade=0.05)
    st = PortfolioState(NOW, 10_000, 1_000, 1_000, 1_000, 1_000)
    verdict = risk.evaluate(proposal(AAPL, Direction.SHORT, fraction=0.05, stop=0.01), st, 100.0, NOW)
    assert verdict.approved_quantity == 10  # 1 000 de corto con 1 000 de equity: gross = equity


# ------------------------------------------------------------------ revisión de la auditoría


@pytest.mark.parametrize("field", ["cash", "equity", "peak_equity", "day_start_equity"])
def test_non_finite_state_blocks_entries_but_not_closes(field: str) -> None:
    """Con equity NaN, ``max(0.0, nan)`` daba drawdown y pérdida diaria 0 y el tope de efectivo no recortaba nada."""
    gate = engine()
    values = {"cash": 10_000.0, "equity": 10_000.0, "peak_equity": 10_000.0, "day_start_equity": 10_000.0}
    values[field] = float("nan")
    held = Position(SPY, 5, 100.0, 100.0)
    st = PortfolioState(
        NOW,
        10_000,
        values["cash"],
        values["equity"],
        values["peak_equity"],
        values["day_start_equity"],
        (held,),
    )
    entry = gate.evaluate(proposal(AAPL), st, 100.0, NOW)
    assert entry.decision is RiskDecision.BLOCK and "no válido" in entry.reasons[0] and field in entry.reasons[0]
    close = gate.evaluate(proposal(SPY, Direction.FLAT), st, 100.0, NOW)
    assert close.decision is RiskDecision.APPROVE and close.approved_quantity == 5


def test_non_finite_position_price_blocks_entries() -> None:
    st = state(Position(SPY, 5, 100.0, float("inf")))
    verdict = engine().evaluate(proposal(AAPL), st, 100.0, NOW)
    assert verdict.decision is RiskDecision.BLOCK and "posición SPY" in verdict.reasons[0]


@pytest.mark.parametrize("capital", [float("nan"), float("inf")])
def test_portfolio_state_rejects_non_finite_allocated_capital(capital: float) -> None:
    """``nan <= 0`` es falso: el capital NaN pasaba la validación de ``PortfolioState``."""
    with pytest.raises(ValueError):
        PortfolioState(NOW, capital, 10_000, 10_000, 10_000, 10_000)
