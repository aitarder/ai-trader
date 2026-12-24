"""Lo que se ejecuta en IBKR un día y el programa no ve hasta otro: ordenador apagado, o el Gateway caído toda la noche.

IB Gateway solo repite las ejecuciones desde medianoche. Un stop que saltaba con el ordenador apagado hasta el día
siguiente dejaba el motor PARADO (código 4, «descuadre de posiciones») aunque el stop había hecho justo su trabajo."""

from __future__ import annotations

import logging
from datetime import timedelta
from pathlib import Path

import pytest

from core.contracts import Direction, Instrument, StopKind
from execution.ibkr_broker import IbkrBroker, ReconciliationError
from execution.ibkr_client import BrokerConnectionError, ExecutionReport, OrderStatus
from execution.ledger import Ledger
from tests.helpers_execution import (
    AAPL,
    IGNORED,
    SPY,
    T0,
    FakeCosts,
    FakeIbkrClient,
    make_broker,
    make_settings,
    surface_account,
    verdict,
)

T1 = T0 + timedelta(minutes=5)
NEXT_DAY = T0 + timedelta(days=1)


def start(tmp: Path, client: FakeIbkrClient) -> IbkrBroker:
    """El programa recién abierto, con el libro que dejó la vez anterior."""
    settings = make_settings(tmp, protective_stops=True, ignore_symbols=IGNORED)
    broker = IbkrBroker(client, FakeCosts(), settings, initial_cash=10_000.0, sleep=lambda _: None)
    broker.configure(allocated_capital=10_000.0, kill_switch_active=False)
    return broker


def enter(
    broker: IbkrBroker,
    client: FakeIbkrClient,
    instrument: Instrument = SPY,
    direction: Direction = Direction.LONG,
    kind: StopKind = StopKind.FIXED,
) -> str:
    """Abre 10 a 100 con stop al 5 % y devuelve la referencia de su stop, ya vivo en IBKR."""
    broker.submit(verdict(instrument, direction, 10, stop_kind=kind), T0)
    client.execute(client.last_ref(), price=100.0)
    assert len(broker.fills(T1)) == 1
    broker.ack_fills()
    assert client.placed[-1].order_type in ("STP", "TRAIL")
    return client.last_ref()


def quantities(broker: IbkrBroker) -> dict[str, float]:
    return {p.instrument.symbol: p.quantity for p in broker.state(NEXT_DAY).positions}


# --- El stop salta con el ordenador apagado ---------------------------------------------------------------------------


def test_un_stop_que_salta_con_el_ordenador_apagado_no_deja_el_motor_parado(tmp_path: Path) -> None:
    client = surface_account()
    broker = start(tmp_path, client)
    stop = enter(broker, client)
    broker.disconnect()
    client.execute(stop, price=94.9)
    client.midnight()

    broker = start(tmp_path, client)
    broker.connect(NEXT_DAY)
    (fill,) = broker.fills(NEXT_DAY)
    assert (fill.instrument, fill.quantity, fill.filled_at) == (SPY, -10, NEXT_DAY)
    assert fill.price == pytest.approx(95.0)  # el nivel del stop: el precio de verdad IBKR ya no lo da
    assert fill.costs == pytest.approx(1.0 + 0.001 * 950)
    assert quantities(broker) == {} and broker.halted_reason is None
    assert client.last_ref() == stop  # no se manda nada más a IBKR


def test_se_dice_que_el_precio_es_estimado_una_sola_vez(tmp_path: Path) -> None:
    client = surface_account()
    broker = start(tmp_path, client)
    stop = enter(broker, client)
    broker.disconnect()
    client.execute(stop, price=94.9)
    client.midnight()
    broker = start(tmp_path, client)
    broker.connect(NEXT_DAY)
    ((instrument, note),) = broker.take_notes()
    assert instrument == SPY
    assert note.startswith("el stop saltó en IBKR sin el bot conectado") and "-10" in note and "95.00" in note
    assert broker.take_notes() == []
    assert any(note in line for line in Ledger.load(tmp_path / "ledger.json").audit)


def test_un_trailing_se_cuenta_al_nivel_que_ya_habia_alcanzado(tmp_path: Path) -> None:
    client = surface_account()
    broker = start(tmp_path, client)
    stop = enter(broker, client, kind=StopKind.TRAILING)
    client.prices["STK:SPY:USD"] = 120.0
    broker.state(T1)
    broker.disconnect()
    client.execute(stop, price=113.0)
    client.midnight()
    (fill,) = start(tmp_path, client).fills(NEXT_DAY)
    assert fill.price == pytest.approx(120 * 0.95)


