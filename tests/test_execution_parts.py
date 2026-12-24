"""Piezas de execution/: libro (precio medio y persistencia), ajustes, mapeo de contratos y cliente ib_async."""

from __future__ import annotations

import json
import sys
import types
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.contracts import AssetClass, Fill, Instrument
from execution.ib_async_client import IbAsyncClient, _num
from execution.ibkr_client import (
    ContractSpec,
    OrderAction,
    OrderRequest,
    OrderStatus,
    SecType,
    UnsupportedInstrumentError,
    contract_to_instrument,
    instrument_to_contract,
    normalize_ib_status,
)
from execution.ledger import Ledger, OrderRecord, PendingFill
from execution.settings import IbkrSettings, read_dotenv
from tests.helpers_execution import AAPL, BTC, SPY, T0

SPY_C = ContractSpec(SecType.STOCK, "SPY", "USD", "SMART")
TOL = 1e-9


def ledger(cash: float = 10_000.0) -> Ledger:
    return Ledger(cash=cash)


# --- Libro --------------------------------------------------------------------------------------------------------


def test_precio_medio_al_ampliar_reducir_y_cerrar() -> None:
    lg = ledger()
    lg.apply_trade(SPY, SPY_C, 10, 100.0, TOL)
    lg.apply_trade(SPY, SPY_C, 10, 110.0, TOL)
    assert lg.positions[SPY_C.key].avg_price == pytest.approx(105.0)
    lg.apply_trade(SPY, SPY_C, -5, 120.0, TOL)  # reducir no cambia el coste medio
    assert lg.positions[SPY_C.key].quantity == 15
    assert lg.positions[SPY_C.key].avg_price == pytest.approx(105.0)
    lg.apply_trade(SPY, SPY_C, -15, 90.0, TOL)
    assert SPY_C.key not in lg.positions
    assert lg.cash == pytest.approx(10_000 - 1_000 - 1_100 + 600 + 1_350)


def test_cruzar_cero_abre_al_precio_nuevo() -> None:
    lg = ledger()
    lg.apply_trade(SPY, SPY_C, 10, 100.0, TOL)
    lg.apply_trade(SPY, SPY_C, -15, 90.0, TOL)
    pos = lg.positions[SPY_C.key]
    assert (pos.quantity, pos.avg_price) == (-5, 90.0)


def test_cripto_fraccionaria_cierra_dentro_de_tolerancia() -> None:
    lg = ledger()
    btc = ContractSpec(SecType.CRYPTO, "BTC", "USD", "PAXOS")
    lg.apply_trade(BTC, btc, 0.1, 50_000.0, 1e-6)
    lg.apply_trade(BTC, btc, -0.1 + 1e-9, 50_000.0, 1e-6)
    assert btc.key not in lg.positions


def test_sin_cash_inicial_no_opera() -> None:
    with pytest.raises(RuntimeError):
        Ledger().apply_trade(SPY, SPY_C, 1, 1.0, TOL)


def test_libro_ida_y_vuelta_y_escritura_atomica(tmp_path: Path) -> None:
    lg = ledger()
    lg.account = "DU1"
    lg.apply_trade(SPY, SPY_C, 3, 100.0, TOL)
    lg.orders["aitrader-1"] = OrderRecord("aitrader-1", SPY, SPY_C, OrderAction.BUY, 3, T0, OrderStatus.FILLED, 7, 3)
    lg.seen_exec_ids.add("e1")
    lg.awaiting_commission["e2"] = PendingFill("e2", AAPL, T0, -2, 150.0)
    lg.outbox.append(Fill(SPY, T0, 3, 100.0, 1.0))
    lg.pending_flats[SPY_C.key] = SPY
    lg.peak_equity, lg.day_start_equity, lg.day, lg.last_state_at = 10_100.0, 10_050.0, "2026-12-07", T0
    path = tmp_path / "sub" / "ledger.json"
    lg.save(path)
    assert not path.with_suffix(".json.tmp").exists()
    back = Ledger.load(path)
    assert back.to_dict() == lg.to_dict()
    assert back.outbox == lg.outbox


