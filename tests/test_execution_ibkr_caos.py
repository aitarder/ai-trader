"""Órdenes, stops y reinicios con IBKR portándose mal: secuencias al azar (semilla fija) y lo que nunca puede pasar.

Cada semilla mezcla entradas, salidas parciales, cierres y stops que saltan con cortes de conexión (también justo al
enviar), apagones, reinicios, rechazos, ejecuciones a trozos, avisos que llegan tarde y cancelaciones que tardan o se
pierden. Los demás tests prueban cada caso por separado; este prueba las mezclas que a nadie se le ocurren.
"""

from __future__ import annotations

import math
import os
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import Direction, StopKind
from core.stops import TrailTighten
from execution.ibkr_broker import IbkrBroker
from execution.ibkr_client import BrokerError
from tests.helpers_caos import STOPS, ChaoticIbkr, PowerCutError
from tests.helpers_execution import IGNORED, SPY, T0, make_broker, surface_account, verdict

STEP = timedelta(minutes=5)  # como el motor
KEY = "STK:SPY:USD"
ACTIONS = ["entrada", "entrada", "entrada", "parcial", "cierre", "corte", "reinicio", "nada", "nada", "nada"]


@dataclass
class Session:
    """El motor visto desde el broker: pide cosas, recoge ejecuciones y a veces se cae y vuelve a arrancar."""

    client: ChaoticIbkr
    path: Path
    broker: IbkrBroker = field(init=False)
    delivered: float = 0.0  # suma de lo que ha llegado al motor
    must_close: bool = False  # hay un cierre decidido que aún no ha aceptado el broker
    partials: int = 0  # salidas parciales pedidas
    now: datetime = T0

    def __post_init__(self) -> None:
        self.start()

    def start(self) -> None:
        self.client.connected = False  # la conexión muere con el proceso
        self.broker, _ = make_broker(
            self.client, tmp=self.path, protective_stops=True, entry_fill_wait_s=2.0, ignore_symbols=IGNORED
        )
        self.broker._sleep = self.client.wait

    def step(self, action: str) -> None:
        self.now += STEP
        client = self.client
        client.now = self.now
        if not client.calm:
            client.prices[KEY] *= math.exp(client.rng.gauss(0.0, 0.02))
        client.trade()  # entre paso y paso el mercado también se mueve, haya o no conexión
        client.late.clear()  # y ningún aviso tarda cinco minutos en llegar
        try:
            self._collect()
            self._act("cierre" if self.must_close else action)
            self.broker.state(self.now)
        except BrokerError:
            pass  # el motor apunta el rechazo o el corte y lo reintenta en el paso siguiente
        except PowerCutError:
            self.start()

    def _collect(self) -> None:
        batch = self.broker.fills(self.now)
        if not self.client.calm and batch and self.client.rng.random() < 0.1:
            self.start()  # se cae con las ejecuciones en la mano: al volver tienen que llegar otra vez
            batch = self.broker.fills(self.now)
        self.delivered += sum(f.quantity for f in batch)
        self.broker.ack_fills()

    def _act(self, action: str) -> None:
        held, rng = self.client.quantity(KEY), self.client.rng
        if action == "entrada" and not held:
            side = rng.choice([Direction.LONG, Direction.SHORT])
            kind = rng.choice([StopKind.FIXED, StopKind.TRAILING])
            self.broker.submit(verdict(SPY, side, rng.randint(1, 20), at=self.now, stop_kind=kind), self.now)
        elif action == "parcial" and abs(held) >= 2:
            self.broker.trail_stop(SPY)
            self.broker.tighten_trail(SPY, TrailTighten())
            part = rng.randint(1, int(abs(held)) - 1)
            self.partials += 1
            self.broker.submit_partial(verdict(SPY, Direction.FLAT, part, at=self.now), self.now)
        elif action == "cierre":
            self.must_close = True
            self.broker.submit(verdict(SPY, Direction.FLAT, max(1.0, abs(held)), at=self.now), self.now)
            self.must_close = False
        elif action == "corte":
            self.client.connected = False
        elif action == "reinicio":
            self.start()


@pytest.fixture(autouse=True)
def quick_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guardan decenas de miles de veces, y esperar cada vez al disco (``fsync``) son muchos minutos en Windows. Aquí
    los apagones son una excepción: lo ya escrito sigue en el archivo con ``fsync`` o sin él."""
    monkeypatch.setattr(os, "fsync", lambda fd: None)


@pytest.mark.parametrize("seed", range(25))
def test_pase_lo_que_pase_hay_un_stop_por_toda_la_posicion_y_solo_uno(seed: int, tmp_path: Path) -> None:
    _live(seed, tmp_path)


@pytest.mark.parametrize("seed", range(25))
def test_y_aunque_vuelva_otro_dia_e_ibkr_ya_no_cuente_lo_que_se_ejecuto(seed: int, tmp_path: Path) -> None:
    _live(seed, tmp_path, nights=0.5)


def _live(seed: int, path: Path, nights: float = 0.0) -> None:
    rng = random.Random(seed)
    client = ChaoticIbkr(rng=rng, prices={KEY: 100.0}, power_cuts=0.005, nights=nights)
    surface_account(client)
    run = Session(client, path)
    for _ in range(80):
        run.step(rng.choice(ACTIONS))
        if rng.random() < 0.9:
            continue
        client.calm = True  # con todo asentado, el libro y IBKR dicen lo mismo y la posición está protegida
        for _ in range(6):
            run.step("nada")
        broker, held = run.broker, client.quantity(KEY)
        assert broker.halted_reason is None
        assert sum(1 for o in broker._ledger.orders.values() if o.partial and o.executed > 0) <= run.partials
        assert run.delivered == pytest.approx(held)
        assert sum(p.quantity for p in broker.state(run.now).positions) == pytest.approx(held)
        alive = [(o.request.order_type in STOPS, o.request.quantity - o.filled) for o in client.alive()]
        assert alive == ([(True, abs(held))] if held else [])
        client.calm = False
    assert client.placed  # la mezcla ha pasado de verdad
