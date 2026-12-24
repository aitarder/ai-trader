"""Revisión del 24-12: carreras con IBKR (cancelaciones, stops a medio ejecutar, avisos que llegan en otro orden).

Cada test reproduce un fallo que dejaba la posición sin stop, con dos stops, o vendía de más."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import Direction, StopKind
from execution.ibkr_broker import IbkrBroker, ReconciliationError
from execution.ibkr_client import (
    BrokerConnectionError,
    BrokerError,
    ExecutionReport,
    OrderAction,
    OrderRequest,
    OrderStatus,
)
from execution.ledger import Ledger, OrderRecord, StopSpec
from execution.order_style import OrderStyle
from tests.helpers_execution import (
    AAPL,
    ACCOUNT,
    SPY,
    T0,
    FakeCosts,
    FakeIbkrClient,
    make_broker,
    make_settings,
    verdict,
)

T1 = T0 + timedelta(minutes=5)
T2 = T0 + timedelta(minutes=10)
T3 = T0 + timedelta(minutes=15)
SPY_KEY = "STK:SPY:USD"


def world(
    client: FakeIbkrClient | None = None, *, tmp: Path | None = None, sleeps: list[float] | None = None
) -> tuple[IbkrBroker, FakeIbkrClient]:
    return make_broker(client, tmp=tmp, sleeps=sleeps, protective_stops=True)


def enter(broker: IbkrBroker, client: FakeIbkrClient, quantity: float = 10) -> str:
    """Compra SPY a 100 y devuelve la referencia de su stop, ya vivo en IBKR."""
    broker.submit(verdict(SPY, Direction.LONG, quantity), T0)
    client.execute(client.last_ref(), price=100.0)
    broker.fills(T1)
    stop = client.placed[-1]
    assert (stop.order_type, stop.quantity) == ("STP", quantity)
    return stop.order_ref


def alive_stops(broker: IbkrBroker) -> list[tuple[str, float]]:
    return [(o.order_ref, o.remaining) for o in broker.protective_orders()]


def restart(client: FakeIbkrClient, tmp: Path) -> IbkrBroker:
    broker = IbkrBroker(client, FakeCosts(), make_settings(tmp, protective_stops=True), sleep=lambda _: None)
    broker.configure(allocated_capital=10_000.0, kill_switch_active=False)
    return broker


# --- Lo que espera a una cancelación sale en la misma llamada, no en el paso siguiente (5 min sin stop) --------------


def test_el_cierre_sale_en_la_misma_llamada_que_cancela_el_stop() -> None:
    """23-12: los cierres y las parciales salían en la sincronización siguiente, la del paso siguiente."""
    sleeps: list[float] = []
    broker, client = world(FakeIbkrClient(cancel_after_pumps=3), sleeps=sleeps)
    stop = enter(broker, client)
    sleeps.clear()
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    close = client.placed[-1]
    assert client.cancel_requests == [stop]
    assert (close.order_type, close.action, close.quantity) == ("MKT", OrderAction.SELL, 10)
    assert 0 < sum(sleeps) <= 1.0


def test_la_salida_parcial_y_el_stop_del_resto_salen_en_la_misma_llamada() -> None:
    broker, client = world(FakeIbkrClient(cancel_after_pumps=3))
    enter(broker, client)
    sent = len(client.placed)
    assert broker.move_stop_to_breakeven(SPY) and broker.trail_stop(SPY)
    broker.submit_partial(verdict(SPY, Direction.FLAT, 4), T2)
    partial, stop = client.placed[sent:]
    assert (partial.order_type, partial.action, partial.quantity) == ("MKT", OrderAction.SELL, 4)
    assert (stop.order_type, stop.quantity, stop.trail_stop_price) == ("TRAIL", 6, 100.0)


def test_un_stop_que_cambia_de_tamano_se_repone_en_la_misma_sincronizacion() -> None:
    broker, client = world(FakeIbkrClient(cancel_after_pumps=3))
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    entry = client.last_ref()
    client.execute(entry, quantity=4, price=100.0)
    broker.fills(T1)
    assert [q for _, q in alive_stops(broker)] == [4]
    client.execute(entry, quantity=6, price=100.0)
    broker.fills(T2)
    assert [q for _, q in alive_stops(broker)] == [10]


def test_si_ibkr_tarda_de_mas_el_cierre_sale_despues_y_no_se_espera_dos_veces() -> None:
    sleeps: list[float] = []
    broker, client = world(FakeIbkrClient(confirm_cancels=False), sleeps=sleeps)
    stop = enter(broker, client)
    sleeps.clear()
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    assert sum(sleeps) == pytest.approx(5.0) and len(client.placed) == 2
    broker.state(T2)
    broker.fills(T2)
    assert sum(sleeps) == pytest.approx(5.0)
    client.finish(stop, OrderStatus.CANCELLED)
    broker.fills(T3)
    assert (client.placed[-1].order_type, client.placed[-1].quantity) == ("MKT", 10)


def test_el_kill_switch_cierra_en_el_mismo_paso() -> None:
    broker, client = world(FakeIbkrClient(cancel_after_pumps=2))
    enter(broker, client)
    broker.configure(allocated_capital=10_000.0, kill_switch_active=True)
    broker.state(T2)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    assert (client.placed[-1].order_type, client.placed[-1].action) == ("MKT", OrderAction.SELL)


def test_si_se_corta_la_conexion_al_cerrar_el_cierre_sigue_pendiente() -> None:
    client = FakeIbkrClient(cancel_after_pumps=2)
    broker, _ = world(client)
    enter(broker, client)
    client.drop_on_place = True  # cae justo al enviar el cierre (IBKR sí lo recibe)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    assert SPY in broker.pending_instruments()
    broker.fills(T3)  # reconecta: el cierre ya está en IBKR y no se manda otro
    closes = [r for r in client.placed if r.order_type == "MKT" and r.action is OrderAction.SELL]
    assert [r.quantity for r in closes] == [10]


def test_un_cierre_que_ibkr_no_acepta_se_reintenta() -> None:
    """Sin stop que cancelar el cierre sale directo: si IBKR no lo aceptaba, el FLAT se perdía."""
    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    broker.fills(T1)
    client.place_error = BrokerError("IBKR no responde al pedir el contrato")
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    assert SPY in broker.pending_instruments() and len(client.placed) == 1
    broker.fills(T3)
    assert (client.placed[-1].action, client.placed[-1].quantity) == (OrderAction.SELL, 10)


# --- El estado de la orden llega antes que sus ejecuciones -----------------------------------------------------------


def status_first(client: FakeIbkrClient, ref: str, price: float, at: datetime) -> Callable[[], ExecutionReport]:
    """IBKR da la orden por ejecutada (estado y posición) y su ejecución llega después, al llamar a lo devuelto."""
    report = client.execute(ref, price=price, at=at)
    client.execs.remove(report)

    def arrive() -> ExecutionReport:
        client.execs.append(report)
        return report

    return arrive


def test_un_stop_que_salta_durante_el_cierre_no_vende_dos_veces() -> None:
    """El FLAT llega cuando el stop ya se ejecutó pero su ejecución aún no: cerrar con la posición del libro abriría un
    corto de 10."""
    broker, client = world()
    stop = enter(broker, client)
    arrive = status_first(client, stop, 95.0, T2 - timedelta(seconds=1))
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    assert len(client.placed) == 2 and SPY in broker.pending_instruments()
    arrive()
    (fill,) = broker.fills(T2)
    assert fill.quantity == -10
    assert len(client.placed) == 2 and broker.state(T2).positions == ()
    assert SPY not in broker.pending_instruments()


def test_un_stop_que_salta_durante_la_parcial_no_vende_dos_veces() -> None:
    broker, client = world()
    stop = enter(broker, client)
    arrive = status_first(client, stop, 95.0, T2 - timedelta(seconds=1))
    broker.submit_partial(verdict(SPY, Direction.FLAT, 4), T2)
    assert len(client.placed) == 2
    arrive()
    broker.fills(T2)
    broker.fills(T3)
    assert len(client.placed) == 2 and client.broker_positions == {}


def test_la_espera_a_una_ejecucion_que_no_llega_tiene_limite() -> None:
    broker, client = world()
    stop = enter(broker, client)
    status_first(client, stop, 95.0, T2)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    assert len(client.placed) == 2
    broker.fills(T3)  # cinco minutos después sigue sin llegar: manda lo que dice el libro
    assert (client.placed[-1].order_type, client.placed[-1].quantity) == ("MKT", 10)


def test_una_ejecucion_que_no_llego_nunca_no_quita_la_espera_a_las_siguientes() -> None:
    """El plazo era del activo: agotado una vez, un stop que saltaba durante un cierre volvía a vender dos veces."""
    broker, client = world()
    enter(broker, client)
    broker.submit_partial(verdict(SPY, Direction.FLAT, 2), T1)
    partial = client.placed[-2]
    status_first(client, partial.order_ref, 101.0, T1)
    client.manual_trade(partial.contract, 2, 101.0)  # alguien las recompra a mano: el libro vuelve a cuadrar
    for now in (T2, T3):
        broker.state(now)
    assert [left for _, left in alive_stops(broker)] == [10]
    stop, later = client.last_ref(), T3 + timedelta(minutes=5)
    arrive = status_first(client, stop, 95.0, later)
    broker.submit(verdict(SPY, Direction.FLAT, 10), later)
    assert client.last_ref() == stop and SPY in broker.pending_instruments()
    arrive()
    broker.fills(later)
    assert client.last_ref() == stop and client.broker_positions == {}


def test_una_entrada_ejecutada_cuya_ejecucion_llega_tarde_tambien_lleva_stop() -> None:
    """Antes, al ver la entrada terminada y ninguna posición, se borraba el stop que debía llevar."""
    broker, client = world()
    broker.submit(verdict(SPY, Direction.LONG, 10, stop_distance=0.04, stop_kind=StopKind.TRAILING), T0)
    arrive = status_first(client, client.last_ref(), 100.0, T0 + timedelta(seconds=30))
    broker.fills(T1)
    broker.fills(T2)
    assert alive_stops(broker) == []
    arrive()
    broker.fills(T3)
    stop = client.placed[-1]
    assert (stop.order_type, stop.quantity, stop.trailing_percent) == ("TRAIL", 10, 4.0)


# --- Stops a medio ejecutar, repetidos, rechazados o huérfanos -------------------------------------------------------


def test_un_stop_a_medio_ejecutar_no_se_cancela() -> None:
    broker, client = world()
    stop = enter(broker, client)
    client.execute(stop, quantity=4, price=95.0, at=T2)
    broker.fills(T2)
    assert client.cancel_requests == [] and len(client.placed) == 2
    assert alive_stops(broker) == [(stop, 6)]
    client.execute(stop, quantity=6, price=94.9, at=T2)
    broker.fills(T3)
    assert broker.state(T3).positions == () and len(client.placed) == 2


def test_un_cierre_con_el_stop_a_medio_ejecutar_vende_solo_el_resto() -> None:
    broker, client = world()
    stop = enter(broker, client)
    client.execute(stop, quantity=4, price=95.0, at=T2)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    assert client.cancel_requests == [stop]
    assert (client.placed[-1].order_type, client.placed[-1].quantity) == ("MKT", 6)


def test_un_stop_que_revive_no_deja_dos_vivos() -> None:
    """IBKR puede dar un stop por inactivo y volver a activarlo: con dos vivos se vendería el doble al saltar."""
    broker, client = world()
    first = enter(broker, client)
    client.finish(first, OrderStatus.REJECTED, "inactiva")
    broker.fills(T2)
    second = client.last_ref()
    assert second != first and [r for r, _ in alive_stops(broker)] == [second]
    client.finish(first, OrderStatus.SUBMITTED)
    broker.fills(T3)
    assert client.cancel_requests == [first]
    assert [r for r, _ in alive_stops(broker)] == [second]


def test_un_stop_sin_posicion_se_cancela_aunque_falle_la_primera_peticion() -> None:
    """Un stop que sobrevive a su posición abriría una contraria al saltar. Antes solo se pedía una vez."""
    broker, client = world(FakeIbkrClient(confirm_cancels=False))
    stop = enter(broker, client)
    client.manual_trade(client.placed[-1].contract, -10, 100.0)

    def busy(order_ref: str) -> None:
        raise RuntimeError("IBKR ocupado")

    client.cancel_order = busy  # type: ignore[method-assign]
    broker.adopt_broker_positions(T2, "cierre manual en TWS")
    assert client.cancel_requests == [] and broker.state(T2).positions == ()
    del client.cancel_order  # vuelve la de verdad
    broker.fills(T3)
    assert client.cancel_requests == [stop]
    client.finish(stop, OrderStatus.CANCELLED)
    broker.fills(T3)
    assert broker.protective_orders() == [] and broker._ledger.stop_specs == {}


def test_un_stop_perdido_que_reaparece_sin_posicion_se_cancela() -> None:
    client = FakeIbkrClient()
    broker, _ = world(client)
    lost = enter(broker, client)
    saved = client.orders.pop(lost)  # IBKR no lo enseña al reconectar
    client.connected = False
    broker.fills(T2)
    client.execute(client.last_ref(), price=95.0, at=T2)  # salta el stop nuevo
    broker.fills(T3)
    assert broker.state(T3).positions == () and broker._ledger.stop_specs == {}
    client.orders[lost] = saved
    broker.fills(T3 + timedelta(minutes=5))
    assert client.cancel_requests == [lost]


class RejectsStops(FakeIbkrClient):
    refuse = True

    def place_order(self, request: OrderRequest) -> int:
        order_id = super().place_order(request)
        if self.refuse and request.order_type == "STP":
            self.finish(request.order_ref, OrderStatus.REJECTED, f"precio fuera de rango ({ACCOUNT})")
        return order_id


def test_un_stop_rechazado_no_se_reenvia_en_bucle() -> None:
    broker, client = world(RejectsStops())
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    for _ in range(5):  # el motor sincroniza varias veces en el mismo paso
        broker.fills(T1)
        broker.state(T1)
    assert [r.order_type for r in client.placed] == ["MKT", "STP"]
    broker.fills(T2)  # en el paso siguiente se vuelve a intentar
    assert [r.order_type for r in client.placed] == ["MKT", "STP", "STP"]


def test_una_posicion_sin_stop_en_ibkr_se_cuenta_una_vez_y_tambien_cuando_vuelve_a_tenerlo() -> None:
    """Solo salía en el log: con la Surface apagada, nadie vigilaba esa posición y sebas no lo sabía."""
    client = RejectsStops()
    broker, _ = world(client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    for at in (T1, T1, T2):
        broker.fills(at)
    ((instrument, note),) = broker.take_notes()
    assert instrument == SPY and note.startswith("no se pudo dejar puesto el stop en IBKR (precio fuera de rango)")
    client.refuse = False
    broker.fills(T3)
    broker.state(T3)  # recién enviado: aún puede rechazarlo
    assert broker.take_notes() == [] and len(alive_stops(broker)) == 1
    for minutes in (20, 25):
        broker.fills(T0 + timedelta(minutes=minutes))
    assert broker.take_notes() == [(SPY, "el stop vuelve a estar puesto en IBKR")]


def test_el_stop_rechazado_de_una_posicion_anterior_no_cuenta_para_la_nueva() -> None:
    client = RejectsStops()
    broker, _ = world(client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    broker.fills(T1)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T1)
    client.execute(client.last_ref(), price=99.0, at=T1)
    broker.fills(T1)
    broker.take_notes()
    client.refuse = False
    broker.submit(verdict(SPY, Direction.LONG, 5), T1)
    client.execute(client.last_ref(), price=100.0, at=T1)
    broker.fills(T1)  # aún no ha pasado el minuto de espera del rechazo anterior
    assert [left for _, left in alive_stops(broker)] == [5]
    broker.fills(T2)
    assert broker.take_notes() == []


def test_una_orden_rechazada_conserva_su_motivo_al_reconectar() -> None:
    broker, client = world()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    ref = client.last_ref()
    client.finish(ref, OrderStatus.REJECTED, "sin permiso para operarlo")
    broker.fills(T1)
    client.finish(ref, OrderStatus.CANCELLED)  # como la da IBKR en las órdenes terminadas
    broker.fills(T2)
    record = broker._ledger.orders[ref]
    assert (record.status, record.message) == (OrderStatus.REJECTED, "sin permiso para operarlo")


# --- Cancelaciones y órdenes perdidas con la conexión ----------------------------------------------------------------


def test_una_cancelacion_perdida_con_la_conexion_se_repite() -> None:
    broker, client = world(FakeIbkrClient(confirm_cancels=False))
    stop = enter(broker, client)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    client.connected = False  # la petición no llegó: el stop sigue vivo
    broker.fills(T2)
    assert client.cancel_requests == [stop, stop]


def test_una_cancelacion_perdida_se_repite_tras_reiniciar(tmp_path: Path) -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, _ = world(client, tmp=tmp_path)
    stop = enter(broker, client)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    client.confirm_cancels = True
    again = restart(client, tmp_path)
    again.fills(T2)
    assert client.cancel_requests == [stop, stop]
    assert (client.placed[-1].order_type, client.placed[-1].quantity) == ("MKT", 10)


def test_una_cancelacion_sin_confirmar_en_un_minuto_se_repite() -> None:
    broker, client = world(FakeIbkrClient(confirm_cancels=False))
    stop = enter(broker, client)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    broker.fills(T2 + timedelta(seconds=30))
    assert client.cancel_requests == [stop]
    client.confirm_cancels = True
    broker.fills(T2 + timedelta(seconds=61))
    assert client.cancel_requests == [stop, stop]
    assert client.placed[-1].order_type == "MKT"


def test_una_orden_a_medias_que_ibkr_ya_no_conoce_no_bloquea_el_activo() -> None:
    client = FakeIbkrClient(forget_orders_on_reconnect=True)
    broker, _ = make_broker(client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), quantity=4, price=100.0)
    broker.fills(T1)
    client.connected = False
    broker.fills(T2)
    assert SPY not in broker.pending_instruments() and broker.open_orders() == []
    broker.submit(verdict(SPY, Direction.FLAT, 4), T2)
    assert (client.placed[-1].action, client.placed[-1].quantity) == (OrderAction.SELL, 4)


def test_una_orden_completa_que_ibkr_ya_no_conoce_queda_como_ejecutada() -> None:
    broker, client = make_broker(FakeIbkrClient(forget_orders_on_reconnect=True))
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    ref = client.last_ref()
    client.execute(ref, price=100.0)
    client.connected = False
    broker.fills(T1)
    record = broker._ledger.orders[ref]
    assert (record.status, record.message) == (OrderStatus.FILLED, "")


def test_la_entrada_enviada_justo_al_caer_la_conexion_lleva_su_stop(tmp_path: Path) -> None:
    """La orden llegó a IBKR pero ``submit`` acabó en error: al volver, la posición se quedaba sin stop."""
    client = FakeIbkrClient(drop_on_place=True)
    broker, _ = world(client, tmp=tmp_path)
    with pytest.raises(BrokerConnectionError):
        broker.submit(verdict(SPY, Direction.SHORT, 10, stop_distance=0.03), T0)
    client.connected = True
    client.execute(client.last_ref(), price=100.0)
    client.connected = False
    again = restart(client, tmp_path)
    again.fills(T1)
    stop = client.placed[-1]
    assert (stop.order_type, stop.action, stop.quantity, stop.stop_price) == ("STP", OrderAction.BUY, 10, 103.0)


def test_al_reconectar_lo_ejecutado_de_una_limitada_no_se_olvida() -> None:
    """IBKR devuelve las órdenes terminadas con 0 ejecutado: el resto a mercado volvía a comprar las 10."""

    class ForgetsFilled(FakeIbkrClient):
        def connect(self, host: str, port: int, client_id: int, timeout: float) -> None:
            super().connect(host, port, client_id, timeout)
            for order in self.orders.values():
                if order.status.is_terminal:
                    order.filled = 0.0

    client = ForgetsFilled(confirm_cancels=False, prices={SPY_KEY: 100.0})
    style = OrderStyle.from_dict({"limit": {"enabled": True, "timeout_minutes": 30, "on_timeout": "market"}})
    broker = IbkrBroker(
        client, FakeCosts(), make_settings(), initial_cash=10_000.0, sleep=lambda _: None, order_style=style
    )
    broker.configure(allocated_capital=10_000.0, kill_switch_active=False)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    limit = client.last_ref()
    client.execute(limit, quantity=4, price=99.9)
    late = T0 + timedelta(minutes=40)
    broker.fills(late)  # caduca: se pide cancelar
    client.finish(limit, OrderStatus.CANCELLED)
    client.connected = False
    broker.fills(late + timedelta(minutes=5))
    assert (client.placed[-1].order_type, client.placed[-1].quantity) == ("MKT", 6)
    assert [(r.kind, r.quantity) for r in broker.take_execution_records()] == [("limit_market", 4)]


# --- Descuadres pasajeros --------------------------------------------------------------------------------------------


def test_un_stop_que_salta_en_mitad_del_paso_no_detiene_el_sistema() -> None:
    """La posición de IBKR baja antes de que llegue la ejecución y el motor pide el estado varias veces seguidas."""
    broker, client = world()
    enter(broker, client)
    client.manual_trade(client.placed[-1].contract, -10, 95.0)
    for _ in range(4):
        broker.state(T2)
    assert broker.halted_reason is None
    client.manual_trade(client.placed[-1].contract, 10, 95.0)
    broker.state(T3)
    client.manual_trade(client.placed[-1].contract, -10, 95.0)
    broker.state(T3 + timedelta(minutes=1))  # otro distinto: la cuenta empieza de cero
    assert broker.halted_reason is None
    broker.state(T3 + timedelta(minutes=6))  # este ya dura: hay que pararse
    assert broker.halted_reason is not None


class LateExecution(FakeIbkrClient):
    """Al conectar, la posición ya está movida pero la ejecución llega en la segunda lectura."""

    held: ExecutionReport | None = None
    refreshes: int = 0

    def refresh(self) -> None:
        super().refresh()
        self.refreshes += 1
        if self.refreshes == 2 and self.held is not None:
            self.execs.append(self.held)


def test_una_ejecucion_que_llega_justo_al_reconectar_no_detiene_el_sistema() -> None:
    client = LateExecution()
    broker, _ = make_broker(client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.held = client.execute(client.last_ref(), price=100.0)
    client.execs.clear()
    client.refreshes, client.connected = 0, False
    assert [p.quantity for p in broker.state(T1).positions] == [10]
    assert broker.halted_reason is None


def test_una_ejecucion_que_llega_justo_al_arrancar_no_impide_arrancar(tmp_path: Path) -> None:
    client = LateExecution()
    broker, _ = make_broker(client, tmp=tmp_path)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.held = client.execute(client.last_ref(), price=100.0)
    client.execs.clear()
    client.refreshes, client.connected = 0, False
    again = IbkrBroker(client, FakeCosts(), make_settings(tmp_path), sleep=lambda _: None)
    again.connect(T1)
    assert again.last_reconciliation is not None and again.last_reconciliation.ok


def test_un_descuadre_real_al_arrancar_sigue_sin_dejar_operar() -> None:
    sleeps: list[float] = []
    client = FakeIbkrClient()
    broker, _ = make_broker(client, sleeps=sleeps)
    client.manual_trade(broker._contract(SPY), 5, 100.0)
    with pytest.raises(ReconciliationError):
        broker.connect(T0)
    assert 0 < sum(sleeps) <= 10


# --- Detenido por un descuadre ---------------------------------------------------------------------------------------
# El libro dice una cosa e IBKR otra hasta que lo mire una persona. Cerrar o proteger lo que decía el libro vendía
# acciones que ya no estaban: una posición corta que nadie había decidido, y sin stop.


def halted(kept: float, tmp: Path | None = None) -> tuple[IbkrBroker, FakeIbkrClient, str]:
    """De las 10 compradas, alguien vende a mano en TWS todas menos ``kept``: el sistema se detiene."""
    broker, client = world(tmp=tmp)
    stop = enter(broker, client)
    client.manual_trade(client.placed[-1].contract, kept - 10, 101.0)
    for now in (T2, T3):
        broker.state(now)
    assert broker.halted_reason is not None
    return broker, client, stop


def test_detenido_se_quita_el_stop_de_lo_que_ibkr_ya_no_tiene() -> None:
    broker, client, stop = halted(kept=0)
    broker.fills(T3)
    assert client.cancel_requests == [stop] and broker.protective_orders() == []
    broker.fills(T3)
    assert client.last_ref() == stop  # y no se manda otro


def test_detenido_el_stop_y_el_cierre_son_por_lo_que_queda_en_ibkr() -> None:
    broker, client, _ = halted(kept=4)
    broker.fills(T3)
    assert [q for _, q in alive_stops(broker)] == [4]
    broker.submit(verdict(SPY, Direction.FLAT, 10), T3)
    close = client.placed[-1]
    assert (close.order_type, close.action, close.quantity) == ("MKT", OrderAction.SELL, 4)


def test_detenido_no_se_vende_lo_que_ibkr_ya_no_tiene() -> None:
    broker, client, stop = halted(kept=0)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T3)
    assert client.last_ref() == stop


def test_que_esta_detenido_se_cuenta_en_el_diario_y_otra_vez_en_cada_arranque(tmp_path: Path) -> None:
    """Solo salía en el log: el bot dejaba de abrir posiciones para siempre y nadie se enteraba."""
    broker, client, _ = halted(kept=0, tmp=tmp_path)
    ((instrument, note),) = broker.take_notes()
    assert instrument is None and note.startswith("sistema detenido, no abre posiciones")
    assert "libro 10 vs IBKR 0" in note and str(broker.account) not in note  # el aviso sale al móvil
    broker.state(T3)
    assert broker.take_notes() == []
    client.manual_trade(client.placed[-1].contract, 10, 101.0)  # vuelve a cuadrar, pero lo tiene que decir una persona
    again = restart(client, tmp_path)
    again.connect(T3)
    assert again.halted_reason is not None and [n for _, n in again.take_notes()] == [note]


def test_arrancar_adoptando_las_posiciones_de_ibkr_reanuda_un_sistema_detenido(tmp_path: Path) -> None:
    """``--adoptar-posiciones`` tomaba las posiciones pero lo dejaba detenido, y no había otra forma de reanudarlo."""
    _, client, _ = halted(kept=0, tmp=tmp_path)
    settings = make_settings(tmp_path, protective_stops=True, on_startup_mismatch="adopt")
    broker = IbkrBroker(client, FakeCosts(), settings, sleep=lambda _: None)
    broker.configure(allocated_capital=10_000.0, kill_switch_active=False)
    assert broker.state(T3).positions == ()
    assert broker.halted_reason is None and broker.take_notes() == []
    broker.submit(verdict(AAPL, Direction.LONG, 1), T3)
    assert client.placed[-1].contract.symbol == "AAPL"
    assert Ledger.load(tmp_path / "ledger.json").halted_reason is None


# --- Libro -----------------------------------------------------------------------------------------------------------


def test_el_libro_guarda_lo_ejecutado_y_el_stop_de_cada_orden(tmp_path: Path) -> None:
    broker, client = world(tmp=tmp_path)
    broker.submit(verdict(SPY, Direction.LONG, 10, stop_distance=0.04, stop_kind=StopKind.TRAILING), T0)
    client.execute(client.last_ref(), quantity=4, price=100.0)
    broker.fills(T1)
    entry = next(iter(Ledger.load(tmp_path / "ledger.json").orders.values()))
    assert (entry.executed, entry.remaining, entry.stop) == (4, 6, StopSpec(0.04, trailing=True))


def test_un_libro_antiguo_cuenta_lo_que_decia_ibkr() -> None:
    contract = make_broker()[0]._contract(AAPL)
    order = OrderRecord("aitrader-x-1", AAPL, contract, OrderAction.BUY, 10, T0, filled=4)
    data = Ledger(cash=1.0, orders={order.order_ref: order}).to_dict()
    for field in ("executed", "stop"):
        del data["orders"][order.order_ref][field]
    old = Ledger.from_dict(data).orders[order.order_ref]
    assert (old.executed, old.stop) == (4, None)


def test_una_entrada_rechazada_no_cambia_el_stop_de_la_posicion(caplog: pytest.LogCaptureFixture) -> None:
    broker, client = world()
    enter(broker, client)
    client.place_error = BrokerError("margen insuficiente")
    with caplog.at_level(logging.WARNING), pytest.raises(BrokerError):
        broker.submit(verdict(SPY, Direction.LONG, 5, stop_distance=0.2), T2)
    broker.fills(T3)
    assert broker._ledger.stop_specs[SPY_KEY].distance == 0.05 and len(alive_stops(broker)) == 1


def test_un_segundo_cierre_no_repite_la_venta_si_el_primero_ya_salio() -> None:
    broker, client = world()
    enter(broker, client)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    assert [r.order_type for r in client.placed] == ["MKT", "STP", "MKT"]


def test_la_ejecucion_repetida_no_cuenta_dos_veces() -> None:
    broker, client = world()
    stop = enter(broker, client)
    client.execute(stop, quantity=4, price=95.0, at=T2)
    client.execs.append(replace(client.execs[-1]))  # IBKR la repite al reconectar
    broker.fills(T2)
    assert alive_stops(broker) == [(stop, 6)] and broker._ledger.orders[stop].executed == 4


def test_una_orden_a_la_que_le_faltan_ejecuciones_por_llegar_sigue_en_curso() -> None:
    """IBKR la daba por ejecutada entera y el motor la soltaba: lo que llegaba después era «¿orden manual?»."""
    broker, client = world()
    enter(broker, client)
    broker.submit(verdict(SPY, Direction.FLAT, 10), T2)
    client.execute(client.last_ref(), quantity=6, price=101.0, at=T2)
    client.execute(client.last_ref(), quantity=4, price=101.0, at=T2)
    late = client.execs.pop()
    assert [f.quantity for f in broker.fills(T2)] == [-6]
    assert broker.pending_instruments() == {SPY}
    client.execs.append(late)
    assert [f.quantity for f in broker.fills(T2 + timedelta(seconds=5))] == [-4]
    assert broker.pending_instruments() == frozenset()


def test_unas_ejecuciones_que_no_llegan_nunca_no_dejan_el_activo_bloqueado() -> None:
    broker, client = world()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    client.execs.clear()
    broker.fills(T1)
    assert broker.pending_instruments() == {SPY}
    broker.fills(T2)
    assert broker.pending_instruments() == frozenset()


def test_el_libro_olvida_las_ordenes_terminadas_hace_semanas(tmp_path: Path) -> None:
    """Se reescribe entero en cada cambio: con todas las órdenes de tres meses, cada paso se haría más lento."""
    broker, client = world(tmp=tmp_path)
    client.prices[SPY_KEY] = 100.0
    stop = enter(broker, client)
    entry = client.placed[0].order_ref
    for day in range(0, 14):
        broker.state(T2 + timedelta(days=day))
    assert set(Ledger.load(tmp_path / "ledger.json").orders) == {stop}  # la entrada ya no; el stop sigue vivo
    broker = restart(client, tmp_path)  # IBKR aún se acuerda de las dos y repite la ejecución de la entrada
    assert [p.quantity for p in broker.state(T2 + timedelta(days=14)).positions] == [10]
    assert alive_stops(broker) == [(stop, 10)] and entry not in broker._ledger.orders


def test_una_orden_que_revive_no_se_olvida() -> None:
    contract = make_broker()[0]._contract(AAPL)
    order = OrderRecord("aitrader-x-1", AAPL, contract, OrderAction.BUY, 10, T0, status=OrderStatus.REJECTED)
    ledger = Ledger(orders={order.order_ref: order})
    ledger.forget_old_orders(T0)
    order.status = OrderStatus.SUBMITTED
    ledger.forget_old_orders(T0 + timedelta(days=9))
    order.status = OrderStatus.FILLED
    ledger.forget_old_orders(T0 + timedelta(days=12))
    assert ledger.orders and Ledger.from_dict(ledger.to_dict()).orders == ledger.orders
    ledger.forget_old_orders(T0 + timedelta(days=30))
    assert not ledger.orders