def test_libro_con_version_desconocida(tmp_path: Path) -> None:
    path = tmp_path / "l.json"
    path.write_text(json.dumps({"version": 99}))
    with pytest.raises(ValueError, match="versión"):
        Ledger.load(path)


def test_libro_inexistente_o_en_memoria() -> None:
    assert Ledger.load(None).cash is None
    ledger().save(None)  # no hace nada


# --- Ajustes ------------------------------------------------------------------------------------------------------


def test_dotenv_con_comentarios(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("# c\nIBKR_PORT=7497          # 7497 = paper\nIBKR_HOST='10.0.0.2'\nRARO\n\n")
    assert read_dotenv(tmp_path / ".env") == {"IBKR_PORT": "7497", "IBKR_HOST": "10.0.0.2"}
    assert read_dotenv(tmp_path / "no.env") == {}
    # El Bloc de notas puede guardar una marca invisible al principio: la primera clave se perdía sin avisar.
    (tmp_path / "b.env").write_bytes(b"\xef\xbb\xbfIBKR_IGNORAR=NVDA\r\nOTRA=1\r\n")
    assert read_dotenv(tmp_path / "b.env") == {"IBKR_IGNORAR": "NVDA", "OTRA": "1"}
    (tmp_path / "c.env").write_bytes(b"NTFY_NOMBRE=Jos\xe9\nIBKR_PORT=4002\n")  # guardado en ANSI, no en UTF-8
    assert read_dotenv(tmp_path / "c.env")["IBKR_PORT"] == "4002"


def test_carga_entorno_y_config(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("IBKR_PORT=4002\nIBKR_ACCOUNT=DU5\n")
    s = IbkrSettings.load(
        env={"IBKR_CLIENT_ID": "7"},
        config={"ibkr": {"crypto_exchange": "ZEROHASH", "ledger_path": "var/x.json", "live_ports": [7496]}},
        root=tmp_path,
    )
    assert (s.port, s.client_id, s.account, s.crypto_exchange) == (4002, 7, "DU5", "ZEROHASH")
    assert s.ledger_path == tmp_path / "var" / "x.json"


def test_config_de_ejemplo_es_valida() -> None:
    s = IbkrSettings.load(env={}, root=Path("/nonexistent"))
    assert s.port == 7497 and s.on_startup_mismatch == "halt" and s.ledger_path is not None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"on_startup_mismatch": "ignore"},
        {"reconnect_attempts": 0},
        {"crypto_limit_slippage": 0.5},
        {"order_ref_prefix": "a-b"},
        {"paper_account_prefixes": ()},
    ],
)
def test_ajustes_invalidos(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        IbkrSettings(**kwargs)


def test_orden_valida_cantidad_y_limite() -> None:
    with pytest.raises(ValueError):
        OrderRequest("r", "DU1", SPY_C, OrderAction.BUY, 0, "MKT", "DAY")
    with pytest.raises(ValueError):
        OrderRequest("r", "DU1", SPY_C, OrderAction.BUY, 1, "LMT", "IOC")


# --- Contratos -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("instrument", "expected"),
    [
        (Instrument("spy", AssetClass.ETF), ContractSpec(SecType.STOCK, "SPY", "USD", "SMART")),
        (Instrument("AAPL", AssetClass.STOCK, exchange="NASDAQ"), ContractSpec(SecType.STOCK, "AAPL", "USD", "SMART")),
        (Instrument("BTC/USD", AssetClass.CRYPTO), ContractSpec(SecType.CRYPTO, "BTC", "USD", "PAXOS")),
        (Instrument("eth-usd", AssetClass.CRYPTO), ContractSpec(SecType.CRYPTO, "ETH", "USD", "PAXOS")),
        (Instrument("SOL", AssetClass.CRYPTO), ContractSpec(SecType.CRYPTO, "SOL", "USD", "PAXOS")),
    ],
)
def test_mapeo_de_contratos(instrument: Instrument, expected: ContractSpec) -> None:
    assert instrument_to_contract(instrument, base_currency="USD", crypto_exchange="PAXOS") == expected


def test_cripto_contra_otra_divisa_no() -> None:
    with pytest.raises(UnsupportedInstrumentError):
        instrument_to_contract(Instrument("BTC/EUR", AssetClass.CRYPTO), base_currency="USD", crypto_exchange="P")


