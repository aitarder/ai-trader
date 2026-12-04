"""``IbkrBroker`` con las reglas de cantidad de ``risk.quantity`` (paso y mínimo por activo)."""

from __future__ import annotations

import pytest

from core.contracts import AssetClass, Direction
from execution.ibkr_broker import IbkrBroker
from execution.ibkr_client import ContractSpec, SecType
from risk.quantity import QuantityRule, QuantityRules
from tests.helpers_execution import AAPL, BTC, T0, FakeCosts, FakeIbkrClient, make_broker, make_settings, verdict

BTC_C = ContractSpec(SecType.CRYPTO, "BTC", "USD", "PAXOS")


@pytest.mark.parametrize(
    "section",
    [
        {"stock": {"step": 0.0001}},
        {"etf": {"step": 0.5}},
        {"stock": {"step": 1, "symbols": {"AAPL": {"step": 0.01}}}},
        {"future": {"step": 0.1}},
        {"stock": {"step": 1.0e-8}},
        {"etf": {"step": 1.0e-6}},
    ],
)
def test_refuses_to_start_with_fractional_stocks(section: dict[str, object]) -> None:
    """IBKR no acepta fracciones de acción por API (error 10243): una config así no debe ni arrancar."""
    with pytest.raises(ValueError, match="10243"):
        IbkrBroker(FakeIbkrClient(), FakeCosts(), make_settings(), quantity_rules=QuantityRules.from_dict(section))


def test_rules_without_stock_entry_use_defaults() -> None:
    rules = QuantityRules(by_class={AssetClass.CRYPTO: QuantityRule(1e-8, 1e-8)})
    IbkrBroker(FakeIbkrClient(), FakeCosts(), make_settings(), quantity_rules=rules)


def test_default_rules_come_from_config() -> None:
    broker, _ = make_broker()
    assert broker._quantity_rules == QuantityRules.from_config()


def test_whole_stock_and_crypto_fractions_are_sent() -> None:
    client = FakeIbkrClient(prices={BTC_C.key: 50_000.0}, ticks={BTC_C.key: 0.25})
    broker, _ = make_broker(client)
    broker.submit(verdict(AAPL, Direction.LONG, 3), T0)
    broker.submit(verdict(BTC, Direction.LONG, 0.00012345), T0)
    assert [o.quantity for o in client.placed] == [3, 0.00012345]


def test_crypto_below_symbol_minimum_is_not_sent() -> None:
    rules = QuantityRules.from_dict({"crypto": {"step": 1e-8, "symbols": {"BTC/USD": {"step": 1e-8, "min": 0.001}}}})
    client = FakeIbkrClient(prices={BTC_C.key: 50_000.0}, ticks={BTC_C.key: 0.25})
    broker, _ = make_broker(client, quantity_rules=rules)
    with pytest.raises(ValueError, match="mínimo 0.001"):
        broker.submit(verdict(BTC, Direction.LONG, 0.0005), T0)
    with pytest.raises(ValueError, match="paso"):
        broker.submit(verdict(BTC, Direction.LONG, 0.001234567), T0)
    assert client.placed == []