def test_el_stop_de_un_corto_se_cuenta_como_compra(tmp_path: Path) -> None:
    client = surface_account()
    broker = start(tmp_path, client)
    stop = enter(broker, client, direction=Direction.SHORT)
    broker.disconnect()
    client.execute(stop, price=105.2)
    client.midnight()
    (fill,) = start(tmp_path, client).fills(NEXT_DAY)
    assert fill.quantity == 10 and fill.price == pytest.approx(105.0)


def test_de_un_stop_a_medio_ejecutar_solo_se_cuenta_lo_que_faltaba(tmp_path: Path) -> None:
    client = surface_account()
    broker = start(tmp_path, client)
    stop = enter(broker, client)
    client.execute(stop, quantity=4, price=94.9)
    assert [f.quantity for f in broker.fills(T1 + timedelta(minutes=5))] == [-4]
    broker.ack_fills()
    broker.disconnect()
    client.execute(stop, price=94.8)
    client.midnight()
    broker = start(tmp_path, client)
    assert [f.quantity for f in broker.fills(NEXT_DAY)] == [-6] and quantities(broker) == {}


def test_de_un_stop_que_sigue_vivo_se_cuenta_lo_que_ibkr_dice_que_lleva(tmp_path: Path) -> None:
    """Salta en el último minuto de la sesión: ejecuta una parte y el resto queda en cola para el día siguiente."""
    client = surface_account()
    broker = start(tmp_path, client)
    stop = enter(broker, client)
    broker.disconnect()
    first = client.execute(stop, quantity=4, price=94.9)
    client.midnight()
    broker = start(tmp_path, client)
    assert [f.quantity for f in broker.fills(NEXT_DAY)] == [-4]
    broker.ack_fills()
    assert quantities(broker) == {"SPY": 6}
    assert [(o.order_ref, o.remaining) for o in broker.protective_orders()] == [(stop, 6)]
    later = NEXT_DAY + timedelta(minutes=5)
    client.execute(stop, price=94.8, at=later)
    client.execs.append(first)  # el detalle de lo que ya se contó, si acaba llegando, no se cuenta otra vez
    assert [(f.quantity, f.price) for f in broker.fills(later)] == [(-6, 94.8)]
    assert broker.state(later).positions == () and broker.halted_reason is None


def test_un_cierre_a_trozos_en_dos_cortes_se_cuenta_entero(tmp_path: Path) -> None:
    client = surface_account()
    broker = start(tmp_path, client)
    enter(broker, client)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T1)
    close = client.last_ref()
    for part in (6, 4):
        broker.disconnect()
        client.execute(close, quantity=part, price=101.0)
        client.midnight()
        broker = start(tmp_path, client)
        assert [f.quantity for f in broker.fills(NEXT_DAY)] == [-part]
        broker.ack_fills()
    assert quantities(broker) == {} and broker.halted_reason is None


def test_una_salida_parcial_y_el_stop_de_lo_demas_se_cuentan_los_dos(tmp_path: Path) -> None:
    client = surface_account()
    broker = start(tmp_path, client)
    enter(broker, client)
    broker.submit_partial(verdict(SPY, Direction.FLAT, 4), T1)
    partial, stop = client.placed[-2:]
    assert (partial.order_type, partial.quantity, stop.order_type, stop.quantity) == ("MKT", 4, "STP", 6)
    broker.disconnect()
    client.execute(partial.order_ref, price=103.0)
    client.execute(stop.order_ref, price=94.9)
    client.midnight()
    client.prices["STK:SPY:USD"] = 104.0
    broker = start(tmp_path, client)
    assert sorted((f.quantity, f.price) for f in broker.fills(NEXT_DAY)) == [(-6, 95.0), (-4, 104.0)]
    assert quantities(broker) == {}