def test_contrato_desconocido_a_activo() -> None:
    assert contract_to_instrument(SPY_C) == Instrument("SPY", AssetClass.STOCK, "USD")
    btc = contract_to_instrument(ContractSpec(SecType.CRYPTO, "BTC", "USD", "PAXOS"))
    assert btc == Instrument("BTC/USD", AssetClass.CRYPTO, "USD")


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("Filled", OrderStatus.FILLED),
        ("Cancelled", OrderStatus.CANCELLED),
        ("ApiCancelled", OrderStatus.CANCELLED),
        ("Inactive", OrderStatus.REJECTED),
        ("PreSubmitted", OrderStatus.SUBMITTED),
        ("PendingCancel", OrderStatus.SUBMITTED),
        ("AlgoNuevo", OrderStatus.SUBMITTED),
    ],
)
def test_estados_de_ibkr(status: str, expected: OrderStatus) -> None:
    assert normalize_ib_status(status) is expected


# --- Cliente ib_async (con un módulo ib_async falso: solo se prueba la traducción) ----------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(Decimal("1.25"), 1.25), (None, None), (float("nan"), None), (1.7976931348623157e308, None), ("x", None)],
)
def test_num(raw: object, expected: float | None) -> None:
    assert _num(raw) == expected


class _FakeIB:
    def __init__(self) -> None:
        self.placed: list[tuple[Any, Any]] = []
        self.cancelled: list[Any] = []
        self._fills: list[Any] = []
        self._trades: list[Any] = []
        self._positions: list[Any] = []

    def connect(self, *a: Any, **k: Any) -> None: ...
    def reqMarketDataType(self, t: int) -> None: ...  # noqa: N802
    def isConnected(self) -> bool:  # noqa: N802
        return True

    def sleep(self, s: float) -> None: ...
    def qualifyContracts(self, c: Any) -> list[Any]:  # noqa: N802
        return [c]

    def placeOrder(self, contract: Any, order: Any) -> Any:  # noqa: N802
        order.orderId = 42
        self.placed.append((contract, order))
        return SimpleNamespace(order=order)

    def openTrades(self) -> list[Any]:  # noqa: N802
        return [SimpleNamespace(order=o) for _, o in self.placed]

    def cancelOrder(self, order: Any) -> None:  # noqa: N802
        self.cancelled.append(order)

    def trades(self) -> list[Any]:
        return self._trades

    def fills(self) -> list[Any]:
        return self._fills

    def positions(self, account: str) -> list[Any]:
        return self._positions

    def portfolio(self) -> list[Any]:
        return []


def _fake_lib() -> types.ModuleType:
    mod = types.ModuleType("ib_async")

    class Order(SimpleNamespace):
        pass

    def contract(sec: str) -> Any:
        return lambda symbol, exchange, currency: SimpleNamespace(
            secType=sec, symbol=symbol, exchange=exchange, currency=currency
        )

    mod.IB = _FakeIB  # type: ignore[attr-defined]
    mod.Order = Order  # type: ignore[attr-defined]
    mod.Stock = contract("STK")  # type: ignore[attr-defined]
    mod.Crypto = contract("CRYPTO")  # type: ignore[attr-defined]
    return mod


@pytest.fixture
def ib_client(monkeypatch: pytest.MonkeyPatch) -> tuple[IbAsyncClient, _FakeIB]:
    monkeypatch.setitem(sys.modules, "ib_async", _fake_lib())
    client = IbAsyncClient()
    ib: _FakeIB = client._ib
    return client, ib


def test_cliente_envia_orden_con_order_ref(ib_client: tuple[IbAsyncClient, _FakeIB]) -> None:
    client, ib = ib_client
    req = OrderRequest("aitrader-1", "DU1", SPY_C, OrderAction.BUY, 5, "MKT", "DAY")
    assert client.place_order(req) == 42
    contract, order = ib.placed[0]
    assert (contract.secType, contract.symbol) == ("STK", "SPY")
    assert (order.action, order.totalQuantity, order.orderRef, order.account, order.tif) == (
        "BUY",
        5,
        "aitrader-1",
        "DU1",
        "DAY",
    )
    client.cancel_order("aitrader-1")
    assert ib.cancelled == [order]


