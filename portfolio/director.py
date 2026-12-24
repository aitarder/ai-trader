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
10.  v1 ignoraba los ``events``. v2 (S9) solo usa los de categoría ``regimen`` (C13): el último conocido en ``now``
     (más nuevo que ``regime.max_age_days``) multiplica el peso de cada estrategia y el ``base_risk``.
     S11: además ``portfolio.event_overlay`` (R1–R6 de I5) multiplica el ``base_risk`` de las entradas (0 → ``None``).
     Nunca afecta a la gestión de posiciones abiertas (FLAT).

Director v2 (S9), parámetros en ``config/portfolio.example.yaml``:
- Abstención (``abstain_zero_confidence``, DECISIÓN pendiente, por defecto desactivada): ver ``portfolio.voting``.
- Salida por tiempo: el director recuerda cada entrada que propone (fecha, horizonte, sentido y estrategias a
  favor). Con la posición abierta, si desde la entrada han pasado ``límite`` velas del activo o más y ninguna de
  esas estrategias sigue votando a favor → FLAT. ``límite`` = ``horizon_multiple`` × velas del horizonte, o el
  mayor ``max_holding_bars`` de las estrategias que abrieron. Si no conoce la entrada (p. ej. tras un reinicio sin
  ``from_dict``), cuenta desde la primera vez que ve la posición y mira todas las señales (lado prudente: sale más
  tarde, nunca antes). ``to_dict``/``from_dict`` guardan esa memoria.

Gestión profesional (S35, decisión #34 y #35; todo configurable en ``config/portfolio.example.yaml`` y apagado si la
config no lo trae):
- Presupuesto diario (``portfolio.trade_budget``): el director calcula cuántas entradas nuevas permite hoy según la
  ventaja neta de costes de sus operaciones ya cerradas (``update_outcomes``; solo pasado) y lo registra con su
  motivo en ``budget_log``. Pasado el presupuesto no propone más entradas (``last_skip_reason`` dice por qué). Los
  FLAT nunca cuentan. ``risk/`` tiene aparte un techo fijo (``max_trades_per_day``) que el presupuesto no supera.
- Plan por operación (``portfolio.trade_plan``): entrada, stop y objetivo en ``plans``; se rechaza la entrada si el
  beneficio esperado neto de costes es menor que ``min_reward_risk`` (2) veces el riesgo.
- Tamaño según volatilidad (el riesgo baja si la volatilidad reciente supera a la habitual), salidas parciales
  descritas en el plan, y no entrar si la orden se ejecutaría en la apertura (velas intradía, ``avoid_open``).