def test_entre_dos_que_lo_explican_cuenta_la_que_ibkr_dice_que_ejecuto(tmp_path: Path) -> None:
    """La parcial vendió 5 y el stop de las otras 5 nunca llegó a IBKR: se daba por saltado el stop, y a la parcial le
    faltaría su ejecución para siempre."""
    client = surface_account()
    broker = start(tmp_path, client)
    enter(broker, client)
    broker.submit_partial(verdict(SPY, Direction.FLAT, 5), T1)
    partial, stop = (r.order_ref for r in client.placed[-2:])
    client.execute(partial, price=103.0)
    client.execs.clear()  # llega el aviso de que está ejecutada y se corta antes de que llegue el detalle
    broker.fills(T1)
    broker.disconnect()
    del client.orders[stop]
    client.midnight()

    broker = start(tmp_path, client)
    broker.connect(NEXT_DAY)
    ((_, note),) = broker.take_notes()
    assert note.startswith("la orden se ejecutó") and "-5" in note
    assert quantities(broker) == {"SPY": 5} and [o.quantity for o in broker.protective_orders()] == [5]
    assert all(o.filled <= o.executed for o in broker._ledger.orders.values())


def test_apagarse_entre_el_aviso_de_que_salto_el_stop_y_su_ejecucion_no_lo_deja_parado(tmp_path: Path) -> None:
    """IBKR ya lo daba por ejecutado y aún no había movido la posición: como todo cuadraba, el stop quedaba descartado
    como causa y al día siguiente hacía falta una persona."""
    client = surface_account()
    broker = start(tmp_path, client)
    stop = enter(broker, client)
    before = dict(client.broker_positions)
    client.execute(stop, price=94.9)
    client.execs.clear()
    after, client.broker_positions = client.broker_positions, before
    broker.state(T1 + timedelta(minutes=5))
    broker.disconnect()
    client.broker_positions = after
    client.midnight()
    (fill,) = start(tmp_path, client).fills(NEXT_DAY)
    assert (fill.instrument, fill.quantity) == (SPY, -10)


def test_solo_se_cierra_la_que_se_vendio(tmp_path: Path) -> None:
    client = FakeIbkrClient()
    broker = start(tmp_path, client)
    stops = [enter(broker, client, instrument) for instrument in (SPY, AAPL)]
    broker.disconnect()
    client.execute(stops[0], price=94.9)
    client.midnight()
    broker = start(tmp_path, client)
    assert [f.instrument for f in broker.fills(NEXT_DAY)] == [SPY]
    assert quantities(broker) == {"AAPL": 10}
    assert [o.order_ref for o in broker.protective_orders()] == [stops[1]]  # el stop de AAPL, el mismo


def test_un_motor_que_ya_se_quedo_parado_por_esto_arranca(tmp_path: Path) -> None:
    """La versión anterior dejaba la orden como perdida en el libro y se paraba; con la nueva se arregla solo."""
    client = surface_account()
    broker = start(tmp_path, client)
    stop = enter(broker, client)
    broker.disconnect()
    client.execute(stop, price=94.9)
    client.midnight()
    ledger = Ledger.load(tmp_path / "ledger.json")
    ledger.orders[stop].status = OrderStatus.LOST
    ledger.save(tmp_path / "ledger.json")
    broker = start(tmp_path, client)
    assert [f.quantity for f in broker.fills(NEXT_DAY)] == [-10] and quantities(broker) == {}


# --- Otras órdenes ----------------------------------------------------------------------------------------------------


def test_una_entrada_que_se_ejecuto_con_el_ordenador_apagado_entra_en_el_libro_y_lleva_su_stop(tmp_path: Path) -> None:
    client = surface_account()
    broker = start(tmp_path, client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    entry = client.last_ref()
    broker.disconnect()
    client.execute(entry, price=101.0)
    client.midnight()
    broker = start(tmp_path, client)
    (fill,) = broker.fills(NEXT_DAY)
    assert (fill.quantity, fill.price) == (10, 101.0)  # el coste medio que da IBKR
    assert quantities(broker) == {"SPY": 10}
    stop = client.placed[-1]
    assert (stop.order_type, stop.quantity) == ("STP", 10) and stop.stop_price == pytest.approx(95.95)


def test_un_cierre_que_se_ejecuto_con_el_ordenador_apagado_se_cuenta_al_ultimo_precio(tmp_path: Path) -> None:
    client = surface_account()
    broker = start(tmp_path, client)
    enter(broker, client)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T1)
    close = client.placed[-1]
    assert (close.order_type, close.quantity) == ("MKT", 10)
    broker.disconnect()
    client.execute(close.order_ref, price=103.0)
    client.midnight()
    client.prices["STK:SPY:USD"] = 104.0
    broker = start(tmp_path, client)
    assert [(f.quantity, f.price) for f in broker.fills(NEXT_DAY)] == [(-10, 104.0)]
    ((_, note),) = broker.take_notes()
    assert note.startswith("la orden se ejecutó en IBKR sin el bot conectado")


