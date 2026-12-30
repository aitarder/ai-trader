"""IbkrBroker tras un rato sin pasos: el reinicio diario de IB Gateway no debe hacer fallar el primer paso (29-12)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

import pytest

from execution.ibkr_broker import _IDLE_READS
from execution.ibkr_client import BrokerConnectionError
from tests.helpers_execution import T0, FakeIbkrClient, make_broker


@dataclass
class SleepyIbkr(FakeIbkrClient):
    """IB Gateway se reinicia mientras nadie lee la conexión (bolsa cerrada).

    Hasta la siguiente lectura (``pump``), ``is_connected()`` sigue diciendo que sí; al leer se ve el cierre. Cualquier
    otra petición antes de eso falla como en la Surface. ``read_fails``: la lectura misma falla al ver el cierre.
    ``backlog``: lecturas que hacen falta para pasar por los mensajes de la noche y llegar al cierre.
    """

    dead: bool = False
    read_fails: bool = False
    backlog: int = 0
    pumps: int = 0

    def restart_gateway(self) -> None:
        self.dead = True

    def pump(self) -> None:
        self.pumps += 1
        if self.dead and self.backlog:
            self.backlog -= 1
            return
        if self.dead:
            self.dead = False
            if self.read_fails:
                raise ConnectionError("Socket disconnect")
            self.connected = False
            return
        super().pump()

    def refresh(self) -> None:
        self._socket()
        super().refresh()

    def managed_accounts(self) -> list[str]:
        self._socket()
        return super().managed_accounts()

    def _socket(self) -> None:
        if self.dead:
            raise ConnectionError("Socket disconnect")


def test_reinicio_del_gateway_sin_pasos_se_nota_antes_del_primer_paso(caplog: pytest.LogCaptureFixture) -> None:
    client = SleepyIbkr()
    broker, _ = make_broker(client)
    broker.state(T0)
    assert client.connect_calls == 1
    client.restart_gateway()  # 06:15: el Gateway se reinicia y el motor espera con la bolsa cerrada
    with caplog.at_level("WARNING"):
        state = broker.state(T0 + timedelta(hours=8))  # primer paso de la sesión: no falla
    assert client.connect_calls == 2  # reconectó antes de pedir nada
    assert state.cash == pytest.approx(10_000.0)
    assert "conexión con IBKR perdida; reconectando" in caplog.text


def test_el_cierre_se_nota_aunque_haya_una_noche_de_mensajes_sin_leer() -> None:
    """Cada lectura trae solo una parte y el cierre va al final: con una sola, la conexión rota parecía viva."""
    client = SleepyIbkr(backlog=30)
    broker, _ = make_broker(client)
    broker.state(T0)
    client.restart_gateway()
    broker.state(T0 + timedelta(hours=8))
    assert client.connect_calls == 2


def test_si_la_lectura_misma_falla_tambien_reconecta(caplog: pytest.LogCaptureFixture) -> None:
    client = SleepyIbkr(read_fails=True)
    broker, _ = make_broker(client)
    broker.state(T0)
    client.restart_gateway()
    with caplog.at_level("WARNING"):
        broker.state(T0 + timedelta(hours=8))
    assert client.connect_calls == 2
    assert "rota al leerla" in caplog.text


def test_con_pasos_seguidos_no_lee_de_mas() -> None:
    """Cada 5 min (sesión normal) no hay lectura extra; solo tras más de 10 min sin pasos."""
    client = SleepyIbkr()
    broker, _ = make_broker(client)
    broker.state(T0)
    before = client.pumps
    broker.state(T0 + timedelta(minutes=5))
    per_step = client.pumps - before
    before = client.pumps
    broker.state(T0 + timedelta(minutes=30))
    assert client.pumps - before == per_step + _IDLE_READS
    assert client.connect_calls == 1  # con la conexión viva, leer no reconecta


def test_sin_la_lectura_previa_el_paso_fallaria() -> None:
    """Lo que pasaba antes del arreglo: con pasos seguidos (sin lectura previa), el cierre sin leer rompe el paso."""
    client = SleepyIbkr()
    broker, _ = make_broker(client)
    broker.state(T0)
    client.restart_gateway()
    with pytest.raises(Exception):  # noqa: B017 - el fallo concreto depende de qué petición tropiece primero
        broker.state(T0 + timedelta(minutes=5))
    broker.state(T0 + timedelta(minutes=10))  # y el siguiente reconecta, como el 29-12 a las 14:30:23
    assert client.connect_calls == 2


@dataclass
class MuteIbkr(FakeIbkrClient):
    """IB Gateway acepta la conexión y no contesta a nada más (30-12, al despertar): el cliente corta y desconecta."""

    mute: bool = False

    def refresh(self) -> None:
        if self.mute:
            self.connected = False
            raise BrokerConnectionError("IBKR no contesta en 30 s")
        super().refresh()


def test_un_gateway_que_no_contesta_hace_fallar_el_paso_y_el_siguiente_reconecta() -> None:
    client = MuteIbkr()
    broker, _ = make_broker(client)
    broker.state(T0)
    client.connected, client.mute = False, True  # el ordenador se suspende y, al volver, el Gateway está mudo
    with pytest.raises(BrokerConnectionError, match="no contesta"):
        broker.state(T0 + timedelta(hours=8))
    client.mute = False
    assert broker.state(T0 + timedelta(hours=8, minutes=5)).cash == pytest.approx(10_000.0)
    assert client.connect_calls == 3  # la primera, la muda y la nueva
