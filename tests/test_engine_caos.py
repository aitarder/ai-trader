"""El motor entero con IBKR portándose mal: varios activos, stops, salidas parciales, botón de parada y apagones.

Como ``test_execution_ibkr_caos.py``, pero con el motor de verdad encima del broker de verdad: se va la luz en cualquier
petición o justo después de guardar, se corta la conexión, IBKR rechaza o ejecuta a trozos y el motor vuelve a arrancar
desde lo que dejó en disco. Pase lo que pase, al asentarse todo cuadra: el diario, el motor, el libro e IBKR.
"""

from __future__ import annotations

import math
import os
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.contracts import (
    AssetClass,
    Bar,
    Direction,
    Instrument,
    PortfolioState,
    RiskDecision,
    RiskVerdict,
    Signal,
    StopKind,
    TradeProposal,
)
from engine.clock import GuardedReader
from engine.journal import MemoryJournal
from engine.runner import Engine, EngineConfig
from execution.ibkr_broker import IbkrBroker
from execution.ibkr_client import BrokerError
from portfolio.trade_plan import PartialExit, TradePlan
from tests.helpers_caos import STOPS, ChaoticIbkr, PowerCutError
from tests.helpers_engine import T0, FakeCosts, FakeDirector, FakeKillSwitch, ScriptedStrategy, memory_reader
from tests.helpers_execution import IGNORED, make_broker, surface_account

SPY = Instrument("SPY", AssetClass.ETF)
AAPL = Instrument("AAPL", AssetClass.STOCK)
MSFT = Instrument("MSFT", AssetClass.STOCK)
UNIVERSE = (SPY, AAPL, MSFT)
FRAME = timedelta(minutes=15)
MINUTE = timedelta(minutes=1)
STOP = 0.03


def key(instrument: Instrument) -> str:
    return f"STK:{instrument.symbol}:USD"


class Director(FakeDirector):
    """Sigue la votación y prepara, con cada entrada, la salida de la mitad a +1R (como el de verdad)."""

    def __init__(self, reader: GuardedReader, rng: random.Random) -> None:
        super().__init__(reader, stop=STOP)
        self.rng = rng
        self.plans: dict[Instrument, TradePlan] = {}

    def propose(
        self,
        instrument: Instrument,
        signals: Any,
        events: Any,
        state: PortfolioState,
        now: datetime,
    ) -> TradeProposal | None:
        self.stop_kind = self.rng.choice([StopKind.FIXED, StopKind.TRAILING])
        proposal = super().propose(instrument, signals, events, state, now)
        if proposal is not None and proposal.direction is not Direction.FLAT:
            entry = self.reader.latest(instrument, as_of=now, count=1)[-1].close
            sign = 1 if proposal.direction is Direction.LONG else -1
            self.plans[instrument] = TradePlan(
                instrument=instrument,
                created_at=now,
                direction=proposal.direction,
                entry=entry,
                stop=entry * (1 - sign * STOP),
                target=entry * (1 + sign * 3 * STOP),
                stop_distance=STOP,
                target_distance=3 * STOP,
                cost_fraction=0.001,
                reward_risk=2.9,
                partials=(PartialExit(at_price=entry * (1 + sign * STOP), at_r=1.0, close_fraction=0.5),),
                move_stop_to_breakeven=True,
                trail_after_partial=True,
            )
        return proposal


class Risk:
    """Aprueba entradas pequeñas en los dos sentidos y cierra siempre; el botón de parada bloquea las entradas."""

    def __init__(self, kill_switch: FakeKillSwitch) -> None:
        self.kill_switch = kill_switch

    def evaluate(self, proposal: TradeProposal, state: PortfolioState, price: float, now: datetime) -> RiskVerdict:
        held = next((abs(p.quantity) for p in state.positions if p.instrument == proposal.instrument), 0.0)
        closing = proposal.direction is Direction.FLAT
        quantity = held if closing else float(math.floor(1_500 / price))
        if quantity <= 0 or (self.kill_switch.active and not closing):
            return RiskVerdict(proposal, RiskDecision.BLOCK, 0.0, ("no",), 0.0)
        costs = FakeCosts().estimate(proposal.instrument, quantity, price)
        return RiskVerdict(proposal, RiskDecision.APPROVE, quantity, ("ok",), costs)


