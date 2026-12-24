"""Pruebas adversariales de la revisión de S4: guardas de dinero real, órdenes ajenas al libro y detención."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from core.contracts import Direction
from execution.ibkr_broker import IbkrBroker
from execution.ibkr_client import LiveTradingRefusedError, OrderStatus
from execution.settings import IbkrSettings
from tests.helpers_execution import AAPL, SPY, T0, FakeCosts, FakeIbkrClient, make_broker, make_settings, verdict

T1 = T0 + timedelta(minutes=5)


@pytest.mark.parametrize("port", [7496, 4001])
def test_la_config_no_puede_quitar_los_puertos_reales(port: int) -> None:
    with pytest.raises(ValueError, match="REAL"):
        IbkrSettings(port=port, live_ports=())
    with pytest.raises(ValueError, match="REAL"):
        IbkrSettings.load(env={"IBKR_PORT": str(port)}, config={"ibkr": {"live_ports": []}})


def test_la_config_no_puede_aceptar_cuentas_reales() -> None:
    with pytest.raises(ValueError):
        IbkrSettings(paper_account_prefixes=("U",))
    with pytest.raises(ValueError):
        IbkrSettings(paper_account_prefixes=("DU", ""))
    client = FakeIbkrClient(accounts=["U7654321"])
    broker, _ = make_broker(client, configure=False)
    with pytest.raises(LiveTradingRefusedError):
        broker.connect(T0)


def test_un_libro_nuevo_no_hereda_ordenes_ni_ejecuciones_de_otro(tmp_path: Path) -> None:
    """Mismo día, mismo prefijo, libro distinto (borrado, otra ruta o en memoria): ni cash fantasma ni refs
    repetidas que confundan el estado de una orden nueva con el de una vieja."""
    client = FakeIbkrClient()
    old, _ = make_broker(client)
    old.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    old.fills(T1)
    old.submit(verdict(SPY, Direction.FLAT, 10), T1)
    client.execute(client.last_ref(), price=110.0)  # ganó 100 $ en el libro viejo
    old.fills(T1)

    new = IbkrBroker(client, FakeCosts(), make_settings(tmp_path), initial_cash=10_000.0)
    new.configure(allocated_capital=10_000.0, kill_switch_active=False)
    assert new.fills(T1) == []
    assert new.state(T1).cash == pytest.approx(10_000.0)
    new.submit(verdict(AAPL, Direction.LONG, 3), T1)
    ref = client.last_ref()
    assert ref not in {r.order_ref for r in client.placed[:-1]}
    assert [o.order_ref for o in new.open_orders()] == [ref]


def test_detenido_tras_reconectar_anula_entradas_vivas() -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, _ = make_broker(client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    entry = client.last_ref()
    client.connected = False
    client.manual_trade(client.placed[0].contract, 5, 100.0)  # descuadre ajeno mientras no hay conexión
    broker.state(T1)
    assert broker.halted_reason is not None
    assert client.cancel_requests == [entry]


def test_flat_reintenta_la_cancelacion_si_falla() -> None:
    client = FakeIbkrClient(confirm_cancels=False)
    broker, _ = make_broker(client)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    entry = client.last_ref()
    real_cancel = client.cancel_order
    calls = {"n": 0}

    def flaky(order_ref: str) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("IBKR ocupado")
        real_cancel(order_ref)

    client.cancel_order = flaky  # type: ignore[method-assign]
    broker.submit(verdict(SPY, Direction.FLAT, 0), T1)
    assert client.cancel_requests == []
    broker.fills(T1)
    assert client.cancel_requests == [entry]
    client.finish(entry, OrderStatus.CANCELLED)
    broker.fills(T1)
    assert broker.open_orders() == []


def test_cripto_ioc_parcial_deja_solo_lo_ejecutado() -> None:
    from tests.helpers_execution import BTC

    client = FakeIbkrClient(prices={"CRYPTO:BTC:USD": 50_000.0}, ticks={"CRYPTO:BTC:USD": 0.25})
    broker, _ = make_broker(client, cash=100_000.0)
    broker.submit(verdict(BTC, Direction.LONG, 0.5), T0)
    req = client.placed[-1]
    assert (req.order_type, req.tif, req.quantity, req.limit_price) == ("LMT", "IOC", 0.5, 50_500.0)
    client.execute(req.order_ref, quantity=0.2, price=50_100.0)
    client.finish(req.order_ref, OrderStatus.CANCELLED, "IOC: resto anulado")
    (fill,) = broker.fills(T1)
    assert fill.quantity == pytest.approx(0.2)
    s = broker.state(T1)
    assert [p.quantity for p in s.positions] == [pytest.approx(0.2)]
    assert broker.open_orders() == [] and broker.halted_reason is None
    broker.submit(verdict(BTC, Direction.FLAT, 0.2), T1)
    sell = client.placed[-1]
    assert (sell.action.value, sell.limit_price) == ("SELL", 49_500.0)
    assert sell.quantity == pytest.approx(0.2)


def test_ejecucion_con_hora_posterior_a_now_espera_al_siguiente_paso_y_no_se_pierde() -> None:
    """La orden se ejecuta mientras corre el paso (o el reloj de IBKR va algo por delante): su hora es posterior al
    ``now`` del paso. No se entrega aún (el motor la rechazaría como futura) pero tampoco se pierde."""
    from datetime import timedelta

    from core.contracts import Direction
    from tests.helpers_execution import SPY, T0, make_broker, verdict

    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    now = T0 + timedelta(minutes=5)
    client.execute(client.last_ref(), price=100.0, at=now + timedelta(milliseconds=300))
    assert broker.fills(now) == []
    assert SPY in broker.pending_instruments()  # el motor no debe dar la orden por cancelada
    later = now + timedelta(minutes=1)
    (fill,) = broker.fills(later)
    assert fill.quantity == 10 and fill.filled_at <= later
    assert broker.fills(later + timedelta(minutes=1)) == []
    assert SPY not in broker.pending_instruments()


def test_ejecucion_esperando_comision_sigue_contando_como_pendiente() -> None:
    from datetime import timedelta

    from core.contracts import Direction
    from tests.helpers_execution import SPY, T0, make_broker, verdict

    broker, client = make_broker()
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0, commission=None, at=T0 + timedelta(seconds=1))
    assert broker.fills(T0 + timedelta(seconds=5)) == []  # aún sin comisión
    assert SPY in broker.pending_instruments()
    (fill,) = broker.fills(T0 + timedelta(minutes=5))  # pasa el plazo: coste estimado
    assert fill.quantity == 10
    assert SPY not in broker.pending_instruments()


def test_ejecucion_retenida_por_hora_futura_sobrevive_a_un_reinicio(tmp_path: Path) -> None:
    """Revisión adversarial: una ejecución retenida (hora > ``now``) está en el libro en disco; si el proceso cae
    antes del siguiente paso, el broker nuevo la sigue contando como pendiente y la entrega una sola vez, en orden
    con otra ejecución anterior."""
    from datetime import timedelta

    from core.contracts import Direction
    from execution.ibkr_broker import IbkrBroker
    from tests.helpers_execution import AAPL, SPY, T0, FakeCosts, make_broker, make_settings, verdict

    broker, client = make_broker(tmp=tmp_path)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    broker.submit(verdict(AAPL, Direction.LONG, 5), T0)
    now = T0 + timedelta(minutes=5)
    client.execute(f"aitrader-{broker._ledger.ledger_id}-2", price=50.0, at=now - timedelta(seconds=30))
    client.execute(f"aitrader-{broker._ledger.ledger_id}-1", price=100.0, at=now + timedelta(seconds=2))
    assert [f.instrument for f in broker.fills(now)] == [AAPL]  # la de SPY espera
    broker.ack_fills()  # el motor apuntó la de AAPL

    reborn = IbkrBroker(client, FakeCosts(), make_settings(tmp_path))
    reborn.configure(allocated_capital=10_000.0, kill_switch_active=False)
    assert SPY in reborn.pending_instruments()
    later = now + timedelta(minutes=1)
    assert [(f.instrument, f.quantity) for f in reborn.fills(later)] == [(SPY, 10)]
    assert reborn.fills(later + timedelta(minutes=1)) == []
    assert SPY not in reborn.pending_instruments()


T1 = T0 + timedelta(minutes=5)


# --- Revisión del área IBKR (diciembre): FLAT pendiente, instrumentos adoptados, lote sin confirmar ---------------


def test_flat_pendiente_no_se_pierde_si_falla_el_envio_del_cierre(tmp_path: Path) -> None:
    """Un FLAT que espera la cancelación de una entrada no se descarta si el envío del cierre falla: sigue
    pendiente (también para el motor, vía ``pending_instruments``) y se envía en la siguiente sincronización."""
    from core.contracts import Direction
    from execution.ibkr_client import OrderAction, OrderStatus
    from tests.helpers_execution import SPY, T0, FakeIbkrClient, make_broker, verdict

    client = FakeIbkrClient(confirm_cancels=False)
    broker, _ = make_broker(client, tmp=tmp_path)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    entry = client.last_ref()
    client.execute(entry, quantity=6, price=100.0)
    broker.submit(verdict(SPY, Direction.FLAT, 0), T1)
    assert SPY in broker.pending_instruments()
    client.finish(entry, OrderStatus.CANCELLED)
    client.place_error = RuntimeError("IBKR rechaza el envío")
    broker.fills(T1)  # el cierre falla: no sale ninguna excepción del paso y el FLAT sigue pendiente
    assert SPY in broker.pending_instruments()
    client.place_error = None
    broker.fills(T1)
    assert (client.placed[-1].action, client.placed[-1].quantity) == (OrderAction.SELL, 6)
    assert broker._ledger.pending_flats == {}


def test_posicion_adoptada_toma_el_instrument_del_universo(tmp_path: Path) -> None:
    """IBKR solo da el contrato (STK): sin el universo, un ETF adoptado sería una "acción" y el motor no
    encontraría la posición (ni su stop). Con el universo se adopta como ETF; una compra posterior lo corrige
    también en libros antiguos."""
    from execution.ibkr_broker import IbkrBroker
    from execution.ibkr_client import contract_to_instrument
    from tests.helpers_execution import SPY, T0, FakeCosts, FakeIbkrClient, make_settings

    settings = make_settings(tmp_path, on_startup_mismatch="adopt")
    client = FakeIbkrClient()
    client.manual_trade(IbkrBroker(client, FakeCosts(), make_settings(), initial_cash=1.0)._contract(SPY), 7, 400.0)
    plain = IbkrBroker(client, FakeCosts(), settings, initial_cash=10_000.0, sleep=lambda _: None)
    plain.configure(allocated_capital=10_000.0, kill_switch_active=False)
    plain.connect(T0)
    assert [p.instrument for p in plain.state(T0).positions] == [contract_to_instrument(plain._contract(SPY))]
    reborn = IbkrBroker(client, FakeCosts(), settings, universe=[SPY])
    reborn.configure(allocated_capital=10_000.0, kill_switch_active=False)
    assert [p.instrument for p in reborn.state(T0).positions] == [SPY]


def test_cierre_manual_adoptado_al_ultimo_precio_no_al_coste(tmp_path: Path) -> None:
    """Si en IBKR ya no hay posición (cierre manual), adoptarla abona el cash al último precio conocido: al coste
    medio la equity daría un salto falso (y con ella el pico y el drawdown)."""
    from core.contracts import Direction
    from tests.helpers_execution import SPY, T0, make_broker, verdict

    broker, client = make_broker(tmp=tmp_path)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0, commission=0.0)
    broker.fills(T1)
    client.prices[broker._contract(SPY).key] = 120.0
    before = broker.state(T1).equity
    client.manual_trade(broker._contract(SPY), -10, 120.0)
    broker.adopt_broker_positions(T1, "cierre manual en TWS")
    after = broker.state(T1)
    assert after.positions == ()
    assert after.equity == pytest.approx(before)  # 10 × 120 al cash, no 10 × 100


def test_lote_sin_confirmar_se_repite_una_vez_tras_reiniciar(tmp_path: Path) -> None:
    """Si el proceso cae entre ``fills`` y el diario del motor, el lote no se pierde: el broker nuevo lo vuelve a
    entregar una vez. Confirmado con ``ack_fills`` (o con la siguiente llamada), ya no se repite."""
    from core.contracts import Direction
    from execution.ibkr_broker import IbkrBroker
    from tests.helpers_execution import SPY, T0, FakeCosts, make_broker, make_settings, verdict

    broker, client = make_broker(tmp=tmp_path)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    client.execute(client.last_ref(), price=100.0)
    (fill,) = broker.fills(T1)
    assert broker.fills(T1) == []  # en el mismo proceso, la siguiente llamada confirma la anterior
    reborn = IbkrBroker(client, FakeCosts(), make_settings(tmp_path))
    reborn.configure(allocated_capital=10_000.0, kill_switch_active=False)
    assert reborn.fills(T1) == []  # ya confirmado: no se repite

    broker2, client2 = make_broker(tmp=tmp_path / "b")
    broker2.submit(verdict(SPY, Direction.LONG, 10), T0)
    client2.execute(client2.last_ref(), price=100.0)
    (fill2,) = broker2.fills(T1)
    reborn2 = IbkrBroker(client2, FakeCosts(), make_settings(tmp_path / "b"))  # cae antes de apuntarlo
    reborn2.configure(allocated_capital=10_000.0, kill_switch_active=False)
    assert reborn2.fills(T1) == [fill2]
    reborn2.ack_fills()
    reborn3 = IbkrBroker(client2, FakeCosts(), make_settings(tmp_path / "b"))
    reborn3.configure(allocated_capital=10_000.0, kill_switch_active=False)
    assert reborn3.fills(T1) == []
    assert fill.quantity == fill2.quantity == 10


def test_orden_rechazada_que_ibkr_reabre_cuenta_como_viva(tmp_path: Path) -> None:
    """Un "Inactive" de IBKR (REJECTED aquí) puede volver a "Submitted": la orden vuelve a contar como viva y no se
    permite una segunda entrada en el mismo activo."""
    from core.contracts import Direction
    from execution.ibkr_client import OrderStatus
    from tests.helpers_execution import SPY, T0, make_broker, verdict

    broker, client = make_broker(tmp=tmp_path)
    broker.submit(verdict(SPY, Direction.LONG, 10), T0)
    ref = client.last_ref()
    client.finish(ref, OrderStatus.REJECTED)
    broker.fills(T1)
    assert SPY not in broker.pending_instruments()
    client.finish(ref, OrderStatus.SUBMITTED)
    broker.fills(T1)
    assert SPY in broker.pending_instruments()
    broker.submit(verdict(SPY, Direction.LONG, 10), T1)
    assert len(client.placed) == 1
