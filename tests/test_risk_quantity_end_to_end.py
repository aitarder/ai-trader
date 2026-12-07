"""De punta a punta con 1 000, 10 000 y 1 000 000 de capital: director → riesgo → simulador.

Comprueba con datos sintéticos (semilla fija) que, con cualquier capital:
- nada arriesga más que ``min(proposed_fraction, risk_per_trade)`` del capital ni pasa los límites de exposición;
- toda cantidad aprobada y ejecutada es operable (acciones y ETF enteras, cripto con 8 decimales);
- lo que no llega a una unidad entera se bloquea con un motivo que dice cuánto se arriesgaría;
- las fracciones de cripto se aplican con el riesgo exacto.
"""

from __future__ import annotations

import random
from datetime import timedelta

import pytest

from backtest_and_sim.sim_broker import SimBroker
from core.contracts import AssetClass, Direction, Instrument, RiskDecision, Signal
from portfolio.director import VotingDirector
from risk.costs import CostModel
from risk.quantity import QuantityRules
from risk.risk_engine import RiskEngine
from tests.helpers_portfolio import NOW, params, sig, state
from tests.helpers_risk import limits
from tests.helpers_strategies import FakeReader, make_bars

CAPITALS = (1_000.0, 10_000.0, 1_000_000.0)
PRICEY = Instrument("PRICEY", AssetClass.STOCK, exchange="NASDAQ")  # ~600 $
CHEAP = Instrument("CHEAP", AssetClass.ETF, exchange="ARCA")  # ~40 $
BTC = Instrument("BTC/USD", AssetClass.CRYPTO)  # ~90 000 $
START_PRICES = {PRICEY: 600.0, CHEAP: 40.0, BTC: 90_000.0}


def noisy_uptrend(start: float, seed: str, n: int = 320) -> list[float]:
    rng = random.Random(seed)
    out = [start]
    for _ in range(n - 1):
        out.append(out[-1] * (1 + rng.gauss(0.0012, 0.012)))
    return out


def reader_with_next_bar(seed: str) -> FakeReader:
    """Velas hasta ``NOW`` y una más después (la de ejecución del simulador)."""
    bars = {}
    for instrument, price in START_PRICES.items():
        closes = noisy_uptrend(price, f"{seed}-{instrument.symbol}")
        start = NOW - timedelta(days=len(closes) - 2)
        bars[instrument] = make_bars(instrument, closes, start)
    return FakeReader(bars)


def signals(instrument: Instrument, strength: float) -> list[Signal]:
    return [
        sig("trend_v1", instrument, Direction.LONG, strength, 1.0),
        sig("momentum_v1", instrument, Direction.LONG, strength, 1.0),
        sig("mean_reversion_v1", instrument, Direction.FLAT, 0.0, 0.5),
    ]


@pytest.mark.parametrize("capital", CAPITALS)
def test_director_risk_sim_any_capital(capital: float) -> None:
    rules = QuantityRules.from_config()
    costs = CostModel.from_config()
    lim = limits(allocated_capital=capital)
    outcomes: dict[tuple[str, RiskDecision], int] = {}
    for seed in range(12):
        reader = reader_with_next_bar(f"s{seed}")
        director = VotingDirector(reader, costs, params(max_exposure=lim.max_exposure_per_asset), rules)
        gate = RiskEngine(lim, costs, quantity_rules=rules)
        broker = SimBroker(reader, costs, initial_cash=capital, quantity_rules=rules)
        st = state(capital=capital)
        for strength in (0.25, 0.5, 0.8, 1.0):
            for instrument in START_PRICES:
                proposal = director.propose(instrument, signals(instrument, strength), [], st, NOW)
                if proposal is None:
                    continue
                price = reader.latest(instrument, as_of=NOW, count=1)[-1].close
                verdict = gate.evaluate(proposal, st, price, NOW)
                key = (instrument.symbol, verdict.decision)
                outcomes[key] = outcomes.get(key, 0) + 1
                q = verdict.approved_quantity
                allowed = capital * min(proposal.proposed_fraction, lim.risk_per_trade)
                if verdict.decision is RiskDecision.BLOCK:
                    assert q == 0
                    assert any("mínimo operable" in r for r in verdict.reasons)
                    # bloquear solo si de verdad 1 paso arriesga de más o pasa de la exposición
                    step = rules.rule_for(instrument).min_quantity
                    min_total = step * price * proposal.stop_distance + costs.estimate(instrument, step, price)
                    assert min_total > allowed or step * price > lim.max_exposure_per_asset * capital
                    continue
                assert rules.accepts(instrument, q)
                assert q * price * proposal.stop_distance <= allowed * (1 + 1e-9)
                assert q * price <= lim.max_exposure_per_asset * capital * (1 + 1e-9)
                broker.submit(verdict, NOW)
        fills = broker.fills(NOW + timedelta(days=1))
        for fill in fills:
            assert rules.accepts(fill.instrument, fill.quantity)
            assert fill.costs > 0
        after = broker.state(NOW + timedelta(days=1))
        assert after.cash > -0.05 * capital  # sin apalancamiento (solo el gap de la apertura)

    # Cripto con fracciones se aprueba con cualquier capital.
    assert outcomes.get(("BTC/USD", RiskDecision.APPROVE), 0) + outcomes.get(("BTC/USD", RiskDecision.REDUCE), 0) > 0
    assert outcomes.get(("BTC/USD", RiskDecision.BLOCK), 0) == 0
    if capital >= 1_000_000:
        # con 1M ninguna acción entera queda por debajo del mínimo
        assert not any(decision is RiskDecision.BLOCK for (_, decision) in outcomes)
    if capital <= 1_000:
        # con 1k la acción de 600 $ no cabe ni entera (exposición 20 % = 200 $): se bloquea siempre
        assert outcomes.get(("PRICEY", RiskDecision.APPROVE), 0) == 0


