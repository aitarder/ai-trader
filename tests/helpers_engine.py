"""Ayudas para los tests de ``engine/``: velas sintéticas y objetos falsos que cumplen las interfaces de ``core/``.

Los módulos reales de riesgo, director y simulador (S1-S3) se prueban en sus bloques; aquí los falsos siguen
las reglas de sus docstrings lo justo para comprobar el cableado del motor.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from core.contracts import (
    AssetClass,
    Bar,
    Direction,
    Fill,
    Horizon,
    Instrument,
    LookAheadError,
    MarketEvent,
    PortfolioState,
    Position,
    RiskDecision,
    RiskVerdict,
    Signal,
    StopKind,
    TradeProposal,
)
from core.interfaces import BarReader
from data.store import BarStore, MemoryBackend, PointInTimeReader
from strategies.base_strategy import BaseStrategy, StrategyMetadata

T0 = datetime(2024, 1, 1, 21, 0, tzinfo=UTC)
DELAY = timedelta(hours=1)


def stock(symbol: str) -> Instrument:
    return Instrument(symbol, AssetClass.STOCK, exchange="NYSE")


def random_walk(n: int, *, seed: int, start: float = 100.0, drift: float = 0.0, vol: float = 0.015) -> list[float]:
    rng = random.Random(seed)
    closes = [start]
    for _ in range(n - 1):
        closes.append(closes[-1] * math.exp(drift + vol * rng.gauss(0.0, 1.0)))
    return closes


def make_bars(
    instrument: Instrument, closes: Sequence[float], *, start: datetime = T0, delay: timedelta = DELAY
) -> list[Bar]:
    """Velas diarias; open = cierre anterior × (1 + pequeño gap determinista); disponible ``delay`` tras el cierre."""
    bars: list[Bar] = []
    prev = closes[0]
    for i, close in enumerate(closes):
        ts = start + timedelta(days=i)
        open_ = prev * (1 + 0.001 * ((i % 3) - 1))
        high = max(open_, close) * 1.004
        low = min(open_, close) * 0.996
        bars.append(Bar(instrument, ts, ts + delay, open_, high, low, close, 1_000.0))
        prev = close
    return bars


def memory_reader(bars: Sequence[Bar]) -> PointInTimeReader:
    store = BarStore(MemoryBackend())
    store.write(bars)
    return PointInTimeReader(store)


def step_times(bars: Sequence[Bar], start: datetime | None = None) -> list[datetime]:
    """Reloj del backtest: cada instante en que se conoce una vela nueva."""
    times = sorted({b.available_at for b in bars})
    return [t for t in times if start is None or t >= start]


class FakeCosts:
    """Coste fijo de 1 + 0,1 % del valor."""

    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        return 1.0 + 0.001 * abs(quantity) * price


class FakeKillSwitch:
    """Cumple lo que el motor usa de ``risk.kill_switch.KillSwitch``."""

    def __init__(self) -> None:
        self._active = False
        self._reason = ""
        self._at: datetime | None = None
        self._invalid = False

    @property
    def invalid_state(self) -> bool:
        return self._active and self._invalid

    @property
    def active(self) -> bool:
        return self._active

    @property
    def reason(self) -> str:
        return self._reason

    def activate(self, reason: str, now: datetime, *, invalid_state: bool = False) -> None:
        if not self._active:
            self._active, self._reason, self._at = True, reason, now
            self._invalid = invalid_state

    def deactivate(self) -> None:
        self._active, self._reason, self._at = False, "", None
        self._invalid = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "active": self._active,
            "reason": self._reason,
            "activated_at": self._at.isoformat() if self._at else None,
            "invalid_state": self._invalid,
        }


class FakeSimBroker:
    """Simulador mínimo según el docstring de ``core.interfaces.Broker`` (ejecuta en la apertura siguiente)."""

    def __init__(self, reader: BarReader, costs: FakeCosts, cash: float) -> None:
        self.reader = reader
        self.costs = costs
        self.cash = cash
        self.qty: dict[Instrument, float] = {}
        self.avg: dict[Instrument, float] = {}
        self.pending: list[tuple[RiskVerdict, datetime]] = []
        self.submitted: list[tuple[RiskVerdict, datetime]] = []
        self.allocated = cash
        self.kill = False
        self.peak = cash
        self.day: Any = None
        self.day_start = cash
        self.configure_calls = 0

    def submit(self, verdict: RiskVerdict, now: datetime) -> None:
        self.submitted.append((verdict, now))
        if verdict.decision is not RiskDecision.BLOCK:
            self.pending.append((verdict, now))

    def fills(self, now: datetime) -> list[Fill]:
        out: list[Fill] = []
        still: list[tuple[RiskVerdict, datetime]] = []
        for verdict, sent in self.pending:
            inst = verdict.proposal.instrument
            bars = [b for b in self.reader.latest(inst, as_of=now, count=500) if b.timestamp > sent]
            if not bars:
                still.append((verdict, sent))
                continue
            bar = bars[0]
            current = self.qty.get(inst, 0.0)
            if verdict.proposal.direction is Direction.FLAT:
                q = -current
            elif verdict.proposal.direction is Direction.LONG:
                q = verdict.approved_quantity
            else:
                q = -verdict.approved_quantity
            if q == 0:
                continue
            cost = self.costs.estimate(inst, q, bar.open)
            self.cash -= q * bar.open + cost
            new = current + q
            if new == 0:
                self.qty.pop(inst, None)
                self.avg.pop(inst, None)
            else:
                self.avg[inst] = bar.open if current == 0 else self.avg[inst]
                self.qty[inst] = new
            out.append(Fill(inst, bar.timestamp, q, bar.open, cost))
        self.pending = still
        return out

    def configure(self, *, allocated_capital: float, kill_switch_active: bool) -> None:
        self.allocated = allocated_capital
        self.kill = kill_switch_active
        self.configure_calls += 1

    def state(self, now: datetime) -> PortfolioState:
        positions = []
        for inst, q in self.qty.items():
            last = self.reader.latest(inst, as_of=now, count=1)[-1].close
            positions.append(Position(inst, q, self.avg[inst], last))
        equity = self.cash + sum(p.quantity * p.last_price for p in positions)
        self.peak = max(self.peak, equity)
        if self.day != now.date():
            self.day = now.date()
            self.day_start = equity
        return PortfolioState(
            as_of=now,
            allocated_capital=self.allocated,
            cash=self.cash,
            equity=equity,
            peak_equity=self.peak,
            day_start_equity=self.day_start,
            positions=tuple(positions),
            kill_switch_active=self.kill,
        )


class FakeDirector:
    """Mayoría simple de votos; cierra con FLAT si la mayoría se vuelve en contra. Lee precios del lector."""

    def __init__(
        self, reader: BarReader, *, fraction: float = 0.005, stop: float = 0.05, stop_kind: StopKind = StopKind.FIXED
    ) -> None:
        self.reader = reader
        self.stop_kind = stop_kind
        self.fraction = fraction
        self.stop = stop
        self.calls: list[tuple[Instrument, datetime, PortfolioState]] = []

    def propose(
        self,
        instrument: Instrument,
        signals: Sequence[Signal],
        events: Sequence[MarketEvent],
        state: PortfolioState,
        now: datetime,
    ) -> TradeProposal | None:
        self.calls.append((instrument, now, state))
        self.reader.latest(instrument, as_of=now, count=20)  # como el director real (ATR)
        score = sum(
            (1 if s.direction is Direction.LONG else -1 if s.direction is Direction.SHORT else 0) * s.strength
            for s in signals
        ) / len(signals)
        position = next((p for p in state.positions if p.instrument == instrument and p.quantity != 0), None)
        if position is not None:
            against = score < -0.05 if position.quantity > 0 else score > 0.05
            if not against:
                return None
            return self._proposal(instrument, Direction.FLAT, signals, now, "votación en contra")
        if score > 0.05:
            return self._proposal(instrument, Direction.LONG, signals, now, f"puntuación {score:.2f}")
        if score < -0.05:
            return self._proposal(instrument, Direction.SHORT, signals, now, f"puntuación {score:.2f}")
        return None

    def _proposal(
        self, instrument: Instrument, direction: Direction, signals: Sequence[Signal], now: datetime, reason: str
    ) -> TradeProposal:
        return TradeProposal(
            instrument=instrument,
            created_at=now,
            direction=direction,
            probability=0.6,
            proposed_fraction=0.0 if direction is Direction.FLAT else self.fraction,
            stop_distance=0.0 if direction is Direction.FLAT else self.stop,
            contributing_signals=tuple(signals),
            reason=reason,
            stop_kind=self.stop_kind,
        )


class FakeRisk:
    """Reglas básicas de ``RiskVerdict``: FLAT cierra todo, kill-switch/SHORT bloquean, tamaño por stop y exposición."""

    def __init__(self, kill_switch: FakeKillSwitch, *, max_dd: float = 0.10, max_gross: float = 1.0) -> None:
        self.kill_switch = kill_switch
        self.max_dd = max_dd
        self.max_gross = max_gross
        self.calls: list[tuple[TradeProposal, PortfolioState, float]] = []

    def evaluate(self, proposal: TradeProposal, state: PortfolioState, price: float, now: datetime) -> RiskVerdict:
        self.calls.append((proposal, state, price))
        if state.drawdown >= self.max_dd - 1e-9:
            self.kill_switch.activate("drawdown", now)
        position = next((p for p in state.positions if p.instrument == proposal.instrument), None)
        if proposal.direction is Direction.FLAT:
            if position is None:
                return self._block(proposal, "nada que cerrar")
            q = abs(position.quantity)
            return RiskVerdict(
                proposal, RiskDecision.APPROVE, q, ("cierre",), FakeCosts().estimate(proposal.instrument, q, price)
            )
        if self.kill_switch.active or state.kill_switch_active:
            return self._block(proposal, "kill-switch")
        if proposal.direction is Direction.SHORT:
            return self._block(proposal, "cortos no permitidos")
        q = math.floor(state.allocated_capital * proposal.proposed_fraction / (price * proposal.stop_distance))
        gross = sum(abs(p.quantity) * p.last_price for p in state.positions)
        room = self.max_gross * state.allocated_capital - gross
        decision = RiskDecision.APPROVE
        if q * price > room:
            q = math.floor(max(0.0, room) / price)
            decision = RiskDecision.REDUCE
        if q <= 0:
            return self._block(proposal, "cantidad 0")
        return RiskVerdict(proposal, decision, float(q), ("ok",), FakeCosts().estimate(proposal.instrument, q, price))

    @staticmethod
    def _block(proposal: TradeProposal, reason: str) -> RiskVerdict:
        return RiskVerdict(proposal, RiskDecision.BLOCK, 0.0, (reason,), 0.0)


class ScriptedStrategy(BaseStrategy):
    """Vota lo que diga un guion por fecha de la última vela (para tests deterministas del motor)."""

    def __init__(self, strategy_id: str, script: dict[datetime, Direction], *, min_history: int = 1) -> None:
        super().__init__(
            StrategyMetadata(strategy_id, "test", Horizon.MEDIUM, "guion de test", min_history=min_history)
        )
        self.script = script
        self.seen: list[tuple[datetime, datetime]] = []  # (now, timestamp de la última vela)

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        last = bars[-1]
        self.seen.append((now, last.timestamp))
        direction = self.script.get(last.timestamp, Direction.FLAT)
        return Signal(
            self.strategy_id,
            instrument,
            now,
            direction,
            0.0 if direction is Direction.FLAT else 1.0,
            0.5,
            Horizon.MEDIUM,
            f"guion {direction.value}",
        )


class PeekingStrategy(BaseStrategy):
    """Estrategia tramposa: intenta leer velas posteriores al ahora con el lector compartido."""

    def __init__(self, reader: BarReader) -> None:
        super().__init__(StrategyMetadata("peek_v0", "test", Horizon.SHORT, "tramposa"))
        self.reader = reader

    def _generate(self, instrument: Instrument, bars: Sequence[Bar], now: datetime) -> Signal:
        self.reader.latest(instrument, as_of=now + timedelta(days=1), count=5)
        raise AssertionError("no debería llegar aquí")  # pragma: no cover


__all__ = ["LookAheadError"]
