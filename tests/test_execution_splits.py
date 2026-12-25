"""Splits en IBKR (decisión #31): el libro reconoce la posición ajustada, repone el stop y sigue operando."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from core.contracts import Direction, Instrument, StopKind
from execution.ibkr_broker import IbkrBroker
from execution.ibkr_client import OrderAction, OrderStatus
from execution.splits import is_common, on_scale, split_ratio
from tests.helpers_execution import AAPL, SPY, T0, FakeIbkrClient, make_broker, verdict

DAY = timedelta(days=1)


def opened(
    tmp: Path | None = None,
    *,
    quantity: float = 10,
    price: float = 400.0,
    direction: Direction = Direction.LONG,
    kind: StopKind = StopKind.FIXED,
) -> tuple[IbkrBroker, FakeIbkrClient, str]:
    broker, client = make_broker(tmp=tmp, protective_stops=True)
    broker.submit(verdict(AAPL, direction, quantity, stop_kind=kind), T0)
    client.execute(client.last_ref(), price=price)
    broker.fills(T0 + timedelta(minutes=2))
    key = client.placed[0].contract.key
    client.prices[key] = price
    broker.state(T0 + timedelta(minutes=3))
    return broker, client, key


def split(client: FakeIbkrClient, key: str, ratio: float, *, quantity: float | None = None) -> None:
    """Lo que hace IBKR: ajusta cantidad y coste medio (que lleva la comisión dentro) y cancela los stops."""
    old = client.broker_positions[key]
    qty = old.quantity * ratio if quantity is None else quantity
    cost = old.avg_cost + 1.0 / abs(old.quantity)
    client.broker_positions[key] = replace(old, quantity=qty, avg_cost=cost / ratio)
    for ref, order in client.orders.items():
        if not order.status.is_terminal:
            client.finish(ref, OrderStatus.CANCELLED, "corporate action")


def test_split_ajusta_la_posicion_y_repone_el_stop() -> None:
    broker, client, key = opened()
    assert client.placed[-1].stop_price == pytest.approx(380.0)
    before = broker.state(T0 + timedelta(minutes=4))
    split(client, key, 4)
    client.prices[key] = 101.0
    after = broker.state(T0 + DAY)
    position = after.positions[0]
    assert (position.quantity, position.avg_price, position.last_price) == (40.0, 100.0, 101.0)
    assert after.cash == before.cash and after.equity == pytest.approx(before.equity + 40)
    stop = client.placed[-1]
    assert stop.action is OrderAction.SELL and stop.quantity == 40 and stop.stop_price == pytest.approx(95.0)
    assert len(broker.protective_orders()) == 1 and broker.halted_reason is None
    seen = broker.applied_splits()
    assert [(s.instrument, s.ratio, s.quantity_ratio, s.at) for s in seen] == [(AAPL, 4.0, 4.0, T0 + DAY)]
    broker.state(T0 + DAY + timedelta(minutes=5))
    assert len(broker.applied_splits()) == 1 and len(broker.protective_orders()) == 1


def test_contrasplit_de_un_corto_con_trailing_conserva_el_nivel_alcanzado() -> None:
    broker, client, key = opened(quantity=205, price=10.0, direction=Direction.SHORT, kind=StopKind.TRAILING)
    client.prices[key] = 8.0
    before = broker.state(T0 + timedelta(minutes=4))
    split(client, key, 0.1, quantity=-20)  # media acción, en efectivo
    client.prices[key] = 80.0
    after = broker.state(T0 + DAY)
    assert after.positions[0].quantity == -20 and after.positions[0].avg_price == pytest.approx(100.0)
    assert after.equity == pytest.approx(before.equity)
    stop = client.placed[-1]
    assert (stop.order_type, stop.action, stop.quantity) == ("TRAIL", OrderAction.BUY, 20)
    assert stop.trail_stop_price == pytest.approx(84.0)


def test_tras_un_reinicio_el_split_no_impide_arrancar(tmp_path: Path) -> None:
    _, client, key = opened(tmp_path)
    split(client, key, 2)
    client.connected = False
    client.prices[key] = 200.0
    again, _ = make_broker(client, tmp=tmp_path, protective_stops=True)
    assert again.state(T0 + DAY).positions[0].quantity == 20
    third, _ = make_broker(client, tmp=tmp_path, protective_stops=True)
    assert third.applied_splits() == again.applied_splits() != [] and third.state(T0 + DAY).positions[0].quantity == 20


def test_vender_o_comprar_a_mano_no_es_un_split() -> None:
    broker, client, key = opened()
    contract = client.placed[0].contract
    client.manual_trade(contract, -5, 200.0)
    broker.state(T0 + timedelta(hours=1))
    assert broker.applied_splits() == [] and not broker.reconcile(T0 + timedelta(hours=1)).ok
    old = client.broker_positions[key]
    client.broker_positions[key] = replace(old, quantity=20, avg_cost=300.0)  # otras 10 a 200
    broker.state(T0 + timedelta(hours=1, seconds=10))
    assert broker.applied_splits() == []


def test_si_la_fuente_de_precios_va_por_detras_el_capital_no_se_multiplica() -> None:
    """El máximo de capital se guarda para siempre: un precio de antes del split por 40 acciones lo dispararía."""
    broker, client, key = opened()
    before = broker.state(T0 + timedelta(minutes=4))
    split(client, key, 4)
    after = broker.state(T0 + DAY)  # aún dice 400
    assert after.equity == pytest.approx(before.equity) and after.peak_equity == before.peak_equity
    client.prices[key] = 98.0
    assert broker.state(T0 + DAY + timedelta(minutes=5)).positions[0].last_price == 98.0


def test_split_anunciado_que_ibkr_aun_no_ha_aplicado() -> None:
    broker, client, key = opened()
    before = broker.state(T0 + timedelta(minutes=4))
    broker.expect_split(AAPL, 4.0, T0 + DAY)
    client.finish(client.last_ref(), OrderStatus.CANCELLED, "corporate action")
    client.prices[key] = 100.0  # la fuente ya da el precio nuevo
    placed = len(client.placed)
    state = broker.state(T0 + DAY)
    assert state.equity == pytest.approx(before.equity) and state.day_start_equity == pytest.approx(before.equity)
    assert len(client.placed) == placed, "un stop a 380 con la acción a 100 vendería todo al abrir"
    split(client, key, 4)
    broker.state(T0 + DAY + timedelta(minutes=5))
    assert client.placed[-1].quantity == 40 and client.placed[-1].stop_price == pytest.approx(95.0)
    broker.expect_split(AAPL, 4.0, T0 + DAY + timedelta(minutes=6))  # la fuente lo repite: ya está
    assert broker.state(T0 + DAY + timedelta(minutes=7)).positions[0].last_price == 100.0


def test_un_split_que_nunca_llega_a_ibkr_no_deja_la_posicion_sin_stop() -> None:
    broker, client, _ = opened()
    broker.expect_split(AAPL, 1.067, T0 + DAY)  # una escisión: las acciones no cambian
    client.finish(client.last_ref(), OrderStatus.CANCELLED)
    broker.state(T0 + DAY)
    assert len(broker.protective_orders()) == 1
    broker.expect_split(AAPL, 2.0, T0 + DAY)
    client.finish(client.last_ref(), OrderStatus.CANCELLED)
    broker.state(T0 + 2 * DAY)
    assert broker.protective_orders() == []
    broker.state(T0 + 4 * DAY)
    assert len(broker.protective_orders()) == 1


def test_salida_parcial_en_espera_se_ajusta() -> None:
    broker, client, key = opened()
    client.confirm_cancels = False
    partial = replace(verdict(AAPL, Direction.FLAT, 4), approved_quantity=4)
    broker.submit_partial(partial, T0 + timedelta(hours=1))
    split(client, key, 3)
    broker.state(T0 + DAY)
    assert [o.quantity for o in client.placed[-2:]] == [12, 18]  # la parcial y el stop de lo que queda


@pytest.mark.parametrize(
    ("ledger", "broker", "ratio"),
    [
        ((101, 100.0), (151, 66.70), 1.5),
        ((7, 200.0), (10, 133.5), 1.5),  # media acción en efectivo
        ((100, 50.0), (105, 47.63), 1.05),
        ((300, 5.0), (6, 250.2), 0.02),
        ((-10, 1000.0), (-250, 40.0), 25.0),
        ((10, 100.0), (13, 76.95), 1.3),
        ((10, 100.0), (20, 95.0), None),
        ((10, 100.0), (-10, 100.0), None),
        ((10, 100.0), (5, 100.1), None),
        ((100, 50.0), (101, 49.5), None),  # 1 %: no se distingue de las comisiones
        ((1, 90.0), (1, 60.0), None),
    ],
)
def test_ratio(ledger: tuple[float, float], broker: tuple[float, float], ratio: float | None) -> None:
    found = split_ratio(*ledger, *broker)
    assert found == (None if ratio is None else pytest.approx(ratio))


def test_una_accion_en_un_3x2_solo_se_reconoce_si_se_ha_anunciado() -> None:
    assert split_ratio(1, 90.0, 1, 60.0, announced=1.5) == 1.5
    assert split_ratio(1, 90.0, 1, 90.0, announced=1.5) is None
    assert is_common(1.5) and is_common(0.1) and is_common(1 / 3) and not is_common(1.067)
    assert on_scale(100.0, 400.0, 4.0) == 400.0 and on_scale(390.0, 400.0, 4.0) == 390.0
    assert on_scale(103.0, 100.0, 1 / 1.05) == 103.0, "una subida del 3 % no es un cambio de escala"


def test_otro_activo_no_se_toca() -> None:
    broker, client, key = opened()
    broker.submit(verdict(SPY, Direction.LONG, 5), T0 + timedelta(minutes=5))
    client.execute(client.last_ref(), price=500.0)
    split(client, key, 4)
    state = broker.state(T0 + DAY)
    held: dict[Instrument, float] = {p.instrument: p.quantity for p in state.positions}
    assert held == {AAPL: 40, SPY: 5}