def test_fractional_stock_order_is_not_executed_by_sim() -> None:
    """Si llega una cantidad fraccionaria de acción (config mal copiada), el simulador no la ejecuta."""
    from tests.helpers_backtest_and_sim import AAPL, T0, FakeCosts, SpyReader, at, series, verdict

    reader = SpyReader({AAPL: series(AAPL, [(100.0, 100.0), (101.0, 102.0)])})
    broker = SimBroker(reader, FakeCosts(), initial_cash=10_000.0, quantity_rules=QuantityRules.from_config())
    with pytest.raises(ValueError, match="no cumple paso 1"):
        broker.submit(verdict(AAPL, Direction.LONG, 0.6, now=T0), T0)
    assert broker.pending_orders == ()
    assert broker.fills(at(1)) == []
    fractional = SimBroker(
        reader, FakeCosts(), initial_cash=10_000.0, quantity_rules=QuantityRules.from_dict({"stock": {"step": 0.1}})
    )
    fractional.submit(verdict(AAPL, Direction.LONG, 0.6, now=T0), T0)
    [fill] = fractional.fills(at(1))
    assert fill.quantity == 0.6 and fill.price == 101.0


def test_sim_executes_crypto_fractions_and_closes_any_fraction() -> None:
    from tests.helpers_backtest_and_sim import BTC as SIM_BTC
    from tests.helpers_backtest_and_sim import T0, FakeCosts, SpyReader, at, series, verdict

    reader = SpyReader({SIM_BTC: series(SIM_BTC, [(90_000.0, 90_000.0), (91_000.0, 92_000.0), (93_000.0, 93_000.0)])})
    broker = SimBroker(reader, FakeCosts(), initial_cash=1_000.0, quantity_rules=QuantityRules.from_config())
    broker.submit(verdict(SIM_BTC, Direction.LONG, 0.00012345, now=T0), T0)
    [fill] = broker.fills(at(1))
    assert fill.quantity == 0.00012345
    broker.submit(verdict(SIM_BTC, Direction.FLAT, 0.00012345, now=at(1)), at(1))
    [close] = broker.fills(at(2))
    assert close.quantity == -0.00012345
    assert broker.state(at(2)).positions == ()


def test_sim_ignores_duplicate_before_checking_quantity() -> None:
    """Con una orden ya pendiente en el activo, la segunda se ignora (aviso) aunque su cantidad no valga."""
    from tests.helpers_backtest_and_sim import AAPL, T0, FakeCosts, SpyReader, series, verdict

    reader = SpyReader({AAPL: series(AAPL, [(100.0, 100.0), (101.0, 102.0)])})
    broker = SimBroker(reader, FakeCosts(), initial_cash=10_000.0, quantity_rules=QuantityRules.from_config())
    broker.submit(verdict(AAPL, Direction.LONG, 2, now=T0), T0)
    broker.submit(verdict(AAPL, Direction.LONG, 0.6, now=T0), T0)
    assert [v.approved_quantity for v in broker.pending_orders] == [2]