def test_las_ordenes_de_una_posicion_salen_por_smart_aunque_ibkr_diga_su_bolsa(
    ib_client: tuple[IbAsyncClient, _FakeIB],
) -> None:
    """IBKR da las posiciones con su bolsa (NASDAQ): un stop o un cierre enviado directo a ella se rechaza."""
    client, ib = ib_client
    stk = SimpleNamespace(secType="STK", symbol="AAPL", currency="USD", exchange="NASDAQ")
    ib._positions = [SimpleNamespace(account="DU1", contract=stk, position=Decimal("5"), avgCost=Decimal("200"))]
    (pos,) = client.positions("DU1")
    client.place_order(OrderRequest("aitrader-1", "DU1", pos.contract, OrderAction.SELL, 5, "MKT", "DAY"))
    assert ib.placed[0][0].exchange == "SMART"


def test_cliente_traduce_ejecuciones(ib_client: tuple[IbAsyncClient, _FakeIB]) -> None:
    client, ib = ib_client
    stk = SimpleNamespace(secType="STK", symbol="SPY", currency="USD", exchange="ARCA")
    opt = SimpleNamespace(secType="OPT", symbol="SPY", currency="USD", exchange="SMART")
    ex = SimpleNamespace(
        execId="e.01",
        orderId=42,
        orderRef="aitrader-1",
        acctNumber="DU1",
        side="BOT",
        shares=Decimal("5"),
        price=Decimal("400.5"),
        time=datetime(2026, 12, 7, 15, 0, tzinfo=UTC),
    )
    no_comm = SimpleNamespace(execId="", commissionAndFees=None, currency="")
    with_comm = SimpleNamespace(execId="e.01", commissionAndFees=Decimal("1.02"), currency="USD")
    ib._fills = [
        SimpleNamespace(contract=stk, execution=ex, commissionReport=no_comm),
        SimpleNamespace(contract=opt, execution=ex, commissionReport=with_comm),  # opciones: no son nuestras
    ]
    (rep,) = client.executions()
    assert (rep.side, rep.shares, rep.price, rep.commission, rep.contract.key) == (
        OrderAction.BUY,
        5.0,
        400.5,
        None,
        "STK:SPY:USD",
    )
    ib._fills = [SimpleNamespace(contract=stk, execution=ex, commissionReport=with_comm)]
    assert client.executions()[0].commission == pytest.approx(1.02)


def test_cliente_traduce_estados_y_posiciones(ib_client: tuple[IbAsyncClient, _FakeIB]) -> None:
    client, ib = ib_client
    log = [SimpleNamespace(message="Order rejected - reason: margin", errorCode=201)]
    ib._trades = [
        SimpleNamespace(
            order=SimpleNamespace(orderRef="aitrader-2", orderId=43),
            orderStatus=SimpleNamespace(status="Inactive", filled=Decimal("0"), remaining=Decimal("5")),
            log=log,
        ),
        SimpleNamespace(order=SimpleNamespace(orderRef="", orderId=1), orderStatus=None, log=[]),  # manual
    ]
    (upd,) = client.order_updates()
    assert (upd.status, upd.message, upd.remaining) == (OrderStatus.REJECTED, "Order rejected - reason: margin", 5)
    stk = SimpleNamespace(secType="STK", symbol="spy", currency="USD", exchange="")
    ib._positions = [SimpleNamespace(account="DU1", contract=stk, position=Decimal("-3"), avgCost=Decimal("401"))]
    (pos,) = client.positions("DU1")
    assert (pos.contract.key, pos.quantity, pos.avg_cost) == ("STK:SPY:USD", -3, 401)


