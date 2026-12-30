"""Piezas de execution/: libro (precio medio y persistencia), ajustes, mapeo de contratos y cliente ib_async."""

from __future__ import annotations

import asyncio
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
from execution import ib_async_client
from execution.ib_async_client import IbAsyncClient, _num
from execution.ibkr_client import (
    BrokerConnectionError,
    BrokerError,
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


def test_un_ajuste_vacio_con_su_comentario_al_lado_sigue_vacio(tmp_path: Path) -> None:
    """Así es ``.env.example``, que la app copia tal cual a ``.env`` al instalarse. Con el comentario por valor, el
    servidor no arrancaba («NTFY_SERVIDOR debe empezar por https://») y el motor buscaba una cuenta que no existe."""
    lines = "IBKR_ACCOUNT=           # cuenta paper (DU...)\nNTFY_TEMA=\t# nombre largo\nCLAVE=#1\nVACIA=\n"
    (tmp_path / ".env").write_text(lines, encoding="utf-8")
    assert read_dotenv(tmp_path / ".env") == {"IBKR_ACCOUNT": "", "NTFY_TEMA": "", "CLAVE": "#1", "VACIA": ""}

    factory = read_dotenv(Path(__file__).resolve().parents[1] / ".env.example")
    assert factory["IBKR_PORT"] == "7497" and factory["IBKR_ACCOUNT"] == factory["NTFY_SERVIDOR"] == ""
    assert [name for name, value in factory.items() if "#" in value] == []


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


class _Event:
    """Como los eventos de ``ib_async``: se apuntan funciones con ``+=``."""

    def __init__(self) -> None:
        self.listeners: list[Any] = []

    def __iadd__(self, listener: Any) -> _Event:
        self.listeners.append(listener)
        return self

    def emit(self, *args: Any) -> None:
        for listener in self.listeners:
            listener(*args)


class _FakeIB:
    def __init__(self) -> None:
        self.placed: list[tuple[Any, Any]] = []
        self.cancelled: list[Any] = []
        self._fills: list[Any] = []
        self._trades: list[Any] = []
        self._positions: list[Any] = []
        self._portfolio: list[Any] = []
        self.connect_error: Exception | None = None
        self.refreshed: list[str] = []
        self.lines: list[Any] = []  # líneas de datos abiertas
        self.min_ticks: list[Any] = [Decimal("0.01")]  # lo que contesta IBKR a cada consulta del contrato
        self.unknown_symbols: set[str] = set()
        self.errorEvent = _Event()
        self.filters: list[Any] = []
        self.RequestTimeout = 0.0  # como ib_async: 0 = esperar para siempre
        self.connect_limits: list[float] = []
        self.disconnected = False

    def disconnect(self) -> None:
        self.disconnected = True

    def connect(self, *a: Any, **k: Any) -> None:
        self.connect_limits.append(self.RequestTimeout)
        if self.connect_error is not None:
            raise self.connect_error

    def reqMarketDataType(self, t: int) -> None: ...  # noqa: N802
    def isConnected(self) -> bool:  # noqa: N802
        return True

    def sleep(self, s: float) -> None: ...
    def qualifyContracts(self, c: Any) -> list[Any]:  # noqa: N802
        return [None if c.symbol in self.unknown_symbols else c]

    def reqAllOpenOrders(self) -> None:  # noqa: N802
        self.refreshed.append("órdenes abiertas")

    def reqCompletedOrders(self, api_only: bool) -> None:  # noqa: N802
        self.refreshed.append("órdenes terminadas")

    def reqExecutions(self) -> None:  # noqa: N802
        self.refreshed.append("ejecuciones")

    async def reqExecutionsAsync(self, wanted: Any) -> list[Any]:  # noqa: N802
        self.filters.append(wanted)
        return []

    def reqPositions(self) -> None:  # noqa: N802
        self.refreshed.append("posiciones")

    def reqMktData(self, contract: Any, *a: Any) -> Any:  # noqa: N802
        line = SimpleNamespace(contract=contract, marketDataType=1, marketPrice=lambda: 230.5, volume=1000.0)
        self.lines.append(line)
        return line

    def cancelMktData(self, contract: Any) -> None:  # noqa: N802
        self.lines = [line for line in self.lines if line.contract is not contract]

    def reqContractDetails(self, contract: Any) -> list[Any]:  # noqa: N802
        return [SimpleNamespace(minTick=tick) for tick in self.min_ticks[:1]]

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
        return self._portfolio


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
    mod.ExecutionFilter = lambda lastNDays: SimpleNamespace(lastNDays=lastNDays)  # type: ignore[attr-defined]  # noqa: N803
    mod.util = SimpleNamespace(run=asyncio.run)  # type: ignore[attr-defined]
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


@pytest.mark.parametrize(
    "order_type,prices,expected",
    [
        ("MKT", {}, {}),
        ("LMT", {"limit_price": 99.9}, {"lmtPrice": 99.9}),
        ("STP", {"stop_price": 95.0}, {"auxPrice": 95.0}),
        ("STP LMT", {"stop_price": 95.0, "limit_price": 94.5}, {"auxPrice": 95.0, "lmtPrice": 94.5}),
        ("TRAIL", {"trailing_percent": 4.0}, {"trailingPercent": 4.0}),
        (
            "TRAIL",
            {"trailing_percent": 4.0, "trail_stop_price": 100.0},
            {"trailingPercent": 4.0, "trailStopPrice": 100.0},
        ),
    ],
)
def test_cada_precio_de_la_orden_va_en_su_campo_de_ibkr(
    ib_client: tuple[IbAsyncClient, _FakeIB], order_type: str, prices: dict[str, float], expected: dict[str, float]
) -> None:
    """Un precio en el campo que no es deja el stop en otro sitio; los que no se usan no se rellenan."""
    client, ib = ib_client
    client.place_order(OrderRequest("aitrader-1", "DU1", SPY_C, OrderAction.SELL, 5, order_type, "GTC", **prices))
    order = ib.placed[0][1]
    fields = ("lmtPrice", "auxPrice", "trailingPercent", "trailStopPrice")
    assert {f: getattr(order, f) for f in fields if hasattr(order, f)} == expected
    assert (order.orderType, order.tif, order.transmit) == (order_type, "GTC", True)


def test_cancelar_toca_solo_la_orden_pedida_y_avisa_si_ya_no_esta(ib_client: tuple[IbAsyncClient, _FakeIB]) -> None:
    client, ib = ib_client
    for ref in ("aitrader-1", "aitrader-2"):
        client.place_order(OrderRequest(ref, "DU1", SPY_C, OrderAction.BUY, 5, "MKT", "DAY"))
    client.cancel_order("aitrader-2")
    assert [o.orderRef for o in ib.cancelled] == ["aitrader-2"]
    with pytest.raises(BrokerError, match="aitrader-3"):
        client.cancel_order("aitrader-3")
    assert len(ib.cancelled) == 1


def test_un_simbolo_que_ibkr_no_conoce_no_manda_la_orden_y_se_vuelve_a_preguntar(
    ib_client: tuple[IbAsyncClient, _FakeIB],
) -> None:
    client, ib = ib_client
    ib.unknown_symbols = {"SPY"}
    order = OrderRequest("aitrader-1", "DU1", SPY_C, OrderAction.BUY, 5, "MKT", "DAY")
    with pytest.raises(BrokerError, match="no reconoce el contrato STK:SPY:USD"):
        client.place_order(order)
    assert ib.placed == []
    ib.unknown_symbols = set()
    assert client.place_order(order) == 42


def test_si_el_gateway_no_contesta_es_un_error_de_conexion(ib_client: tuple[IbAsyncClient, _FakeIB]) -> None:
    client, ib = ib_client
    ib.connect_error = TimeoutError()
    with pytest.raises(BrokerConnectionError, match="127.0.0.1:4002"):
        client.connect("127.0.0.1", 4002, 21, 1.0)


def test_un_gateway_que_conecta_y_no_contesta_no_cuelga_el_motor(
    ib_client: tuple[IbAsyncClient, _FakeIB], monkeypatch: pytest.MonkeyPatch
) -> None:
    """30-12-2026: al despertar de una suspensión, el Gateway aceptaba la conexión y no contestaba a lo demás."""
    client, ib = ib_client

    def silence() -> None:
        assert ib.RequestTimeout > 0, "sin espera máxima, el motor se quedaría aquí para siempre"
        raise TimeoutError

    client.connect("127.0.0.1", 4002, 21, 1.0)
    monkeypatch.setattr(ib, "reqAllOpenOrders", silence)
    with pytest.raises(BrokerConnectionError, match="no contesta"):
        client.refresh()
    assert ib.disconnected  # el siguiente paso abre una conexión nueva en vez de esperar otra vez a la muda
    client.connect("127.0.0.1", 4002, 21, 1.0)
    assert ib.connect_limits == [0, 0]  # conectar tiene su propio límite por fase


def test_al_reconectar_se_pide_todo_lo_que_pudo_cambiar(ib_client: tuple[IbAsyncClient, _FakeIB]) -> None:
    client, ib = ib_client
    client.refresh()
    assert sorted(ib.refreshed) == ["ejecuciones", "posiciones", "órdenes abiertas", "órdenes terminadas"]


@pytest.mark.parametrize(("code", "lines_lost"), [(1101, True), (1102, False)])
def test_cuando_el_gateway_recupera_su_conexion_con_ibkr_se_pide_todo_otra_vez(
    ib_client: tuple[IbAsyncClient, _FakeIB], code: int, lines_lost: bool
) -> None:
    """Un corte de internet no cierra la conexión del motor con IB Gateway, así que no hay reconexión que lo pida: sin
    esto, tras un «data lost» las posiciones se quedaban como estaban y la siguiente operación parecía un descuadre."""
    client, ib = ib_client
    client.subscribe_quote(SPY_C)
    ib.errorEvent.emit(-1, 1100, "Connectivity between IB and the TWS has been lost.", None)
    client.pump()
    assert ib.refreshed == []  # sin conexión no hay nada que preguntar
    ib.errorEvent.emit(-1, code, "Connectivity between IB and TWS has been restored", None)
    assert ib.refreshed == []  # nunca desde el propio aviso
    client.pump()
    client.pump()
    assert sorted(ib.refreshed) == ["ejecuciones", "posiciones", "órdenes abiertas", "órdenes terminadas"]
    assert (client.read_tick(SPY_C) is None) is lines_lost


def test_si_vuelve_a_caerse_al_pedirlo_se_pide_en_la_lectura_siguiente(
    ib_client: tuple[IbAsyncClient, _FakeIB], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, ib = ib_client
    ib.errorEvent.emit(-1, 1102, "Connectivity between IB and TWS has been restored", None)
    with monkeypatch.context() as patch, pytest.raises(ConnectionError):
        patch.setattr(ib, "reqAllOpenOrders", lambda: (_ for _ in ()).throw(ConnectionError("Not connected")))
        client.pump()
    client.pump()
    assert len(ib.refreshed) == 4


def test_las_ejecuciones_de_otros_dias_se_piden_con_su_filtro(
    ib_client: tuple[IbAsyncClient, _FakeIB], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, ib = ib_client
    client.request_past_executions(7)
    assert [f.lastNDays for f in ib.filters] == [7]

    async def never(_filter: Any) -> None:
        await asyncio.sleep(60)

    monkeypatch.setattr(ib, "reqExecutionsAsync", never)
    monkeypatch.setattr(ib_async_client, "_PAST_EXECUTIONS_TIMEOUT_S", 0.01)
    with pytest.raises(TimeoutError):  # un Gateway que no contesta no deja colgado el motor
        client.request_past_executions(7)


def test_una_version_vieja_de_ib_async_no_sabe_pedirlas(ib_client: tuple[IbAsyncClient, _FakeIB]) -> None:
    client, _ = ib_client
    client._lib.ExecutionFilter = lambda clientId=0, acctCode="": None  # noqa: N803
    with pytest.raises(BrokerError, match="ib_async"):
        client.request_past_executions(7)


def test_las_lineas_de_precio_se_abren_una_vez_y_de_nuevo_tras_reconectar(
    ib_client: tuple[IbAsyncClient, _FakeIB],
) -> None:
    client, ib = ib_client
    assert client.read_tick(SPY_C) is None
    client.subscribe_quote(SPY_C)
    client.subscribe_quote(SPY_C)
    assert len(ib.lines) == 1
    tick = client.read_tick(SPY_C)
    assert tick is not None and (tick.price, tick.day_volume, tick.source) == (230.5, 1000.0, "ibkr_vivo")

    ib.lines.clear()  # se cae la conexión: IBKR olvida las líneas
    client.connect("127.0.0.1", 4002, 21, 1.0)
    assert client.read_tick(SPY_C) is None
    client.subscribe_quote(SPY_C)
    assert len(ib.lines) == 1
    client.unsubscribe_quote(SPY_C)
    client.unsubscribe_quote(SPY_C)
    assert ib.lines == [] and client.read_tick(SPY_C) is None


def test_el_tick_minimo_se_pregunta_una_vez_y_nunca_vale_cero(ib_client: tuple[IbAsyncClient, _FakeIB]) -> None:
    client, ib = ib_client
    ib.min_ticks = []
    with pytest.raises(BrokerError, match="no conoce"):
        client.min_tick(SPY_C)
    for bad in (Decimal("0"), None, 1.7976931348623157e308):  # el último es el «sin valor» de IBKR
        ib.min_ticks = [bad]
        with pytest.raises(BrokerError, match="tick mínimo inválido"):
            client.min_tick(SPY_C)
    ib.min_ticks = [Decimal("0.01")]
    assert client.min_tick(SPY_C) == 0.01
    ib.min_ticks = [Decimal("0.05")]
    assert client.min_tick(SPY_C) == 0.01


def test_las_posiciones_de_opciones_o_futuros_no_son_del_bot(ib_client: tuple[IbAsyncClient, _FakeIB]) -> None:
    client, ib = ib_client
    ib._positions = [
        SimpleNamespace(
            account="DU1",
            contract=SimpleNamespace(secType=kind, symbol="SPY", currency="USD", exchange="SMART"),
            position=Decimal("2"),
            avgCost=Decimal("400"),
        )
        for kind in ("OPT", "STK", "FUT")
    ]
    assert [p.contract.key for p in client.positions("DU1")] == ["STK:SPY:USD"]


def test_el_precio_de_lo_que_se_tiene_sale_de_la_cartera(ib_client: tuple[IbAsyncClient, _FakeIB]) -> None:
    client, ib = ib_client
    held = SimpleNamespace(secType="STK", symbol="SPY", currency="USD", exchange="ARCA")
    ib._portfolio = [SimpleNamespace(contract=held, marketPrice=401.5)]
    assert (client.market_price(SPY_C), client.price_source(SPY_C)) == (401.5, "ibkr_cartera")
    ib._portfolio = [SimpleNamespace(contract=held, marketPrice=0.0)]  # IBKR aún no lo ha valorado
    ib.reqTickers = lambda *c: [  # type: ignore[attr-defined]
        SimpleNamespace(marketPrice=lambda: 402.0, close=None, marketDataType=1)
    ]
    assert (client.market_price(SPY_C), client.price_source(SPY_C)) == (402.0, "ibkr_vivo")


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
        cumQty=Decimal("9"),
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
    assert (rep.side, rep.shares, rep.cumulative, rep.price, rep.commission, rep.contract.key) == (
        OrderAction.BUY,
        5.0,
        9.0,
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


def _entry(status: str, message: str = "", code: int = 0) -> SimpleNamespace:
    return SimpleNamespace(status=status, message=message, errorCode=code)


@pytest.mark.parametrize(
    ("log", "status"),
    [
        ([_entry("Cancelled", "Error 201, reqId 43: Order rejected - reason:No permission", 201)], "rejected"),
        ([_entry("Cancelled", "Error 202, reqId 43: Order Canceled - reason:Size too small", 202)], "rejected"),
        # Alguien la cancela desde TWS: IBKR no da ningún motivo.
        ([_entry("Cancelled", "Error 202, reqId 43: Order Canceled - reason:, contract: Stock(1)", 202)], "cancelled"),
        # La cancela el bot: aunque IBKR ponga un motivo, es lo que se le pidió.
        (
            [_entry("PendingCancel"), _entry("Cancelled", "Error 202: Order Canceled - reason:by API", 202)],
            "cancelled",
        ),
        # Un aviso de antes (la orden esperaba a la apertura) no es un rechazo.
        ([_entry("ValidationError", "Warning 399: held until 09:30", 399), _entry("Cancelled")], "cancelled"),
    ],
)
def test_una_orden_que_ibkr_no_acepta_no_es_una_cancelada(
    ib_client: tuple[IbAsyncClient, _FakeIB], log: list[SimpleNamespace], status: str
) -> None:
    """ib_async deja las dos en «Cancelled»: un stop rechazado parecía cancelado y se mandaba otro sin esperar."""
    client, ib = ib_client
    ib._trades = [
        SimpleNamespace(
            order=SimpleNamespace(orderRef="aitrader-2", orderId=43),
            orderStatus=SimpleNamespace(status="Cancelled", filled=Decimal("0"), remaining=Decimal("5")),
            log=log,
        )
    ]
    (update,) = client.order_updates()
    assert update.status == OrderStatus(status) and "contract" not in update.message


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