Point-in-time: una señal con ``generated_at`` posterior a ``now`` o una vela con ``available_at`` posterior a
``now`` lanzan ``LookAheadError``. Determinista: misma entrada → misma propuesta. La semilla del Monte Carlo se
deriva de (semilla de config, símbolo, ``now``): reproducible, pero cada decisión remezcla distinto, así que el
error de muestreo no es el mismo en todas.
Si no hay velas suficientes para el ATR o para el Monte Carlo, o la última vela tiene más de ``max_bar_age_days``
días, no se propone nada (no se puede contrastar). La salida con posición abierta no depende de las velas.
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from core.bars import usual_spacing
from core.contracts import (
    AssetClass,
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
from portfolio.event_overlay import EventOverlay, OverlayResult, load_event_overlay
from portfolio.market_context import market_type_label, market_type_multipliers, suggested_stop_distance
from portfolio.meta_label import MetaDecision, MetaFilter
from portfolio.monte_carlo import MonteCarloResult, simple_returns, simulate
from portfolio.params import PortfolioParams, load_params
from portfolio.stops import choose_stop_kind, stop_distance
from portfolio.strategy_bench import load_benched
from portfolio.strategy_selection import load_multipliers
from portfolio.trade_budget import BudgetDecision, TradeOutcome, compute_budget
from portfolio.trade_plan import TradePlan, build_plan, target_distance, volatility_scale
from portfolio.voting import VoteTally, tally
from risk.quantity import QuantityRules

_MAX_SIZING_ROUNDS = 20
_MAX_BUDGET_LOG = 500
_HORIZON_ORDER = {Horizon.SHORT: 0, Horizon.MEDIUM: 1, Horizon.LONG: 2}


@dataclass(frozen=True, slots=True)
class EntryMemory:
    """Lo que el director recuerda de una entrada para la salida por tiempo."""

    opened_at: datetime
    direction: Direction
    horizon: Horizon
    strategies: tuple[str, ...]  # estrategias que votaban a favor; () = desconocidas (cuentan todas)

    def to_dict(self) -> dict[str, Any]:
        return {
            "opened_at": self.opened_at.isoformat(),
            "direction": self.direction.value,
            "horizon": self.horizon.value,
            "strategies": list(self.strategies),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EntryMemory:
        return cls(
            datetime.fromisoformat(str(data["opened_at"])),
            Direction(data["direction"]),
            Horizon(data["horizon"]),
            tuple(str(s) for s in data["strategies"]),
        )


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
        overlay: EventOverlay | None = None,
        meta_filter: MetaFilter | None = None,
        strategy_state_path: Path | None = None,
        bench_path: Path | None = None,
    ) -> None:
        """``allow_short=False`` (el motor pasa el ``allow_short`` de ``config/risk_limits``): una entrada SHORT no
        se propone, porque ``risk/`` la bloquearía igual, y así no se gasta un Monte Carlo en ella. Los cierres
        (FLAT) no cambian."""
        self.reader = reader
        self.costs = costs
        self.params = params if params is not None else load_params()
        self.quantity_rules = quantity_rules if quantity_rules is not None else QuantityRules.from_config()
        self.allow_short = allow_short
        # C27: filtro de meta-labeling (opcional, apagado por defecto) y C28: multiplicadores por estrategia de un
        # archivo de estado (opcional). Sin ellos el director se comporta exactamente igual que antes.
        self.meta_filter = meta_filter
        self.meta_log: list[MetaDecision] = []
        self.strategy_state_path = strategy_state_path
        self._mult_cache: tuple[float, dict[str, float]] | None = None
        # Banquillo (portfolio/strategy_bench): estrategias en mala racha en real cuyo voto no cuenta. Solo paper/real.
        self.bench_path = bench_path
        self._bench_cache: tuple[float, frozenset[str]] | None = None
        self.last_benched: tuple[str, ...] = ()  # votos quitados en la última llamada a propose (para el «por qué»)
        # Ajuste por eventos (S11): sin él, se lee de config/portfolio (sección event_overlay).
        self.overlay = overlay if overlay is not None else load_event_overlay()
        self.last_overlay = OverlayResult(1.0, ())  # el último aplicado (para explicar un None por eventos)
        self._pending: dict[Instrument, EntryMemory] = {}  # entradas propuestas, aún sin posición
        self._open: dict[Instrument, EntryMemory] = {}  # entradas con posición abierta
        # --- S35: presupuesto diario y plan por operación ---
        self._outcomes: list[TradeOutcome] = []
        self._entries_day: date | None = None
        self._entries_today = 0
        self.budget_log: list[BudgetDecision] = []  # presupuesto de cada día (y cada cambio), con su motivo
        self.plans: dict[Instrument, TradePlan] = {}  # último plan propuesto por activo
        self.last_skip_reason: str | None = None  # por qué la última llamada a propose descartó una entrada
        self.last_market_type: str | None = (
            None  # S36: tipo de mercado aplicado en la última llamada (si la opción está activa)
        )

    # --- memoria de entradas (salida por tiempo) ---------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        """Memoria de entradas (y contador/registro del presupuesto diario), para que el motor la guarde."""
        return {
            "open": [{"instrument": _instrument_dict(i), **m.to_dict()} for i, m in self._open.items()],
            "pending": [{"instrument": _instrument_dict(i), **m.to_dict()} for i, m in self._pending.items()],
            "entries_today": {
                "day": None if self._entries_day is None else self._entries_day.isoformat(),
                "count": self._entries_today,
            },
            "budget_log": [b.to_dict() for b in self.budget_log[-_MAX_BUDGET_LOG:]],
        }

    def load_dict(self, data: Mapping[str, Any]) -> None:
        """Restaura lo guardado con ``to_dict``."""
        self._open = {_instrument_from(e["instrument"]): EntryMemory.from_dict(e) for e in data.get("open", [])}
        self._pending = {_instrument_from(e["instrument"]): EntryMemory.from_dict(e) for e in data.get("pending", [])}
        today = data.get("entries_today") or {}
        day = today.get("day")
        self._entries_day = None if day is None else date.fromisoformat(str(day))
        self._entries_today = int(today.get("count", 0))
        self.budget_log = [BudgetDecision.from_dict(b) for b in data.get("budget_log", [])]

    def update_outcomes(self, outcomes: Sequence[TradeOutcome]) -> None:
        """Operaciones cerradas del diario (netas de costes) con las que se mide la ventaja. Sustituye a las
        anteriores; el presupuesto solo usa las que ya estaban cerradas en ``now`` (point-in-time)."""
        self._outcomes = list(outcomes)

    def _budget_skip(self, now: datetime) -> str | None:
        """Motivo para no abrir más entradas hoy (``None`` si queda presupuesto o está desactivado)."""
        cfg = self.params.daily_budget
        if not cfg.enabled:
            return None
        decision = compute_budget(cfg, self._outcomes, now, self.params.hard_max_trades)
        last = self.budget_log[-1] if self.budget_log else None
        if last is None or (last.day, last.max_trades, last.reason) != (
            decision.day,
            decision.max_trades,
            decision.reason,
        ):
            self.budget_log.append(decision)
            del self.budget_log[:-_MAX_BUDGET_LOG]
        used = self._entries_today if self._entries_day == decision.day else 0
        if used >= decision.max_trades:
            return f"presupuesto diario agotado ({used}/{decision.max_trades} entradas hoy): {decision.reason}"
        return None

    def release_entry(self, instrument: Instrument, now: datetime) -> None:
        """Devuelve el hueco del presupuesto diario de una entrada que el motor descartó DESPUÉS de proponerla (pausa
        tras un stop, calendario con riesgo x0, bloqueo de ``risk/``): esa entrada nunca llegó a abrirse, así que no
        debe gastar ninguna de las del día (antes tres propuestas descartadas agotaban el presupuesto y el resto de
        activos se quedaba sin poder entrar)."""
        if self._entries_day == now.astimezone(UTC).date() and self._entries_today > 0:
            self._entries_today -= 1
        self._pending.pop(instrument, None)
        self.plans.pop(instrument, None)

    def _count_entry(self, now: datetime) -> None:
        day = now.astimezone(UTC).date()
        if self._entries_day != day:
            self._entries_day, self._entries_today = day, 0
        self._entries_today += 1

    # --- interfaz Director -------------------------------------------------------------------------------------

    def propose(
        self,
        instrument: Instrument,
        signals: Sequence[Signal],
        events: Sequence[MarketEvent],
        state: PortfolioState,
        now: datetime,
    ) -> TradeProposal | None:
        self._check_signals(instrument, signals, now)
        self.last_skip_reason = None
        benched = self.benched()
        self.last_benched = tuple(sorted(s.strategy_id for s in signals if s.strategy_id in benched))
        if self.last_benched:
            signals = [s for s in signals if s.strategy_id not in benched]
        regime = self._regime(events, now)
        multipliers = dict(self.params.regime_multipliers.get(regime, {}))
        self.last_market_type = None
        if self.params.market_type.enabled:  # S36: tipo de mercado (C30): pesan más las estrategias que encajan
            self.last_market_type = market_type_label(events, now, self.params.market_type)
            for strategy, mult in market_type_multipliers(self.last_market_type, self.params.market_type).items():
                multipliers[strategy] = multipliers.get(strategy, 1.0) * mult
        for strategy, mult in self._selection_multipliers().items():  # C28: validación continua
            multipliers[strategy] = multipliers.get(strategy, 1.0) * mult
        votes = tally(
            signals,
            self.params.correlation_groups,
            abstain_zero_confidence=self.params.abstain_zero_confidence,
            multipliers=multipliers,
        )
        position = sum(p.quantity for p in state.positions if p.instrument == instrument)
        if position != 0:
            return self._manage_open(instrument, signals, votes, position, now)
        self._open.pop(instrument, None)
        self.last_overlay = self.overlay.evaluate(events, instrument, now)
        if self.last_overlay.multiplier <= 0:
            return None  # un evento bloquea las entradas nuevas en este activo (motivo en last_overlay)
        proposal = self._consider_entry(instrument, signals, votes, state, now, regime, self.last_overlay)
        if proposal is not None:
            if self.last_market_type is not None:
                proposal = replace(proposal, reason=f"{proposal.reason}; mercado {self.last_market_type}")
            if self.meta_filter is not None:  # C27: antes del presupuesto, para que un descarte no gaste una entrada
                meta = self.meta_filter.evaluate(proposal)
                self.meta_log.append(meta)
                del self.meta_log[:-_MAX_BUDGET_LOG]
                if not meta.allowed:
                    self.last_skip_reason = meta.reason
                    self.plans.pop(instrument, None)
                    return None
                if meta.probability is not None:
                    proposal = replace(proposal, reason=f"{proposal.reason}; {meta.reason}")
            skip = self._budget_skip(now)
            if skip is not None:
                self.last_skip_reason = skip
                self.plans.pop(instrument, None)
                return None
            self._count_entry(now)
            favor = tuple(sorted(s.strategy_id for s in signals if s.direction is proposal.direction))
            horizon = self._horizon(signals, proposal.direction)
            self._pending[instrument] = EntryMemory(now, proposal.direction, horizon, favor)
        return proposal

    def benched(self) -> frozenset[str]:
        """Estrategias en el banquillo (archivo de ``portfolio.strategy_bench``), releído solo si cambia."""
        path = self.bench_path
        if path is None or not path.exists():
            return frozenset()
        mtime = path.stat().st_mtime
        if self._bench_cache is None or self._bench_cache[0] != mtime:
            self._bench_cache = (mtime, load_benched(path))
        return self._bench_cache[1]

    def _selection_multipliers(self) -> dict[str, float]:
        """Multiplicadores del archivo de estado de la validación continua (C28), releído solo si cambia."""
        path = self.strategy_state_path
        if path is None or not path.exists():
            return {}
        mtime = path.stat().st_mtime
        if self._mult_cache is None or self._mult_cache[0] != mtime:
            self._mult_cache = (mtime, load_multipliers(path))
        return self._mult_cache[1]

    def _regime(self, events: Sequence[MarketEvent], now: datetime) -> Direction:
        """Régimen vigente: el evento ``regimen`` más reciente conocido en ``now`` (sin ninguno → FLAT, neutral)."""
        latest: MarketEvent | None = None
        for e in events:
            if e.category != self.params.regime_category:
                continue
            if e.detected_at > now:
                raise LookAheadError(f"evento de régimen fechado en el futuro ({e.detected_at.isoformat()})")
            if latest is None or (e.detected_at, e.event_id) > (latest.detected_at, latest.event_id):
                latest = e
        if latest is None or now - latest.detected_at > timedelta(days=self.params.regime_max_age_days):
            return Direction.FLAT
        return latest.expected_direction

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
        side_dir = Direction.LONG if position > 0 else Direction.SHORT
        entry = self._open.get(instrument)
        if entry is None or entry.direction is not side_dir:
            pending = self._pending.pop(instrument, None)
            if pending is not None and pending.direction is side_dir:
                entry = pending
            else:  # entrada desconocida: se cuenta desde ahora y miran todas las señales (lado prudente)
                entry = EntryMemory(now, side_dir, self._horizon(signals, side_dir), ())
            self._open[instrument] = entry
        else:
            self._pending.pop(instrument, None)
        side = "larga" if position > 0 else "corta"
        against = -votes.score if position > 0 else votes.score
        if against <= self.params.exit_threshold:
            reason = self._time_exit(instrument, signals, entry, now)
            if reason is None:
                return None
            return TradeProposal(
                instrument=instrument,
                created_at=now,
                direction=Direction.FLAT,
                probability=votes.probability,
                proposed_fraction=0.0,
                stop_distance=0.0,
                contributing_signals=tuple(signals),
                reason=f"cerrar posición {side}: {reason}",
            )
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

    def _time_exit(
        self, instrument: Instrument, signals: Sequence[Signal], entry: EntryMemory, now: datetime
    ) -> str | None:
        """Motivo de la salida por tiempo, o ``None`` si aún no toca."""
        p = self.params
        if not p.time_exit_enabled or entry.opened_at >= now:
            return None
        openers = set(entry.strategies)
        relevant = [s for s in signals if not openers or s.strategy_id in openers]
        if any(s.direction is entry.direction and s.strength * s.confidence > 0 for s in relevant):
            return None  # las que abrieron siguen a favor
        limits = [p.max_holding_bars[sid] for sid in entry.strategies if sid in p.max_holding_bars]
        limit = max(limits) if limits else max(1, round(p.time_exit_multiple * p.mc_horizons[entry.horizon]))
        bars = self.reader.latest(instrument, as_of=now, count=limit + 1)
        if any(b.available_at > now for b in bars):
            raise LookAheadError(f"el lector devolvió velas de {instrument.symbol} posteriores a {now.isoformat()}")
        held = sum(1 for b in bars if b.timestamp > entry.opened_at)
        if held < limit:
            return None
        who = "+".join(entry.strategies) if entry.strategies else "ninguna estrategia"
        return (
            f"salida por tiempo: {held} velas desde la entrada ({entry.opened_at.date().isoformat()}, "
            f"horizonte {entry.horizon.value}, límite {limit}) y {who} ya no vota a favor"
        )

    def _consider_entry(
        self,
        instrument: Instrument,
        signals: Sequence[Signal],
        votes: VoteTally,
        state: PortfolioState,
        now: datetime,
        regime: Direction = Direction.FLAT,
        overlay: OverlayResult | None = None,
    ) -> TradeProposal | None:
        p = self.params
        event_mult = overlay.multiplier if overlay is not None else 1.0
        base_risk = p.base_risk * p.regime_base_risk.get(regime, 1.0) * event_mult
        if base_risk <= 0:
            return None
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
        stop_why_suggested = ""
        suggested = suggested_stop_distance(
            signals, direction, price, p.suggested_stop, minimum=p.stop_min, maximum=p.stop_max
        )
        if suggested is not None:  # S36: stop al otro lado del nivel clave (key_levels_v1) en vez del de ATR
            stop, stop_why_suggested = suggested
        horizon = self._horizon(signals, direction)
        # El marco, por la separación habitual: con las dos últimas velas, la primera de un lunes (la anterior es del
        # viernes) parecía diaria y se entraba en plena apertura.
        intraday = timedelta(0) < usual_spacing(bars) < timedelta(hours=20)
        # También con la hora de ahora: tras un corte, la vela de las 15:30 podía decidirse con la bolsa ya cerrada.
        if (
            p.avoid_open.enabled
            and intraday
            and any(p.avoid_open.fills_in_open_window(instrument, at) for at in (bars[-1].timestamp, now))
        ):
            self.last_skip_reason = (
                f"sin entrada: la orden se ejecutaría en la apertura (primeros {p.avoid_open.minutes} min de la "
                f"sesión o subasta de apertura); se espera a una vela posterior"
            )
            return None
        vol_scale, vol_note = volatility_scale(returns, p.vol_sizing)
        base_risk *= vol_scale
        # Los costes dependen del tamaño (comisión mínima) y el tamaño depende de la probabilidad, que depende de
        # los costes: se empieza con el tamaño máximo (base_risk) y se repite con el tamaño resultante hasta que
        # no cambia. El tamaño solo puede bajar en cada vuelta, así que converge (o acaba en None).
        fraction = base_risk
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
            # decisión #43: entre min_risk y base_risk (ambos escalados igual por régimen y eventos)
            floor = base_risk * (p.min_risk / p.base_risk)
            new_fraction = floor + (base_risk - floor) * min(1.0, max(0.0, scale))
            if probability < p.min_probability or new_fraction <= 0:
                return None
            if new_fraction >= fraction * (1 - 1e-9):
                break
            fraction = new_fraction
        else:
            return None  # no se estabiliza: mejor no operar que operar con costes mal estimados
        stop_kind, stop_why = choose_stop_kind(p.stop_policy, signals, direction, horizon)
        plan_note = ""
        if p.trade_plan.enabled:
            plan = build_plan(
                instrument,
                now,
                direction,
                price,
                stop,
                target_distance(returns, p.mc_horizons[horizon], p.trade_plan),
                cost_fraction,
                p.partial_exits,
            )
            if plan.reward_risk < p.trade_plan.min_reward_risk:
                self.last_skip_reason = (
                    f"sin entrada: beneficio esperado {plan.reward_risk:.2f} veces el riesgo, menos de las "
                    f"{p.trade_plan.min_reward_risk:g} exigidas ({plan.summary()})"
                )
                self.plans.pop(instrument, None)
                return None
            self.plans[instrument] = plan
            plan_note = f"; {plan.summary()}"
        elif p.partial_exits.enabled:
            # Sin plan completo (trade_plan apagado) hacían falta igualmente los niveles de salida parcial: antes no
            # se creaban y el parcial a +xR con stop a la entrada NUNCA saltaba aunque la config lo diera por activo.
            # Sin objetivo (distancia infinita) y sin filtro de beneficio/riesgo: las entradas no cambian.
            plan = build_plan(instrument, now, direction, price, stop, math.inf, cost_fraction, p.partial_exits)
            if plan.partials:
                self.plans[instrument] = plan
                plan_note = f"; {plan.partials_summary()}"
            else:
                self.plans.pop(instrument, None)
        return TradeProposal(
            instrument=instrument,
            created_at=now,
            direction=direction,
            probability=probability,
            proposed_fraction=min(fraction, new_fraction),
            stop_distance=stop,
            contributing_signals=tuple(signals),
            reason=self._reason(direction, votes, mc, horizon, stop, cost_fraction)
            + f"; {stop_why}"
            + (f"; {stop_why_suggested}" if stop_why_suggested else "")
            + plan_note
            + (f"; {vol_note}" if vol_note else "")
            + (f"; eventos: {'; '.join(overlay.reasons)}" if overlay is not None and overlay.reasons else ""),
            stop_kind=stop_kind,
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


def _instrument_dict(instrument: Instrument) -> dict[str, Any]:
    return {
        "symbol": instrument.symbol,
        "asset_class": instrument.asset_class.value,
        "currency": instrument.currency,
        "exchange": instrument.exchange,
    }


def _instrument_from(data: Mapping[str, Any]) -> Instrument:
    return Instrument(str(data["symbol"]), AssetClass(data["asset_class"]), str(data["currency"]), data["exchange"])