def test_sin_datos_en_vivo_usa_el_ultimo_cierre_del_historico(ib_client: tuple[IbAsyncClient, _FakeIB]) -> None:
    client, ib = ib_client
    asked: list[str] = []

    def no_tickers(*contracts: Any) -> list[Any]:
        raise RuntimeError("Error 10197: no hay datos durante sesiones competidoras en directo")

    def history(contract: Any, **kw: Any) -> list[Any]:
        asked.append(kw["whatToShow"])
        if kw["whatToShow"] == "AGGTRADES":
            return []
        return [SimpleNamespace(close=90_000.0), SimpleNamespace(close=91_500.0)]

    ib.reqTickers = no_tickers  # type: ignore[attr-defined]
    ib.reqHistoricalData = history  # type: ignore[attr-defined]
    btc = ContractSpec(SecType.CRYPTO, "BTC", "USD", "PAXOS")
    assert client.market_price(btc) == 91_500.0
    assert asked == ["AGGTRADES", "MIDPOINT"]

    ib.reqHistoricalData = lambda contract, **kw: (_ for _ in ()).throw(TimeoutError())  # type: ignore[attr-defined]
    assert client.market_price(ContractSpec(SecType.STOCK, "AAPL", "USD", "SMART")) is None


def test_ignorar_simbolos_desde_env_y_config() -> None:
    from execution.settings import parse_symbols

    s = IbkrSettings.load(
        env={"IBKR_IGNORAR": "nvda, aapl"}, config={"ibkr": {"ignore_symbols": ["TSLA"]}}, root=Path("/nonexistent")
    )
    assert s.ignore_symbols == frozenset({"NVDA", "AAPL", "TSLA"})
    assert parse_symbols("") == frozenset()


def test_cripto_usa_precio_publico_en_vivo_y_apunta_la_fuente(monkeypatch: pytest.MonkeyPatch) -> None:
    from execution.public_prices import PublicCryptoPrices

    monkeypatch.setitem(sys.modules, "ib_async", _fake_lib())
    public = PublicCryptoPrices(lambda url: {"price": "92000"})
    client = IbAsyncClient(public_prices=public)
    ib: _FakeIB = client._ib
    ib.reqTickers = lambda *c: (_ for _ in ()).throw(AssertionError("no debe pedir a IBKR"))  # type: ignore[attr-defined]
    btc = ContractSpec(SecType.CRYPTO, "BTC", "USD", "PAXOS")
    assert client.market_price(btc) == 92_000.0
    assert client.price_source(btc) == "coinbase"


def test_cripto_sin_api_publica_vuelve_a_ibkr(monkeypatch: pytest.MonkeyPatch) -> None:
    from execution.public_prices import PublicCryptoPrices

    def offline(url: str) -> Any:
        raise OSError("sin red")

    monkeypatch.setitem(sys.modules, "ib_async", _fake_lib())
    client = IbAsyncClient(public_prices=PublicCryptoPrices(offline))
    ib: _FakeIB = client._ib
    ticker = SimpleNamespace(marketPrice=lambda: 91_000.0, close=None, marketDataType=3)
    ib.reqTickers = lambda *c: [ticker]  # type: ignore[attr-defined]
    btc = ContractSpec(SecType.CRYPTO, "BTC", "USD", "PAXOS")
    assert client.market_price(btc) == 91_000.0
    assert client.price_source(btc) == "ibkr_diferido"


@pytest.mark.parametrize("data_type,source", [(1, "ibkr_vivo"), (2, "ibkr_congelado"), (4, "ibkr_diferido_congelado")])
def test_bolsa_apunta_si_ibkr_dio_vivo_o_diferido(
    ib_client: tuple[IbAsyncClient, _FakeIB], data_type: int, source: str
) -> None:
    client, ib = ib_client
    ticker = SimpleNamespace(marketPrice=lambda: 230.5, close=None, marketDataType=data_type)
    ib.reqTickers = lambda *c: [ticker]  # type: ignore[attr-defined]
    aapl = ContractSpec(SecType.STOCK, "AAPL", "USD", "SMART")
    assert client.market_price(aapl) == 230.5
    assert client.price_source(aapl) == source


def test_sin_datos_la_fuente_es_el_ultimo_cierre(ib_client: tuple[IbAsyncClient, _FakeIB]) -> None:
    client, ib = ib_client
    ib.reqTickers = lambda *c: []  # type: ignore[attr-defined]
    ib.reqHistoricalData = lambda contract, **kw: [SimpleNamespace(close=229.0)]  # type: ignore[attr-defined]
    aapl = ContractSpec(SecType.STOCK, "AAPL", "USD", "SMART")
    assert client.market_price(aapl) == 229.0
    assert client.price_source(aapl) == "ibkr_ultimo_cierre"