@dataclass
class World:
    """Tres activos con velas de 15 minutos; el motor da un paso al salir la vela y otros dos hasta la siguiente."""

    seed: int
    path: Path
    nights: float = 0.0  # probabilidad de que, al volver a conectar, ya sea otro día
    bars: int = 70
    warmup: int = 20
    client: ChaoticIbkr = field(init=False)
    engine: Engine = field(init=False)
    journal: MemoryJournal = field(default_factory=MemoryJournal)
    cuts: int = 0  # apagones

    def __post_init__(self) -> None:
        self.rng = rng = random.Random(self.seed)
        self.closes = {i: [100.0] for i in UNIVERSE}
        for path in self.closes.values():
            for _ in range(self.warmup + self.bars):
                path.append(path[-1] * math.exp(rng.gauss(0.0, 0.012)))
        self.reader = memory_reader([bar for i in UNIVERSE for bar in self._bars(i)])
        self.votes = {
            (i, T0 + n * FRAME): rng.choice([Direction.LONG, Direction.SHORT, Direction.FLAT, Direction.FLAT])
            for i in UNIVERSE
            for n in range(self.warmup + self.bars + 1)
        }
        prices = {key(i): 100.0 for i in UNIVERSE}
        self.client = ChaoticIbkr(rng=rng, prices=prices, power_cuts=0.002, nights=self.nights)
        surface_account(self.client)
        self.start()

    def _bars(self, instrument: Instrument) -> list[Bar]:
        out = []
        path = self.closes[instrument]
        for n, close in enumerate(path):
            at, open_ = T0 + n * FRAME, path[max(0, n - 1)]
            high, low = max(open_, close), min(open_, close)
            out.append(Bar(instrument, at, at + MINUTE, open_, high, low, close, 1_000.0))
        return out

    def start(self) -> None:
        """Arranca el motor desde lo que haya en disco, con una conexión nueva."""
        self.client.connected = False
        broker, _ = make_broker(
            self.client,
            tmp=self.path,
            universe=UNIVERSE,
            protective_stops=True,
            entry_fill_wait_s=2.0,
            ignore_symbols=IGNORED,
            configure=False,
        )
        broker._sleep = self.client.wait
        broker._save = self._cut_after(broker._save)  # type: ignore[method-assign]
        reader = GuardedReader(self.reader)
        kill = FakeKillSwitch()
        self.engine = Engine(
            reader=reader,
            universe=UNIVERSE,
            strategies=[_Votes(self)],
            director=Director(reader, self.rng),
            risk=Risk(kill),
            broker=broker,
            journal=self.journal,
            kill_switch=kill,
            allocated_capital=10_000.0,
            mode="paper",
            config=EngineConfig(lookback_bars=20, reentry_cooldown_hours=0.5, state_path=self.path / "state.json"),
        )
        self.engine._save = self._cut_after(self.engine._save)  # type: ignore[method-assign]

    def _cut_after(self, save: Callable[[], None]) -> Callable[[], None]:
        def wrapped() -> None:
            save()
            self.client._power()

        return wrapped

    @property
    def broker(self) -> IbkrBroker:
        assert isinstance(self.engine.broker, IbkrBroker)
        return self.engine.broker

    def step(self, now: datetime) -> None:
        client = self.client
        client.now = now
        client.trade()
        client.late.clear()
        try:
            self.engine.step(now)
        except BrokerError:
            pass  # el bucle lo apunta y sigue con el paso siguiente
        except PowerCutError:
            self.cuts += 1
            self.start()

    def run(self) -> None:
        for n in range(self.warmup, self.warmup + self.bars):
            opened = T0 + n * FRAME + MINUTE
            for i in UNIVERSE:
                self.client.prices[key(i)] = self.closes[i][n]
            self._people()
            self.step(opened)
            if self.rng.random() < 0.15:
                self.client.calm = True
                for m in range(1, 9):
                    self.step(opened + m * MINUTE)
                self.check()
                self.client.calm = False
            else:
                self.step(opened + 5 * MINUTE)
            self.step(opened + 10 * MINUTE)

    def _people(self) -> None:
        """Lo que hace una persona (o el sistema) entre paso y paso."""
        luck = self.rng.random()
        if luck < 0.05:
            self.start()
        elif luck < 0.10:
            self.client.connected = False
        elif luck < 0.12 and not self.engine.kill_switch.active:
            self._button(lambda now: self.engine.activate_kill_switch("prueba", now))
        elif luck < 0.30 and self.engine.kill_switch.active:
            self._button(lambda now: self.engine.deactivate_kill_switch(now, "prueba"))

    def _button(self, press: Callable[[datetime], None]) -> None:
        try:
            press(self.client.now)
        except BrokerError:
            pass
        except PowerCutError:
            self.cuts += 1
            self.start()

    def check(self) -> None:
        """Con todo asentado, el diario, el motor, el libro e IBKR cuentan lo mismo."""
        engine, broker, client = self.engine, self.broker, self.client
        held = {i: client.quantity(key(i)) for i in UNIVERSE if client.quantity(key(i))}
        assert broker.halted_reason is None
        assert not engine.pending
        if engine.kill_switch.active:
            assert not held  # parar todo cierra todas las posiciones
        alive = {(o.request.contract.symbol, o.request.order_type in STOPS): o for o in client.alive()}
        assert len(alive) == len(client.alive())
        assert {k: o.request.quantity - o.filled for k, o in alive.items()} == {
            (i.symbol, True): abs(q) for i, q in held.items()
        }
        sides = {i: Direction.LONG if q > 0 else Direction.SHORT for i, q in held.items()}
        assert {i: stop.direction for i, stop in engine.stops.items()} == sides
        booked = {i: sum(f.quantity for f in self.journal.fills if f.instrument == i) for i in UNIVERSE}
        assert {i: q for i, q in booked.items() if abs(q) > 1e-9} == pytest.approx(held)
        ledger = {i: t.quantity for i, t in engine.ledger._open.items()}
        assert ledger == pytest.approx(held)
        notes = [n.message for n in self.journal.notes]
        assert not [n for n in notes if "orden manual" in n or "sin stop conocido" in n]


