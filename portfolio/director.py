"""``VotingDirector``: el director de cartera v1 (bloque S2). Cumple ``core.interfaces.Director``.

Sin ML: fórmulas fijas con parámetros en ``config/portfolio.example.yaml``. Pasos (numerados como en TAREAS):

1–3. Votación con descuento por correlación (``portfolio.voting``) → puntuación en [−1, 1] y probabilidad de
     votación = 0,5 + 0,5·|puntuación|. Sentido = signo de la puntuación.
9.   Con posición abierta en el activo: si la puntuación va en contra MÁS ALLÁ de ``exit_threshold`` → FLAT
     (cerrar todo); en cualquier otro caso → ``None`` (no se amplía ni se da la vuelta sin cerrar antes).
7.   Sin posición: stop = ``atr_multiple`` × ATR(``atr_period``) / último cierre, entre ``min`` y ``max``.
4.   Monte Carlo (``portfolio.monte_carlo``) con los retornos recientes del activo, el horizonte de las señales
     (SHORT 5, MEDIUM 20, LONG 60 velas), ese stop y los costes de ida y vuelta.
8.   Costes con un ``CostEstimator`` sobre la cantidad que se propone = capital asignado × fracción / stop /
     precio (fracción recortada al ``risk_per_trade`` de ``risk/``), recortada al tope de exposición por activo
     de ``risk/`` y redondeada hacia abajo al paso de
     cantidad del activo (``risk.quantity``): lo que risk aprobaría de verdad. Si el redondeo la deja en 0, los
     costes se estiman sobre la cantidad sin redondear y es ``risk/`` quien bloquea y explica por qué. Como
     la fracción depende de la probabilidad y esta de los costes, se recalcula hasta que la fracción no baja
     más (máx. 20 vueltas; si no se estabiliza → ``None``).
5.   Probabilidad final = mín(votación, Monte Carlo). Si < ``min_probability`` → ``None``.
6.   ``proposed_fraction`` = ``base_risk`` × clip((p − min) / (full − min), 0, 1). Si sale 0 → ``None`` (riesgo
     bloquearía una cantidad nula).
10.  ``events`` se ignoran en v1.

Point-in-time: una señal con ``generated_at`` posterior a ``now`` o una vela con ``available_at`` posterior a
``now`` lanzan ``LookAheadError``. Determinista: misma entrada → misma propuesta. La semilla del Monte Carlo se
deriva de (semilla de config, símbolo, ``now``): reproducible, pero cada decisión remezcla distinto, así que el
error de muestreo no es el mismo en todas.
Si no hay velas suficientes para el ATR o para el Monte Carlo, o la última vela tiene más de ``max_bar_age_days``
días, no se propone nada (no se puede contrastar). La salida con posición abierta no depende de las velas.
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import datetime, timedelta

from core.contracts import (
    Direction,
    Horizon,
    Instrument,
    LookAheadError,
    MarketEvent,
    PortfolioState,
    Signal,
    TradeProposal,
)
from core.interfaces import BarReader, CostEstimator
from portfolio.monte_carlo import MonteCarloResult, simple_returns, simulate
from portfolio.params import PortfolioParams, load_params
from portfolio.stops import stop_distance
from portfolio.voting import VoteTally, tally
from risk.quantity import QuantityRules

_MAX_SIZING_ROUNDS = 20
_HORIZON_ORDER = {Horizon.SHORT: 0, Horizon.MEDIUM: 1, Horizon.LONG: 2}


def _path_seed(seed: int, instrument: Instrument, now: datetime) -> int:
    """Semilla estable (no usa ``hash()``, que cambia entre ejecuciones de Python)."""
    key = f"{seed}|{instrument.asset_class.value}|{instrument.symbol}|{now.isoformat()}".encode()
    return int.from_bytes(hashlib.sha256(key).digest()[:8], "big")


class VotingDirector:
    """Votación ponderada por correlación + contraste con Monte Carlo → ``TradeProposal`` o ``None``."""

    def __init__(
        self,
        reader: BarReader,
        costs: CostEstimator,
        params: PortfolioParams | None = None,
        quantity_rules: QuantityRules | None = None,
        *,
        allow_short: bool = True,
    ) -> None:
        """``allow_short=False`` (el motor pasa el ``allow_short`` de ``config/risk_limits``): una entrada SHORT no
        se propone, porque ``risk/`` la bloquearía igual, y así no se gasta un Monte Carlo en ella. Los cierres
        (FLAT) no cambian."""
        self.reader = reader
        self.costs = costs
        self.params = params if params is not None else load_params()
        self.quantity_rules = quantity_rules if quantity_rules is not None else QuantityRules.from_config()
        self.allow_short = allow_short

    # --- interfaz Director -------------------------------------------------------------------------------------

    def propose(
        self,
        instrument: Instrument,
        signals: Sequence[Signal],
        events: Sequence[MarketEvent],
        state: PortfolioState,
        now: datetime,
    ) -> TradeProposal | None:
        del events  # v1: los eventos se ignoran (paso 10)
        self._check_signals(instrument, signals, now)
        votes = tally(signals, self.params.correlation_groups)
        position = sum(p.quantity for p in state.positions if p.instrument == instrument)
        if position != 0:
            return self._manage_open(instrument, signals, votes, position, now)
        return self._consider_entry(instrument, signals, votes, state, now)

    # --- pasos -------------------------------------------------------------------------------------------------

    @staticmethod
    def _check_signals(instrument: Instrument, signals: Sequence[Signal], now: datetime) -> None:
        for s in signals:
            if s.instrument != instrument:
                raise ValueError(f"señal de {s.strategy_id} para {s.instrument.symbol}, no para {instrument.symbol}")
            if s.generated_at > now:
                raise LookAheadError(f"señal de {s.strategy_id} fechada en el futuro ({s.generated_at.isoformat()})")

    def _manage_open(
        self, instrument: Instrument, signals: Sequence[Signal], votes: VoteTally, position: float, now: datetime
    ) -> TradeProposal | None:
        against = -votes.score if position > 0 else votes.score
        if against <= self.params.exit_threshold:
            return None
        side = "larga" if position > 0 else "corta"
        return TradeProposal(
            instrument=instrument,
            created_at=now,
            direction=Direction.FLAT,
            probability=votes.probability,
            proposed_fraction=0.0,
            stop_distance=0.0,
            contributing_signals=tuple(signals),
            reason=(
                f"cerrar posición {side}: la votación se vuelve en contra (puntuación {votes.score:+.3f}, "
                f"umbral de salida {self.params.exit_threshold:.2f})"
            ),
        )

    def _consider_entry(
        self,
        instrument: Instrument,
        signals: Sequence[Signal],
        votes: VoteTally,
        state: PortfolioState,
        now: datetime,
    ) -> TradeProposal | None:
        p = self.params
        direction = votes.direction
        # Atajo equivalente al paso 5: si la votación ya no llega, el mínimo tampoco llegará.
        if direction is Direction.FLAT or votes.probability < p.min_probability:
            return None
        if direction is Direction.SHORT and not self.allow_short:
            return None  # risk/ la bloquearía: no se calcula el Monte Carlo

        bars = self.reader.latest(instrument, as_of=now, count=max(p.mc_lookback + 1, p.atr_period + 1))
        if any(b.available_at > now for b in bars):
            raise LookAheadError(f"el lector devolvió velas de {instrument.symbol} posteriores a {now.isoformat()}")
        returns = simple_returns(bars)[-p.mc_lookback :] if len(bars) > 1 else []
        if len(bars) < p.atr_period + 1 or len(returns) < p.mc_min_returns:
            return None
        if now - bars[-1].timestamp > timedelta(days=p.max_bar_age_days):
            return None  # datos parados: el precio y el ATR ya no describen el mercado

        stop = stop_distance(bars, period=p.atr_period, multiple=p.atr_multiple, minimum=p.stop_min, maximum=p.stop_max)
        price = bars[-1].close
        horizon = self._horizon(signals, direction)
        # Los costes dependen del tamaño (comisión mínima) y el tamaño depende de la probabilidad, que depende de
        # los costes: se empieza con el tamaño máximo (base_risk) y se repite con el tamaño resultante hasta que
        # no cambia. El tamaño solo puede bajar en cada vuelta, así que converge (o acaba en None).
        fraction = p.base_risk
        for _ in range(_MAX_SIZING_ROUNDS):
            risked = min(fraction, p.max_risk_per_trade)  # risk/ recorta la fracción a su risk_per_trade
            notional = min(risked / stop, p.max_exposure) * state.allocated_capital
            quantity = self.quantity_rules.round_down(instrument, notional / price)
            if quantity > 0:
                notional = quantity * price
            # Ida y vuelta = una compra (con impuesto de compra, si lo hay) + una venta, sea largo o corto (S8).
            units = notional / price
            round_trip = self.costs.estimate(instrument, units, price) + self.costs.estimate(instrument, -units, price)
            cost_fraction = round_trip / notional
            mc = simulate(
                returns,
                direction=direction,
                horizon=p.mc_horizons[horizon],
                stop_distance=stop,
                cost_fraction=cost_fraction,
                n_paths=p.mc_paths,
                seed=_path_seed(p.mc_seed, instrument, now),
            )
            probability = min(votes.probability, mc.probability)
            scale = (probability - p.min_probability) / (p.full_probability - p.min_probability)
            new_fraction = p.base_risk * min(1.0, max(0.0, scale))
            if probability < p.min_probability or new_fraction <= 0:
                return None
            if new_fraction >= fraction * (1 - 1e-9):
                break
            fraction = new_fraction
        else:
            return None  # no se estabiliza: mejor no operar que operar con costes mal estimados
        return TradeProposal(
            instrument=instrument,
            created_at=now,
            direction=direction,
            probability=probability,
            proposed_fraction=min(fraction, new_fraction),
            stop_distance=stop,
            contributing_signals=tuple(signals),
            reason=self._reason(direction, votes, mc, horizon, stop, cost_fraction),
        )

    @staticmethod
    def _horizon(signals: Sequence[Signal], direction: Direction) -> Horizon:
        """Horizonte con más peso (Σ strength × confidence) entre las señales a favor; empate → el más largo."""
        weights: dict[Horizon, float] = {}
        for s in signals:
            if s.direction is direction:
                weights[s.horizon] = weights.get(s.horizon, 0.0) + s.strength * s.confidence
        if not weights:
            return Horizon.MEDIUM
        return max(weights, key=lambda h: (weights[h], _HORIZON_ORDER[h]))

    @staticmethod
    def _reason(
        direction: Direction, votes: VoteTally, mc: MonteCarloResult, horizon: Horizon, stop: float, cost: float
    ) -> str:
        groups = ", ".join(f"{'+'.join(g.strategies)}={g.vote:+.2f}×{g.weight:.2f}" for g in votes.groups)
        return (
            f"{direction.value}: votación {votes.score:+.3f} → p={votes.probability:.3f} [{groups}]; "
            f"Monte Carlo {horizon.value} p={mc.probability:.3f} (media {mc.mean_return:+.2%}, "
            f"stop {mc.stop_rate:.0%} de caminos); stop {stop:.2%}; costes ida y vuelta {cost:.3%}"
        )
