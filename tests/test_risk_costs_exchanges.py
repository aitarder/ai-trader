"""Tests de S8 en ``risk/costs.py``: sobrescritura por bolsa, mínimo europeo, tope del 1 % e impuesto de compra."""

from __future__ import annotations

from typing import Any

import pytest

from core.contracts import AssetClass, Direction, Instrument, Position
from risk.costs import CostModel
from risk.risk_engine import RiskEngine
from tests.helpers_risk import NOW, limits, proposal, state

US = {
    "commission_per_unit": 0.005,
    "commission_min": 1.0,
    "commission_max_rate": 0.01,
    "half_spread": 0.0,
    "slippage": 0.0,
}
EUROPE = {"commission_rate": 0.0005, "commission_min": 3.0}
COSTS: dict[str, Any] = {
    "stock": {**US, "half_spread": 0.0006, "slippage": 0.001},
    "etf": US,
    "index": US,
    "crypto": {"commission_rate": 0.0018, "commission_min": 1.75, "commission_max_rate": 0.01},
    "exchanges": {
        "BME": {**EUROPE, "buy_tax_rate": 0.002},
        "SBF": {**EUROPE, "buy_tax_rate": 0.004},
        "LSE": {**EUROPE, "buy_tax_rate": 0.005},
        "xetra": EUROPE,  # sin distinguir mayúsculas
    },
}
SAN = Instrument("SAN", AssetClass.STOCK, "EUR", "BME")
SAP = Instrument("SAP", AssetClass.STOCK, "EUR", "XETRA")
VOD = Instrument("VOD", AssetClass.STOCK, "GBP", "LSE")
AAPL = Instrument("AAPL", AssetClass.STOCK, exchange="NASDAQ")
AAPL_NO_EXCHANGE = Instrument("AAPL", AssetClass.STOCK)
SPREAD = 0.0016  # half_spread + slippage de la clase stock (la bolsa no los cambia)


def model() -> CostModel:
    return CostModel.from_dict(COSTS)


def test_exchange_override_replaces_commission_and_keeps_spread() -> None:
    params = model().params_for(SAN)
    # La comisión entera sale de la bolsa: ni 0,005 por acción ni el tope del 1 % de EE. UU.
    assert params.commission_per_unit == 0 and params.commission_max_rate == 0
    assert params.commission_rate == 0.0005 and params.commission_min == 3.0
    assert params.half_spread == 0.0006 and params.slippage == 0.001
    # Compra de 10.000 €: comisión 5 € (> mínimo) + impuesto 20 € + spread y slippage 16 €
    assert model().estimate(SAN, 1000, 10.0) == pytest.approx(5.0 + 20.0 + 16.0)


def test_european_minimum_of_3() -> None:
    # 1.000 € en XETRA: 0,05 % = 0,50 € → mínimo 3 €; sin impuesto de compra en Alemania
    assert model().estimate(SAP, 10, 100.0) == pytest.approx(3.0 + 1000 * SPREAD)
    # El mínimo no se recorta con el tope del 1 % de EE. UU. aunque la orden sea diminuta
    assert model().estimate(SAP, 1, 10.0) == pytest.approx(3.0 + 10 * SPREAD)


def test_commission_capped_at_max_rate() -> None:
    m = model()
    # 1 acción de 50 USD: mínimo 1 USD, pero el tope es el 1 % del valor = 0,50 USD
    assert m.estimate(AAPL, 1, 50.0) == pytest.approx(0.5 + 50 * SPREAD)
    # Orden normal: el tope (10 USD) no actúa y queda el mínimo de 1 USD
    assert m.estimate(AAPL, 10, 100.0) == pytest.approx(1.0 + 1000 * SPREAD)
    # Cripto: 0,18 % nunca llega al 1 %; con 50 USD el mínimo de 1,75 se recorta a 0,50
    btc = Instrument("BTC-USD", AssetClass.CRYPTO)
    assert m.estimate(btc, 0.001, 50_000.0) == pytest.approx(0.5)