class _Votes(ScriptedStrategy):
    """Vota lo que toque a cada activo y vela (siempre lo mismo, también tras un reinicio)."""

    def __init__(self, world: World) -> None:
        super().__init__("azar", {})
        self.world = world

    def _generate(self, instrument: Instrument, bars: Any, now: datetime) -> Signal:
        self.script = {bars[-1].timestamp: self.world.votes[instrument, bars[-1].timestamp]}
        return super()._generate(instrument, bars, now)


@pytest.fixture(autouse=True)
def quick_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Guardan decenas de miles de veces, y esperar cada vez al disco (``fsync``) son muchos minutos en Windows. Aquí
    los apagones son una excepción: lo ya escrito sigue en el archivo con ``fsync`` o sin él."""
    monkeypatch.setattr(os, "fsync", lambda fd: None)


@pytest.mark.parametrize("seed", range(20))
def test_pase_lo_que_pase_el_motor_el_diario_y_ibkr_acaban_contando_lo_mismo(seed: int, tmp_path: Path) -> None:
    world = World(seed, tmp_path)
    world.run()
    assert world.journal.fills


@pytest.mark.parametrize("seed", range(20))
def test_y_aunque_vuelva_otro_dia_e_ibkr_ya_no_cuente_lo_que_se_ejecuto(seed: int, tmp_path: Path) -> None:
    world = World(seed, tmp_path, nights=0.7)
    world.run()
    assert world.journal.fills
