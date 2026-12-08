"""Precios de cripto en vivo gratis (Coinbase → Kraken) y fuente del precio en el cliente IBKR."""

from __future__ import annotations

from typing import Any

import pytest

from execution.public_prices import PublicCryptoPrices


class _Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def _fetcher(responses: dict[str, Any], asked: list[str]) -> Any:
    def fetch(url: str) -> Any:
        asked.append(url)
        for key, value in responses.items():
            if key in url:
                if isinstance(value, Exception):
                    raise value
                return value
        raise OSError("sin red")

    return fetch


def test_coinbase_primero() -> None:
    asked: list[str] = []
    prices = PublicCryptoPrices(_fetcher({"coinbase": {"price": "91500.12"}}, asked))
    quote = prices.quote("btc", "usd")
    assert quote is not None and (quote.price, quote.source) == (91500.12, "coinbase")
    assert asked == ["https://api.exchange.coinbase.com/products/BTC-USD/ticker"]


def test_si_coinbase_falla_usa_kraken_con_xbt() -> None:
    asked: list[str] = []
    kraken = {"error": [], "result": {"XXBTZUSD": {"c": ["91000.5", "0.01"]}}}
    prices = PublicCryptoPrices(_fetcher({"coinbase": OSError("503"), "kraken": kraken}, asked))
    quote = prices.quote("BTC", "USD")
    assert quote is not None and (quote.price, quote.source) == (91000.5, "kraken")
    assert asked[-1] == "https://api.kraken.com/0/public/Ticker?pair=XBTUSD"


@pytest.mark.parametrize(
    "coinbase,kraken",
    [
        ({"message": "NotFound"}, {"error": ["EQuery:Unknown asset pair"], "result": {}}),
        ({"price": "0"}, {"error": [], "result": {"X": {"c": ["nan"]}}}),
        ("html", {"error": [], "result": {"A": {}, "B": {}}}),
    ],
)
def test_respuestas_raras_dan_none(coinbase: Any, kraken: Any) -> None:
    prices = PublicCryptoPrices(_fetcher({"coinbase": coinbase, "kraken": kraken}, []))
    assert prices.quote("ETH", "USD") is None


def test_sin_red_da_none_sin_lanzar() -> None:
    assert PublicCryptoPrices(_fetcher({}, [])).quote("BTC", "USD") is None


def test_cache_de_unos_segundos() -> None:
    asked: list[str] = []
    clock = _Clock()
    prices = PublicCryptoPrices(_fetcher({"coinbase": {"price": "100"}}, asked), clock=clock, cache_seconds=15)
    prices.quote("BTC", "USD")
    clock.t = 10
    prices.quote("BTC", "USD")
    assert len(asked) == 1
    clock.t = 16
    prices.quote("BTC", "USD")
    assert len(asked) == 2