# --- Si IBKR sí da las de otros días ----------------------------------------------------------------------------------


def test_si_ibkr_da_las_de_la_semana_se_usa_la_de_verdad(tmp_path: Path) -> None:
    client = surface_account(FakeIbkrClient(keeps_past=True))
    broker = start(tmp_path, client)
    stop = enter(broker, client)
    broker.disconnect()
    real = client.execute(stop, price=94.9, commission=0.35)
    client.midnight()
    broker = start(tmp_path, client)
    (fill,) = broker.fills(NEXT_DAY)
    assert (fill.quantity, fill.price, fill.costs, fill.filled_at) == (-10, 94.9, 0.35, real.time)
    assert broker.take_notes() == []


def test_si_la_de_verdad_llega_mas_tarde_no_se_cuenta_dos_veces(tmp_path: Path) -> None:
    client = surface_account()
    broker = start(tmp_path, client)
    stop = enter(broker, client)
    broker.disconnect()
    client.execute(stop, price=94.9)
    client.midnight()
    broker = start(tmp_path, client)
    assert len(broker.fills(NEXT_DAY)) == 1
    broker.ack_fills()
    client.execs = [*client.past]
    assert broker.fills(NEXT_DAY + timedelta(minutes=5)) == []
    assert quantities(broker) == {} and broker.halted_reason is None


def test_lo_que_viene_de_camino_al_deducirlo_no_se_cuenta_dos_veces(tmp_path: Path) -> None:
    """Un cierre a trozos: 5 ayer (IBKR ya no las cuenta) y 5 ahora mismo, con su detalle a punto de llegar. Faltan 10
    y se dan las 10 por ejecutadas; el detalle de las últimas llega un momento después."""
    client = surface_account()
    broker = start(tmp_path, client)
    enter(broker, client)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T1)
    close = client.last_ref()
    broker.disconnect()
    client.execute(close, quantity=5, price=101.0)
    client.midnight()
    client.execute(close, quantity=3, price=102.0, at=NEXT_DAY + timedelta(seconds=1))
    on_the_way, client.execs = client.execs, []
    broker = start(tmp_path, client)
    assert [f.quantity for f in broker.fills(NEXT_DAY)] == [-8]
    broker.ack_fills()
    client.execs = on_the_way
    client.execute(close, price=103.0, at=NEXT_DAY + timedelta(seconds=9))  # las 2 últimas sí son nuevas
    assert [(f.quantity, f.price) for f in broker.fills(NEXT_DAY + timedelta(minutes=5))] == [(-2, 103.0)]
    assert quantities(broker) == {} and broker.halted_reason is None


class RefusesPast(FakeIbkrClient):
    """Un Gateway que no contesta a la petición de ejecuciones de otros días, o que se cae al hacérsela."""

    error: Exception = TimeoutError()

    def request_past_executions(self, days: int) -> None:
        raise self.error