def test_buy_tax_only_on_buys() -> None:
    m = model()
    buy = m.estimate(VOD, 1000, 2.0)
    sell = m.estimate(VOD, -1000, 2.0)
    # 2.000 £: comisión 3 £ (mínimo), stamp duty 0,5 % = 10 £ solo al comprar
    assert sell == pytest.approx(3.0 + 2000 * SPREAD)
    assert buy == pytest.approx(sell + 10.0)
    assert m.estimate(SAN, -1000, 10.0) == pytest.approx(5.0 + 16.0)  # venta en España sin ITF
    assert m.estimate(Instrument("TTE", AssetClass.STOCK, "EUR", "SBF"), 100, 10.0) == pytest.approx(
        3.0 + 4.0 + 1000 * SPREAD
    )


def test_without_exchange_or_unknown_exchange_works_as_before() -> None:
    m = model()
    expected = 1.0 + 1000 * SPREAD
    assert m.estimate(AAPL_NO_EXCHANGE, 10, 100.0) == pytest.approx(expected)
    assert m.estimate(AAPL, 10, 100.0) == pytest.approx(expected)
    assert m.estimate(AAPL, -10, 100.0) == pytest.approx(expected)  # sin impuesto, compra = venta
    assert m.params_for(AAPL_NO_EXCHANGE) == m.params_for(AAPL)


def test_override_needs_base_asset_class() -> None:
    with pytest.raises(KeyError):
        model().estimate(Instrument("X", AssetClass.FUTURE, "EUR", "BME"), 1, 100.0)


def test_example_config_has_european_exchanges() -> None:
    m = CostModel.from_config()
    for exchange, tax in {"BME": 0.002, "SBF": 0.004, "BVME": 0.001, "LSE": 0.005, "XETRA": 0.0}.items():
        params = m.params_for(Instrument("X", AssetClass.STOCK, "EUR", exchange))
        assert params.commission_rate == 0.0005 and params.commission_min == 3.0
        assert params.commission_per_unit == 0 and params.buy_tax_rate == tax
    us = m.params_for(Instrument("X", AssetClass.STOCK, exchange="NYSE"))
    assert us.commission_max_rate == 0.01 and us.buy_tax_rate == 0


