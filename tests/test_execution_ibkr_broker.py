"""IbkrBroker con un cliente falso: órdenes, fills, comisiones, desconexiones, rechazos, reconciliación, reinicios."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Direction, Fill, Instrument, RiskDecision
from core.interfaces import Broker
from execution.ibkr_broker import IbkrBroker, ReconciliationError
from execution.ibkr_client import (
    BrokerConnectionError,
    BrokerError,
    BrokerPosition,
    ContractSpec,
    LiveTradingRefusedError,
    OrderAction,
    OrderStatus,
    SecType,
    UnsupportedInstrumentError,
)
from execution.ledger import Ledger
from tests.helpers_execution import (
    AAPL,
    ACCOUNT,
    BTC,
    SPY,
    T0,
    FakeCosts,
    FakeIbkrClient,
    make_broker,
    make_settings,
    verdict,
)

SPY_C = ContractSpec(SecType.STOCK, "SPY", "USD", "SMART")
BTC_C = ContractSpec(SecType.CRYPTO, "BTC", "USD", "PAXOS")
T1 = T0 + timedelta(minutes=5)


def buy_filled(
    broker: IbkrBroker, client: FakeIbkrClient, qty: float = 10, price: float = 100.0, commission: float = 1.0
) -> list[Fill]:
    broker.submit(verdict(SPY, Direction.LONG, qty), T0)
    client.execute(client.last_ref(), price=price, commission=commission)
    return broker.fills(T1)


def test_cumple_el_protocolo_broker() -> None:
    broker, _ = make_broker()
    as_protocol: Broker = broker
    assert as_protocol is broker


# --- Seguridad: solo paper ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("port", [7496, 4001])
def test_rechaza_puertos_de_dinero_real(port: int) -> None:
    with pytest.raises(ValueError, match="REAL"):
        make_settings(port=port)


def test_rechaza_cuenta_real_y_desconecta() -> None:
    broker, client = make_broker(FakeIbkrClient(accounts=["U7654321"]))
    with pytest.raises(LiveTradingRefusedError):
        broker.connect(T0)
    assert not client.connected
    assert client.placed == []


def test_varias_cuentas_exigen_ibkr_account() -> None:
    broker, _ = make_broker(FakeIbkrClient(accounts=["DU1", "DU2"]))
    with pytest.raises(BrokerError, match="IBKR_ACCOUNT"):
        broker.connect(T0)
    broker2, _ = make_broker(FakeIbkrClient(accounts=["DU1", "DU2"]), account="DU2")
    broker2.connect(T0)
    assert broker2.account == "DU2"


def test_cuenta_pedida_no_gestionada() -> None:
    broker, _ = make_broker(account="DU999")
    with pytest.raises(BrokerError, match="no gestiona"):
        broker.connect(T0)


def test_libro_de_otra_cuenta_no_se_mezcla(tmp_path: Path) -> None:
    broker, _ = make_broker(tmp=tmp_path)
    broker.connect(T0)
    other, _ = make_broker(FakeIbkrClient(accounts=["DU7777777"]), tmp=tmp_path)
    with pytest.raises(BrokerError, match="el libro es de la cuenta"):
        other.connect(T0)


# --- Conexión y reconexión ---------------------------------------------------------------------------------------


def test_reintenta_con_espera_creciente() -> None:
    sleeps: list[float] = []
    broker, client = make_broker(FakeIbkrClient(connect_failures=2), sleeps=sleeps)
    broker.connect(T0)
    assert client.connect_calls == 3
    assert sleeps == [2.0, 4.0]


def test_sin_conexion_lanza_error_claro() -> None:
    broker, client = make_broker(FakeIbkrClient(connect_failures=10))
    with pytest.raises(BrokerConnectionError, match="7497"):
        broker.state(T0)
    assert client.connect_calls == 3


def test_reconecta_solo_y_recupera_ejecuciones_ocurridas_sin_conexion() -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    ref = client.last_ref()
    client.connected = False  # se cae TWS
    client.connected = True  # (la ejecución ocurre en IBKR mientras no escuchamos)
    client.execute(ref, price=101.0)
    client.connected = False
    fills = broker.fills(T1)  # reconecta sola y la recupera
    assert [(f.quantity, f.price) for f in fills] == [(10, 101.0)]
    assert client.connect_calls == 2


def test_si_no_puede_reconectar_no_pierde_nada() -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    client.connected = False
    client.connect_failures = 3
    with pytest.raises(BrokerConnectionError):
        broker.fills(T1)
    fills = broker.fills(T1)  # vuelve TWS
    assert len(fills) == 1


# --- submit ------------------------------------------------------------------------------------------------------


def test_block_no_hace_nada_ni_conecta() -> None:
    broker, client = make_broker()
    broker.submit(verdict(decision=RiskDecision.BLOCK), T0)
    assert client.connect_calls == 0
    assert client.placed == []


@pytest.mark.parametrize("decision", [RiskDecision.APPROVE, RiskDecision.REDUCE])
def test_long_envia_compra_a_mercado(decision: RiskDecision) -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 7, decision), T0)
    (req,) = client.placed
    assert (req.action, req.quantity, req.order_type, req.tif) == (OrderAction.BUY, 7, "MKT", "DAY")
    assert req.account == ACCOUNT
    assert req.order_ref == f"aitrader-{broker._ledger.ledger_id}-1"
    assert req.contract == SPY_C


def test_short_envia_venta() -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.SHORT, 5), T0)
    assert client.placed[-1].action is OrderAction.SELL


def test_flat_cierra_lo_que_hay_en_el_libro(caplog: pytest.LogCaptureFixture) -> None:
    broker, client = make_broker()
    buy_filled(broker, client, qty=10)
    with caplog.at_level(logging.WARNING):
        broker.submit(verdict(SPY, Direction.FLAT, 8), T1)  # el riesgo pensaba 8: manda el libro
    req = client.placed[-1]
    assert (req.action, req.quantity) == (OrderAction.SELL, 10)
    assert "se cierra lo del libro" in caplog.text


def test_flat_de_un_corto_compra() -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.SHORT, 4), T0)
    client.execute(client.last_ref(), price=100.0)
    broker.fills(T1)
    broker.submit(verdict(SPY, Direction.FLAT, 4), T1)
    assert (client.placed[-1].action, client.placed[-1].quantity) == (OrderAction.BUY, 4)


def test_flat_sin_posicion_no_envia_nada() -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.FLAT, 1), T0)
    assert client.placed == []


def test_no_duplica_si_ya_hay_orden_viva(caplog: pytest.LogCaptureFixture) -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    with caplog.at_level(logging.WARNING):
        broker.submit(verdict(SPY, Direction.LONG, 10), T0)
        broker.submit(verdict(SPY, Direction.SHORT, 10), T0)
    assert len(client.placed) == 1
    assert "orden viva" in caplog.text
    broker.submit(verdict(AAPL, Direction.LONG, 3), T0)  # otro activo sí
    assert len(client.placed) == 2


def test_flat_anula_la_entrada_viva_y_cierra_lo_ejecutado() -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, _ = make_broker(client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    entry = client.last_ref()
    client.execute(entry, quantity=4, price=100.0)  # ejecución parcial
    broker.submit(verdict(SPY, Direction.FLAT, 0), T1)
    assert client.cancel_requests == [entry]
    assert len(client.placed) == 1  # aún no: IBKR no ha confirmado la cancelación
    broker.state(T1)
    broker.fills(T1)
    assert len(client.placed) == 1
    client.finish(entry, OrderStatus.CANCELLED)
    broker.fills(T1)
    close = client.placed[-1]
    assert (close.action, close.quantity) == (OrderAction.SELL, 4)
    assert len(client.cancel_requests) == 1  # la cancelación se pide una sola vez


def test_flat_cuando_la_entrada_ya_se_ejecuto_entera() -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, _ = make_broker(client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    entry = client.last_ref()
    broker.submit(verdict(SPY, Direction.FLAT, 0), T1)
    client.execute(entry, price=100.0)  # se ejecuta antes de que llegue la cancelación
    broker.fills(T1)
    assert (client.placed[-1].action, client.placed[-1].quantity) == (OrderAction.SELL, 10)


def test_flat_sin_posicion_tras_anular_no_envia_nada() -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    broker.submit(verdict(SPY, Direction.FLAT, 0), T1)
    broker.fills(T1)
    assert len(client.placed) == 1
    assert broker.open_orders() == []


def test_segundo_flat_se_ignora() -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, _ = make_broker(client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    broker.submit(verdict(SPY, Direction.FLAT, 0), T1)
    broker.submit(verdict(SPY, Direction.FLAT, 0), T1)
    broker.submit(verdict(SPY, Direction.LONG, 5), T1)  # tampoco una entrada con cierre pendiente
    assert len(client.cancel_requests) == 1 and len(client.placed) == 1
    # y con la orden de cierre ya viva, otro FLAT tampoco duplica
    client.finish(client.placed[0].order_ref, OrderStatus.CANCELLED)
    client.execute(client.placed[0].order_ref, quantity=2, price=100.0)
    broker.fills(T1)
    n = len(client.placed)
    broker.submit(verdict(SPY, Direction.FLAT, 0), T1)
    assert len(client.placed) == n


def test_kill_switch_anula_entradas_vivas_y_respeta_cierres() -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, _ = make_broker(client)
    buy_filled(broker, client)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T1)
    exit_ref = client.last_ref()
    broker.submit(verdict(AAPL, Direction.LONG, 3), T1)
    entry_ref = client.last_ref()
    broker.configure(allocated_capital=10_000, kill_switch_active=True)
    assert client.cancel_requests == [entry_ref]
    assert exit_ref not in client.cancel_requests


def test_kill_switch_sin_conexion_anula_al_reconectar() -> None:
    broker, client = make_broker()
    broker.submit(verdict(AAPL, Direction.LONG, 3), T0)
    client.connected = False
    broker.configure(allocated_capital=10_000, kill_switch_active=True)
    broker.state(T1)
    assert client.cancel_requests == [client.last_ref()]
    broker.state(T1)  # IBKR confirma la cancelación de forma asíncrona
    assert broker.open_orders() == []


def test_cierre_pendiente_sobrevive_a_un_reinicio(tmp_path: Path) -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, _ = make_broker(client, tmp=tmp_path)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    entry = client.last_ref()
    client.execute(entry, quantity=6, price=100.0)
    broker.submit(verdict(SPY, Direction.FLAT, 0), T1)
    client.finish(entry, OrderStatus.CANCELLED)
    reborn = IbkrBroker(client, FakeCosts(), make_settings(tmp_path))
    reborn.configure(allocated_capital=10_000, kill_switch_active=False)
    reborn.fills(T1)
    assert (client.placed[-1].action, client.placed[-1].quantity) == (OrderAction.SELL, 6)


def test_no_abre_en_contra_de_una_posicion() -> None:
    broker, client = make_broker()
    buy_filled(broker, client)
    broker.submit(verdict(SPY, Direction.SHORT, 10), T1)
    assert len(client.placed) == 1


def test_kill_switch_bloquea_entradas_pero_deja_cerrar() -> None:
    broker, client = make_broker()
    buy_filled(broker, client)
    broker.configure(allocated_capital=10_000, kill_switch_active=True)
    broker.submit(verdict(AAPL, Direction.LONG, 1), T1)
    assert len(client.placed) == 1
    broker.submit(verdict(SPY, Direction.FLAT, 10), T1)
    assert client.placed[-1].action is OrderAction.SELL
    assert broker.state(T1).kill_switch_active


def test_acciones_con_decimales_es_un_error() -> None:
    broker, _ = make_broker()
    with pytest.raises(ValueError, match="enteras"):
        broker.submit(verdict(SPY, Direction.LONG, 2.5), T0)


@pytest.mark.parametrize(
    "instrument",
    [
        Instrument("^GSPC", AssetClass.INDEX),
        Instrument("ES", AssetClass.FUTURE),
        Instrument("EUR/USD", AssetClass.FOREX),
        Instrument("BTC/USDT", AssetClass.CRYPTO, "USDT"),
        Instrument("SAP", AssetClass.STOCK, "EUR"),
    ],
)
def test_activos_no_soportados(instrument: Instrument) -> None:
    broker, client = make_broker()
    with pytest.raises(UnsupportedInstrumentError):
        broker.submit(verdict(instrument, Direction.LONG, 1), T0)
    assert client.placed == []


def test_cripto_va_como_limite_ioc_marcable() -> None:
    client = FakeIbkrClient(prices={BTC_C.key: 50_000.0}, ticks={BTC_C.key: 0.25})
    broker, _ = make_broker(client)
    broker.submit(verdict(BTC, Direction.LONG, 0.0123), T0)
    buy = client.placed[-1]
    assert (buy.order_type, buy.tif, buy.quantity) == ("LMT", "IOC", 0.0123)
    assert buy.limit_price == 50_500.0  # +1 %, múltiplo del tick
    client.execute(buy.order_ref, price=50_010.0)
    broker.fills(T1)
    client.prices[BTC_C.key] = 50_000.1
    broker.submit(verdict(BTC, Direction.FLAT, 0.0123), T1)
    sell = client.placed[-1]
    assert sell.action is OrderAction.SELL and sell.quantity == pytest.approx(0.0123)
    assert sell.limit_price == 49_500.0  # −1 %, redondeado hacia abajo al tick


def test_cripto_sin_precio_no_envia() -> None:
    broker, client = make_broker()
    with pytest.raises(BrokerError, match="sin precio"):
        broker.submit(verdict(BTC, Direction.LONG, 0.01), T0)
    assert client.placed == []


def test_orden_rechazada_al_enviar() -> None:
    client = FakeIbkrClient(place_error=ValueError("contrato ambiguo"))
    broker, _ = make_broker(client)
    with pytest.raises(BrokerError, match="no aceptó"):
        broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    assert broker.open_orders() == []
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)  # se puede volver a intentar
    assert len(client.placed) == 1


def test_conexion_cae_al_enviar_y_la_orden_si_llego() -> None:
    client = FakeIbkrClient(drop_on_place=True)
    broker, _ = make_broker(client)
    with pytest.raises(BrokerConnectionError):
        broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    ref = client.last_ref()
    client.connected = True
    client.execute(ref, price=100.0)
    client.connected = False
    fills = broker.fills(T1)
    assert [f.quantity for f in fills] == [10]
    broker.submit(verdict(SPY, Direction.LONG, 10), T1)  # ya no está viva: no hay duplicado fantasma
    assert len(client.placed) == 2


def test_orden_que_ibkr_no_conoce_tras_reconectar_queda_perdida() -> None:
    client = FakeIbkrClient(drop_on_place=True, forget_orders_on_reconnect=True)
    broker, _ = make_broker(client)
    with pytest.raises(BrokerConnectionError):
        broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    broker.state(T1)
    assert broker.open_orders() == []
    assert broker.fills(T1) == []


# --- fills y comisiones -------------------------------------------------------------------------------------------


def test_fill_con_precio_y_comision_reales() -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    at = T0 + timedelta(minutes=2)
    client.execute(client.last_ref(), price=100.37, commission=1.05, at=at)
    (fill,) = broker.fills(T1)
    assert fill == Fill(SPY, at, 10, 100.37, 1.05)
    assert broker.fills(T1) == []  # nunca dos veces


def test_venta_es_cantidad_negativa() -> None:
    broker, client = make_broker()
    buy_filled(broker, client)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T1)
    client.execute(client.last_ref(), price=105.0)
    (fill,) = broker.fills(T1)
    assert fill.quantity == -10


def test_ejecuciones_repetidas_por_ibkr_no_se_cuentan_dos_veces() -> None:
    broker, client = make_broker()
    buy_filled(broker, client, price=100.0, commission=1.0)
    client.execs = client.execs * 3  # IBKR las reenvía tras reconectar / reqExecutions
    client.connected = False
    assert broker.fills(T1) == []
    state = broker.state(T1)
    assert state.positions[0].quantity == 10
    assert state.cash == pytest.approx(10_000 - 1_000 - 1.0)


def test_ejecuciones_parciales_y_cancelacion_del_resto() -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    ref = client.last_ref()
    client.execute(ref, quantity=4, price=100.0)
    client.execute(ref, quantity=3, price=100.5)
    client.finish(ref, OrderStatus.CANCELLED, "cancelada al cierre")
    fills = broker.fills(T1)
    assert [(f.quantity, f.price) for f in fills] == [(4, 100.0), (3, 100.5)]
    assert broker.open_orders() == []
    state = broker.state(T1)
    assert state.positions[0].quantity == 7
    assert state.positions[0].avg_price == pytest.approx((4 * 100 + 3 * 100.5) / 7)


def test_orden_rechazada_por_ibkr(caplog: pytest.LogCaptureFixture) -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.finish(client.last_ref(), OrderStatus.REJECTED, "fondos insuficientes")
    with caplog.at_level(logging.WARNING):
        assert broker.fills(T1) == []
    assert "fondos insuficientes" in caplog.text
    assert broker.open_orders() == []
    broker.submit(verdict(SPY, Direction.LONG, 5), T1)
    assert len(client.placed) == 2


def test_comision_que_llega_tarde_retiene_el_fill() -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    report = client.execute(client.last_ref(), price=100.0, commission=None, at=T1)
    assert broker.fills(T1) == []
    assert broker.state(T1).positions[0].quantity == 10  # la posición ya cuenta
    client.set_commission(report.exec_id, 1.3)
    (fill,) = broker.fills(T1)
    assert fill.costs == 1.3


def test_sin_comision_tras_el_plazo_usa_el_estimador() -> None:
    costs = FakeCosts()
    broker, client = make_broker(costs=costs)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0, commission=None, at=T0)
    assert broker.fills(T0 + timedelta(seconds=59)) == []
    (fill,) = broker.fills(T0 + timedelta(seconds=60))
    assert fill.costs == pytest.approx(1.0 + 0.001 * 10 * 100)
    assert costs.calls == [(SPY, 10, 100.0)]


def test_comision_sin_valor_de_ibkr_se_ignora() -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), commission=1.7976931348623157e308, at=T1)
    assert broker.fills(T1) == []


def test_devolucion_de_comision() -> None:
    broker, client = make_broker()
    fills = buy_filled(broker, client, price=100.0, commission=-0.2)
    assert fills[0].costs == 0.0
    assert broker.state(T1).cash == pytest.approx(10_000 - 1_000 + 0.2)


def test_comision_en_otra_divisa_usa_el_estimador() -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0, commission=0.9, commission_currency="EUR")
    (fill,) = broker.fills(T1)
    assert fill.costs == pytest.approx(2.0)


def test_correccion_de_ejecucion_detiene_el_sistema() -> None:
    broker, client = make_broker()
    buy_filled(broker, client)
    original = client.execs[0]
    client.execs.append(replace(original, exec_id=original.exec_id[:-2] + "02"))
    broker.fills(T1)
    assert broker.halted_reason is not None and "corrigió" in broker.halted_reason
    assert broker.state(T1).kill_switch_active


def test_ejecuciones_ajenas_no_son_fills() -> None:
    broker, client = make_broker()
    buy_filled(broker, client)
    foreign = replace(client.execs[0], exec_id="x.1", order_ref="")
    other_acct = replace(client.execs[0], exec_id="y.1", account="DU9")
    client.execs += [foreign, other_acct]
    assert broker.fills(T1) == []


# --- state ---------------------------------------------------------------------------------------------------------


def test_estado_inicial() -> None:
    broker, _ = make_broker(cash=25_000)
    broker.configure(allocated_capital=5_000, kill_switch_active=False)
    s = broker.state(T0)
    assert (s.allocated_capital, s.cash, s.equity, s.peak_equity, s.day_start_equity) == (
        5_000,
        25_000,
        25_000,
        25_000,
        25_000,
    )
    assert s.positions == () and not s.kill_switch_active


def test_configure_no_mueve_el_cash() -> None:
    broker, _ = make_broker()
    broker.configure(allocated_capital=50_000, kill_switch_active=False)
    s = broker.state(T0)
    assert (s.allocated_capital, s.cash) == (50_000, 10_000)


def test_configure_valida_capital() -> None:
    broker, _ = make_broker(configure=False)
    with pytest.raises(RuntimeError, match="configure"):
        broker.state(T0)
    with pytest.raises(ValueError):
        broker.configure(allocated_capital=0, kill_switch_active=False)
    with pytest.raises(ValueError):
        broker.configure(allocated_capital=float("nan"), kill_switch_active=False)


def test_fechas_sin_zona_horaria() -> None:
    broker, _ = make_broker()
    with pytest.raises(ValueError, match="UTC"):
        broker.state(T0.replace(tzinfo=None))


def test_equity_pico_e_inicio_de_dia() -> None:
    broker, client = make_broker()
    buy_filled(broker, client, qty=10, price=100.0, commission=1.0)
    client.prices[SPY_C.key] = 110.0
    s1 = broker.state(T1)
    assert s1.cash == pytest.approx(8_999.0)
    assert s1.positions[0].last_price == 110.0
    assert s1.equity == pytest.approx(10_099.0)
    assert s1.peak_equity == pytest.approx(10_099.0)
    assert s1.day_start_equity == pytest.approx(10_099.0)  # primer state del libro: no hay día anterior
    client.prices[SPY_C.key] = 90.0
    s2 = broker.state(T1 + timedelta(hours=1))
    assert s2.equity == pytest.approx(9_899.0)
    assert s2.peak_equity == pytest.approx(10_099.0)
    assert s2.day_start_equity == pytest.approx(10_099.0)
    assert s2.drawdown == pytest.approx(1 - 9_899 / 10_099)
    s3 = broker.state(T1 + timedelta(days=1))  # nuevo día UTC
    assert s3.day_start_equity == pytest.approx(9_899.0)


def test_inicio_de_dia_es_el_ultimo_state_del_dia_anterior() -> None:
    """Con un solo state por día, la caída nocturna debe contar como pérdida del día nuevo."""
    broker, client = make_broker()
    buy_filled(broker, client, qty=10, price=100.0, commission=1.0)
    client.prices[SPY_C.key] = 110.0
    s1 = broker.state(T1)
    client.prices[SPY_C.key] = 80.0
    s2 = broker.state(T1 + timedelta(days=1))
    assert s2.day_start_equity == pytest.approx(s1.equity)
    assert s2.daily_loss == pytest.approx(300.0 / s2.allocated_capital)


def test_tras_una_parada_larga_la_base_del_dia_es_la_equity_actual() -> None:
    broker, client = make_broker()
    buy_filled(broker, client, qty=10, price=100.0, commission=1.0)
    client.prices[SPY_C.key] = 110.0
    broker.state(T1)
    client.prices[SPY_C.key] = 80.0
    s2 = broker.state(T1 + timedelta(days=21))  # tres semanas apagado
    assert s2.day_start_equity == pytest.approx(s2.equity)
    assert s2.daily_loss == 0.0


def test_el_libro_guarda_la_ultima_equity() -> None:
    from execution.ledger import Ledger

    ledger = Ledger(last_equity=123.5)
    assert Ledger.from_dict(ledger.to_dict()).last_equity == 123.5
    old = ledger.to_dict()
    del old["last_equity"]  # libro guardado por una versión anterior
    assert Ledger.from_dict(old).last_equity is None


def test_sin_precio_de_ibkr_usa_el_ultimo_conocido() -> None:
    broker, client = make_broker()
    buy_filled(broker, client, price=100.0)
    assert broker.state(T1).positions[0].last_price == 100.0
    client.prices[SPY_C.key] = float("nan")
    assert broker.state(T1).positions[0].last_price == 100.0


def test_ciclo_completo_cash_cuadra() -> None:
    broker, client = make_broker()
    buy_filled(broker, client, qty=10, price=100.0, commission=1.0)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T1)
    client.execute(client.last_ref(), price=110.0, commission=1.0)
    broker.fills(T1)
    s = broker.state(T1)
    assert s.positions == ()
    assert s.cash == pytest.approx(10_000 + 100 - 2)
    assert s.equity == s.cash


# --- Reconciliación -------------------------------------------------------------------------------------------------


def test_descuadre_al_arrancar_no_deja_operar() -> None:
    client = FakeIbkrClient()
    client.manual_trade(SPY_C, 5, 400.0)
    broker, _ = make_broker(client)
    with pytest.raises(ReconciliationError) as err:
        broker.connect(T0)
    (m,) = err.value.report.mismatches
    assert (m.key, m.ledger_quantity, m.broker_quantity) == (SPY_C.key, 0, 5)
    with pytest.raises(ReconciliationError):  # sigue sin dejar operar
        broker.submit(verdict(AAPL, Direction.LONG, 1), T0)
    assert client.placed == []


def test_una_persona_adopta_las_posiciones_de_ibkr(tmp_path: Path) -> None:
    client = FakeIbkrClient()
    client.manual_trade(SPY_C, 5, 400.0)
    broker, _ = make_broker(client, tmp=tmp_path)
    with pytest.raises(ValueError):
        broker.adopt_broker_positions(T0, " ")
    report = broker.adopt_broker_positions(T0, "posición de prueba abierta a mano")
    assert not report.ok
    s = broker.state(T0)
    assert s.positions[0].quantity == 5
    assert s.cash == pytest.approx(10_000 - 5 * 400)
    assert s.equity == pytest.approx(10_000)
    ledger = Ledger.load(tmp_path / "ledger.json")
    assert any("posición de prueba" in a for a in ledger.audit)
    broker.submit(verdict(AAPL, Direction.LONG, 1), T0)
    assert len(client.placed) == 1


def test_politica_adopt_al_arrancar() -> None:
    client = FakeIbkrClient()
    client.manual_trade(SPY_C, 5, 400.0)
    broker, _ = make_broker(client, on_startup_mismatch="adopt")
    broker.connect(T0)
    assert broker.state(T0).positions[0].quantity == 5


def test_posicion_del_libro_que_ibkr_no_tiene() -> None:
    broker, client = make_broker()
    buy_filled(broker, client)
    client.broker_positions.clear()  # alguien la cerró a mano en TWS
    broker.state(T1)
    broker.state(T1)  # el motor pide el estado varias veces en el mismo paso
    assert broker.halted_reason is None  # puede ser una carrera: tiene que durar
    s = broker.state(T1 + timedelta(minutes=5))
    assert broker.halted_reason is not None
    assert s.kill_switch_active
    broker.submit(verdict(AAPL, Direction.LONG, 1), T1)
    assert len(client.placed) == 1  # no abre nada nuevo


def test_descuadre_transitorio_no_detiene() -> None:
    broker, client = make_broker()
    buy_filled(broker, client)
    client.manual_trade(SPY_C, 1, 100.0)
    broker.state(T1)
    client.manual_trade(SPY_C, -1, 100.0)
    broker.state(T1)
    broker.state(T1)
    assert broker.halted_reason is None


def test_no_reconcilia_con_ordenes_vivas() -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.manual_trade(SPY_C, 10, 100.0)  # IBKR ya movió la posición, la ejecución aún no llegó
    broker.state(T1)
    broker.state(T1)
    assert broker.halted_reason is None


def test_descuadre_tras_reconectar_detiene_sin_lanzar() -> None:
    broker, client = make_broker()
    buy_filled(broker, client)
    client.connected = False
    client.manual_trade(SPY_C, 3, 100.0)
    s = broker.state(T1)
    assert broker.halted_reason is not None and "tras reconectar" in broker.halted_reason
    assert s.kill_switch_active
    broker.submit(verdict(SPY, Direction.FLAT, 13), T1)  # cerrar sí se puede
    assert client.placed[-1].quantity == 10


def test_reconcile_publico_no_cambia_nada() -> None:
    broker, client = make_broker()
    buy_filled(broker, client)
    assert broker.reconcile(T1).ok
    client.manual_trade(SPY_C, 2, 100.0)
    report = broker.reconcile(T1)
    assert not report.ok and "libro 10 vs IBKR 12" in report.describe()
    assert broker.halted_reason is None


def test_posiciones_de_otra_cuenta_no_cuentan() -> None:
    client = FakeIbkrClient()
    client.broker_positions["x"] = BrokerPosition("DU0000001", SPY_C, 50, 400.0)
    broker, _ = make_broker(client)
    broker.connect(T0)
    assert broker.state(T0).positions == ()


# --- Reinicios -------------------------------------------------------------------------------------------------------


def test_reinicio_conserva_libro_y_no_duplica(tmp_path: Path) -> None:
    broker, client = make_broker(tmp=tmp_path)
    buy_filled(broker, client, qty=10, price=100.0, commission=1.0)
    broker.submit(verdict(AAPL, Direction.LONG, 2), T1)
    ref = client.last_ref()
    client.execute(ref, price=200.0, commission=1.0)  # ejecutada pero sin entregar al motor
    broker.ack_fills()  # el motor ya apuntó la compra de SPY
    broker.disconnect()

    reborn = IbkrBroker(client, FakeCosts(), make_settings(tmp_path), initial_cash=999.0)
    reborn.configure(allocated_capital=10_000, kill_switch_active=False)
    fills = reborn.fills(T1)
    assert [(f.instrument, f.quantity) for f in fills] == [(AAPL, 2)]  # la de AAPL, una sola vez
    s = reborn.state(T1)
    assert s.cash == pytest.approx(10_000 - 1_000 - 1 - 400 - 1)  # no se reinicia a 999
    assert sorted(p.instrument.symbol for p in s.positions) == ["AAPL", "SPY"]
    reborn.submit(verdict(SPY, Direction.LONG, 1), T1)
    assert client.placed[-1].order_ref == f"aitrader-{broker._ledger.ledger_id}-3"  # mismo libro, la secuencia sigue


def test_reinicio_con_fills_sin_entregar(tmp_path: Path) -> None:
    broker, client = make_broker(tmp=tmp_path)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    broker.state(T1)  # procesa la ejecución pero el motor no llama a fills
    reborn = IbkrBroker(client, FakeCosts(), make_settings(tmp_path))
    assert [f.quantity for f in reborn.fills(T1)] == [10]


def test_orden_en_vuelo_al_caer_el_proceso(tmp_path: Path) -> None:
    client = FakeIbkrClient(drop_on_place=True)
    broker, _ = make_broker(client, tmp=tmp_path)
    with pytest.raises(BrokerConnectionError):
        broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.connected = True
    client.execute(client.last_ref(), price=100.0)
    client.connected = False
    reborn = IbkrBroker(client, FakeCosts(), make_settings(tmp_path))
    assert [f.quantity for f in reborn.fills(T1)] == [10]


def test_la_detencion_sobrevive_a_un_reinicio(tmp_path: Path) -> None:
    broker, client = make_broker(tmp=tmp_path)
    buy_filled(broker, client)
    original = client.execs[0]
    client.execs.append(replace(original, exec_id=original.exec_id[:-2] + "02"))
    broker.fills(T1)
    assert broker.halted_reason is not None
    reborn = IbkrBroker(client, FakeCosts(), make_settings(tmp_path))
    reborn.configure(allocated_capital=10_000, kill_switch_active=False)
    assert reborn.state(T1).kill_switch_active
    reborn.submit(verdict(AAPL, Direction.LONG, 1), T1)
    assert len(client.placed) == 1
    reborn.adopt_broker_positions(T1, "revisado: la corrección no cambia la cantidad")
    assert not reborn.state(T1).kill_switch_active


def test_cash_inicial_invalido() -> None:
    with pytest.raises(ValueError, match="cash inicial"):
        make_broker(cash=0)


def test_ejecucion_invalida_se_ignora(caplog: pytest.LogCaptureFixture) -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    client.execs[0] = replace(client.execs[0], price=0.0)
    with caplog.at_level(logging.ERROR):
        assert broker.fills(T1) == []
    assert "inválida" in caplog.text


def test_cancelacion_que_ibkr_rechaza_no_rompe(caplog: pytest.LogCaptureFixture) -> None:
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    entry = client.last_ref()
    client.orders[entry].status = OrderStatus.FILLED  # IBKR ya la ejecutó, aún no lo sabemos
    with caplog.at_level(logging.WARNING):
        broker.configure(allocated_capital=10_000, kill_switch_active=True)
    assert "no se pudo cancelar" in caplog.text


def test_ejecucion_nuestra_sin_orden_en_el_libro() -> None:
    """Libro perdido o borrado: una ejecución con nuestro prefijo que no es de este libro NO se cuenta (inventaría
    cash); la posición que deja la detecta la reconciliación y una persona decide."""
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    ref = client.last_ref()
    client.execute(ref, price=100.0)
    broker._ledger.orders.clear()
    assert broker.fills(T1) == []
    report = broker.reconcile(T1)
    assert [(m.ledger_quantity, m.broker_quantity) for m in report.mismatches] == [(0.0, 10.0)]


NVDA_C = ContractSpec(SecType.STOCK, "NVDA", "USD", "SMART")


def test_posiciones_ajenas_ignoradas_no_entran_en_el_libro_ni_en_el_capital() -> None:
    client = FakeIbkrClient()
    client.manual_trade(NVDA_C, 1000, 180.0)  # ya estaban en la paper antes del sistema
    broker, _ = make_broker(client, ignore_symbols=frozenset({"NVDA"}))
    broker.connect(T0)
    s = broker.state(T0)
    assert s.positions == () and s.cash == 10_000.0 and s.equity == 10_000.0
    buy_filled(broker, client)  # el sistema opera lo suyo con normalidad
    assert [p.instrument.symbol for p in broker.state(T1).positions] == ["SPY"]
    assert broker.halted_reason is None


def test_sin_ignorar_una_posicion_ajena_para_el_arranque() -> None:
    client = FakeIbkrClient()
    client.manual_trade(NVDA_C, 1000, 180.0)
    broker, _ = make_broker(client)
    with pytest.raises(ReconciliationError, match="NVDA"):
        broker.connect(T0)


def test_no_se_puede_ignorar_un_activo_del_universo() -> None:
    with pytest.raises(ValueError, match="universo"):
        make_broker(universe=[SPY], ignore_symbols=frozenset({"SPY"}))


def test_adoptar_descuenta_el_coste_del_cash_del_sistema() -> None:
    client = FakeIbkrClient()
    client.manual_trade(NVDA_C, 10, 180.0)
    broker, _ = make_broker(client, on_startup_mismatch="adopt")
    broker.connect(T0)
    s = broker.state(T0)
    assert s.cash == pytest.approx(10_000.0 - 1_800.0)
    assert s.positions[0].quantity == 10