def test_si_ibkr_no_contesta_a_esa_peticion_se_sigue_adelante(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    client = surface_account(RefusesPast())
    broker = start(tmp_path, client)
    stop = enter(broker, client)
    broker.disconnect()
    client.execute(stop, price=94.9)
    client.midnight()
    with caplog.at_level(logging.WARNING):
        broker = start(tmp_path, client)
        assert len(broker.fills(NEXT_DAY)) == 1
    assert "IBKR no da las ejecuciones de otros días: TimeoutError" in caplog.text


def test_si_la_conexion_cae_justo_entonces_no_se_da_nada_por_vendido(tmp_path: Path) -> None:
    client = RefusesPast()
    surface_account(client)
    broker = start(tmp_path, client)
    stop = enter(broker, client)
    broker.disconnect()
    client.execute(stop, price=94.9)
    client.midnight()
    client.error = BrokerConnectionError("socket cerrado")
    with pytest.raises(BrokerConnectionError):
        start(tmp_path, client).connect(NEXT_DAY)
    assert list(Ledger.load(tmp_path / "ledger.json").positions) == ["STK:SPY:USD"]


# --- Lo que sigue necesitando a una persona ---------------------------------------------------------------------------


def test_una_posicion_cerrada_a_mano_con_su_stop_cancelado_la_mira_una_persona(tmp_path: Path) -> None:
    client = surface_account()
    broker = start(tmp_path, client)
    stop = enter(broker, client)
    broker.disconnect()
    client.finish(stop, OrderStatus.CANCELLED, "cancelada en TWS")
    client.manual_trade(broker._contract(SPY), -10, 101.0)
    with pytest.raises(ReconciliationError, match="libro 10 vs IBKR 0"):
        start(tmp_path, client).connect(T1 + timedelta(hours=1))


def test_una_diferencia_que_no_es_la_de_ninguna_orden_la_mira_una_persona(tmp_path: Path) -> None:
    client = surface_account()
    broker = start(tmp_path, client)
    enter(broker, client)
    broker.disconnect()
    client.manual_trade(broker._contract(SPY), -4, 101.0)  # queda más de lo que explicaría el stop
    client.orders.clear()
    with pytest.raises(ReconciliationError, match="libro 10 vs IBKR 6"):
        start(tmp_path, client).connect(NEXT_DAY)


def test_una_orden_que_no_llego_a_ibkr_no_explica_una_compra_a_mano_de_otro_dia(tmp_path: Path) -> None:
    """Se perdió al enviarla y sin ella todo cuadraba: no se ejecutó, y no puede ser la causa de lo que pase después."""
    client = surface_account()
    broker = start(tmp_path, client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    broker.disconnect()
    client.orders.clear()
    broker = start(tmp_path, client)
    broker.connect(T1)
    broker.disconnect()
    client.manual_trade(broker._contract(SPY), 10, 101.0)
    with pytest.raises(ReconciliationError, match="libro 0 vs IBKR 10"):
        start(tmp_path, client).connect(NEXT_DAY)


def test_con_la_cuenta_vacia_del_todo_no_se_da_nada_por_vendido(tmp_path: Path) -> None:
    """Ni posiciones ni órdenes: puede ser un Gateway que aún no ha cargado la cuenta. Dar por saltados todos los
    stops dejaría al bot sin saber lo que tiene."""
    client = FakeIbkrClient()
    broker = start(tmp_path, client)
    enter(broker, client)
    broker.disconnect()
    held, orders = dict(client.broker_positions), dict(client.orders)
    client.broker_positions.clear()
    client.orders.clear()
    with pytest.raises(ReconciliationError):
        start(tmp_path, client).connect(NEXT_DAY)
    client.broker_positions, client.orders = held, orders  # ya ha cargado
    broker = start(tmp_path, client)
    assert quantities(broker) == {"SPY": 10} and len(broker.protective_orders()) == 1


# --- Con el programa abierto ------------------------------------------------------------------------------------------


def test_el_gateway_caido_toda_la_noche_tampoco_para_las_entradas() -> None:
    broker, client = make_broker(surface_account(), protective_stops=True, ignore_symbols=IGNORED)
    stop = enter(broker, client)
    client.connected = False
    client.execute(stop, price=94.9)
    client.midnight()
    assert quantities(broker) == {} and broker.halted_reason is None
    broker.submit(verdict(AAPL, Direction.LONG, 1), NEXT_DAY)
    assert client.placed[-1].contract.symbol == "AAPL"


class DeafGateway(FakeIbkrClient):
    """Perdió su conexión con IBKR un rato: mueve la posición, pero no cuenta la ejecución hasta que se le vuelve a
    preguntar en otra conexión."""

    unheard: list[ExecutionReport]

    def connect(self, host: str, port: int, client_id: int, timeout: float) -> None:
        super().connect(host, port, client_id, timeout)
        self.execs += self.__dict__.pop("unheard", [])


def test_antes_de_parar_las_entradas_se_vuelve_a_preguntar_a_ibkr() -> None:
    """Solo una persona puede reanudar un sistema detenido por un descuadre: no se llega a eso por un aviso perdido."""
    client = DeafGateway()
    broker, _ = make_broker(client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    broker.state(T1)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T1)
    client.unheard = [client.execute(client.last_ref(), price=103.0)]
    client.execs.clear()
    for minutes in (5, 10, 15, 20):
        broker.state(T1 + timedelta(minutes=minutes))
    assert broker.halted_reason is None and broker.state(T1 + timedelta(minutes=25)).positions == ()