@pytest.mark.parametrize(
    ("costs", "match"),
    [
        ({"stock": {"buy_tax_rate": -0.01}}, "buy_tax_rate"),
        ({"stock": {"commission_max_rate": -0.01}}, "commission_max_rate"),
        ({"stock": {"commission_max_rate": "1%"}}, "commission_max_rate"),
        ({"exchanges": {"BME": {"buy_tax_rate": -0.002}}}, "exchanges.BME.buy_tax_rate"),
        ({"exchanges": {"BME": {"stamp_duty": 0.005}}}, "desconocidas"),
        ({"exchanges": {"BME": {"commission_rate": 0.0005, "commission_per_unit": 0.01}}}, "nunca las dos"),
        ({"exchanges": {"BME": 0.002}}, "diccionario"),
        ({"exchanges": ["BME"]}, "diccionario"),
        ({"exchanges": {"": {"buy_tax_rate": 0.002}}}, "nombre de bolsa"),
        ({"exchanges": {"BME": {}, "bme": {}}}, "repetida"),
    ],
)
def test_invalid_config_raises(costs: dict[str, Any], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        CostModel.from_dict(costs)


# ------------------------------------------------------------------ signo en el motor de riesgo


def test_risk_engine_passes_sign_to_costs() -> None:
    m = model()
    gate = RiskEngine(limits(allow_short=True), m)
    buy = gate.evaluate(proposal(instrument=SAN), state(), 10.0, NOW)
    assert buy.estimated_costs == pytest.approx(m.estimate(SAN, buy.approved_quantity, 10.0))
    # Cerrar un largo es una venta: sin impuesto de compra
    held = Position(SAN, 100, 10.0, 10.0)
    close = gate.evaluate(proposal(instrument=SAN, direction=Direction.FLAT), state(held), 10.0, NOW)
    assert close.estimated_costs == pytest.approx(m.estimate(SAN, -100, 10.0))
    assert close.estimated_costs < m.estimate(SAN, 100, 10.0)
    # Abrir un corto es una venta; cerrarlo, una compra (paga el impuesto)
    short = gate.evaluate(proposal(instrument=SAN, direction=Direction.SHORT), state(), 10.0, NOW)
    assert short.estimated_costs == pytest.approx(m.estimate(SAN, -short.approved_quantity, 10.0))
    held_short = Position(SAN, -100, 10.0, 10.0)
    cover = gate.evaluate(proposal(instrument=SAN, direction=Direction.FLAT), state(held_short), 10.0, NOW)
    assert cover.estimated_costs == pytest.approx(m.estimate(SAN, 100, 10.0))


# ------------------------------------------------------------------ moneda no USD sin entrada de su bolsa


@pytest.mark.parametrize("exchange", [None, "IBIS_DESCONOCIDA", "EBS"])
@pytest.mark.parametrize("asset_class", [AssetClass.STOCK, AssetClass.ETF, AssetClass.INDEX])
def test_non_usd_without_exchange_entry_raises(asset_class: AssetClass, exchange: str | None) -> None:
    instrument = Instrument("X", asset_class, "EUR", exchange)
    with pytest.raises(ValueError, match=r"costes desconocidos para X .*añade costs\.exchanges\."):
        model().estimate(instrument, 10, 100.0)


def test_non_usd_other_classes_unchanged() -> None:
    m = CostModel.from_dict({**COSTS, "forex": {"commission_rate": 0.00002, "commission_min": 2.0}})
    assert m.estimate(Instrument("BTC-EUR", AssetClass.CRYPTO, "EUR"), 0.1, 40_000.0) > 0
    assert m.estimate(Instrument("EURGBP", AssetClass.FOREX, "GBP"), 10_000, 0.85) > 0


def test_ibis_alias_costs_like_xetra() -> None:
    m = CostModel.from_config()
    xetra = Instrument("SAP", AssetClass.STOCK, "EUR", "XETRA")
    ibis = Instrument("SAP", AssetClass.STOCK, "EUR", "IBIS")
    assert m.params_for(ibis) == m.params_for(xetra)
    assert m.estimate(ibis, 10, 100.0) == pytest.approx(m.estimate(xetra, 10, 100.0))


def test_usd_without_exchange_works_as_before() -> None:
    m = CostModel.from_config()
    assert m.estimate(Instrument("AAPL", AssetClass.STOCK), 10, 100.0) == pytest.approx(1.0 + 1000 * SPREAD)


# ------------------------------------------------------------------ S12: sobrescrituras por clase dentro de la bolsa


def _with_by_class(by_class: Any) -> CostModel:
    costs = {**COSTS, "exchanges": {"BME": {**EUROPE, "buy_tax_rate": 0.002, "by_asset_class": by_class}}}
    return CostModel.from_dict(costs)


def test_by_asset_class_quita_el_impuesto_solo_a_los_etf() -> None:
    m = _with_by_class({"etf": {"buy_tax_rate": 0}})
    etf = Instrument("CSPX", AssetClass.ETF, "EUR", "BME")
    assert m.params_for(etf).buy_tax_rate == 0
    assert m.params_for(etf).commission_rate == 0.0005  # lo demás de la bolsa se mantiene
    assert m.params_for(SAN).buy_tax_rate == 0.002  # las acciones siguen pagando
    assert m.estimate(etf, 1000, 10.0) < model().estimate(Instrument("CSPX", AssetClass.ETF, "EUR", "BME"), 1000, 10.0)


def test_sin_by_asset_class_todo_igual() -> None:
    etf = Instrument("CSPX", AssetClass.ETF, "EUR", "BME")
    assert model().params_for(etf).buy_tax_rate == 0.002


@pytest.mark.parametrize(
    ("by_class", "match"),
    [
        ({"bonos": {"buy_tax_rate": 0}}, "clase de activo desconocida"),
        ({"etf": {"stamp_duty": 0}}, "desconocidas"),
        ({"etf": {"buy_tax_rate": -1}}, "buy_tax_rate"),
        ({"etf": 0}, "diccionario"),
        ([("etf", {})], "diccionario"),
    ],
)
def test_by_asset_class_invalido(by_class: Any, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        _with_by_class(by_class)


def test_config_de_ejemplo_etf_europeos_sin_impuesto() -> None:
    m = CostModel.from_config()
    for exchange in ("LSE", "SBF", "BVME", "BME"):
        assert m.params_for(Instrument("X", AssetClass.ETF, "EUR", exchange)).buy_tax_rate == 0
        assert m.params_for(Instrument("X", AssetClass.STOCK, "EUR", exchange)).buy_tax_rate > 0
