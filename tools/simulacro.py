"""Simulacro de varios días de bolsa de EE. UU. con el MISMO camino que el motor en vivo (bloque E2E).

Para qué sirve: comprobar que, con una instalación NUEVA (los ``config/*.example.yaml`` tal cual, sin archivo de
aprobaciones), el bot opera solo y SÍ abre operaciones, y ver por qué no entra cuando no entra.

Qué usa (nada de atajos):
- ``engine.live.build_session`` → ``LiveSession.run_once`` → ``Engine.step``, con el director real (votación,
  Monte Carlo, presupuesto, plan, ``avoid_open``), ``risk/`` real e ``IbkrBroker`` real contra un cliente IBKR falso.
- Las velas son sintéticas (semilla fija) y se leen por el lector point-in-time del almacén: nada ve el futuro.
- El cliente falso hace de IBKR: ejecuta las órdenes de mercado al precio de la vela con deslizamiento, comisión de
  IBKR, y dispara los stops del broker (STP y TRAIL) con el máximo/mínimo de cada vela (con hueco si abre más allá).

Uso (desde la raíz del repo)::

    python -m tools.simulacro --dias 20 --escenario mixto --semilla 7
    python -m tools.simulacro --escenario bajista --dias 15
    python -m tools.simulacro --marco 1d --dias 120         # velas diarias, una decisión al día

Escenarios: ``mixto`` (tendencias, laterales, caídas y rebotes), ``alcista``, ``bajista``, ``lateral``.
"""

from __future__ import annotations

import argparse
import math
import random
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from core.config import load_config
from core.contracts import (
    Bar,
    DecisionRecord,
    Direction,
    Instrument,
    RiskDecision,
    Signal,
)
from data.config import load_data_config
from data.store import BarStore, MemoryBackend
from engine.journal import MemoryJournal
from engine.live import LiveConfig, LiveSession, build_session
from engine.runner import EngineConfig
from execution.settings import IbkrSettings
from tests.helpers_execution import ACCOUNT, FakeIbkrClient  # el mismo IBKR falso que usan los tests de execution/

MARGIN = timedelta(minutes=5)  # available_at = cierre de la vela + 5 min (como data/ con velas de 1 h)
SLIPPAGE = 0.0004  # deslizamiento adverso del mercado real, además del que estima el modelo de costes
CAPITAL = 10_000.0

SCENARIOS = ("mixto", "alcista", "bajista", "lateral")

# Cada activo: (beta al mercado, volatilidad diaria propia, deriva propia lenta por día, precio inicial).
ASSET_PROFILE: dict[str, tuple[float, float, float, float]] = {
    "SPY": (1.00, 0.0030, 0.0000, 470.0),
    "QQQ": (1.25, 0.0045, 0.0001, 400.0),
    "IWM": (1.15, 0.0070, 0.0000, 200.0),
    "EFA": (0.80, 0.0050, 0.0000, 78.0),
    "EEM": (0.75, 0.0065, 0.0000, 41.0),
    "TLT": (-0.25, 0.0060, 0.0000, 96.0),
    "GLD": (0.05, 0.0065, 0.0001, 185.0),
    "XLE": (0.85, 0.0110, 0.0000, 90.0),
    "XLF": (1.00, 0.0060, 0.0000, 38.0),
    "XLK": (1.30, 0.0050, 0.0001, 190.0),
}

# Forma intradía de la volatilidad (U): más movimiento en la primera y última hora.
INTRADAY_SHAPE = (1.6, 1.0, 0.8, 0.75, 0.8, 0.95, 1.2)


# --------------------------------------------------------------------------------------------- datos sintéticos


@dataclass(frozen=True, slots=True)
class Regime:
    name: str
    drift: float  # deriva diaria del mercado
    vol: float  # volatilidad diaria del mercado
    gap_vol: float  # volatilidad del hueco de apertura


REGIMES: dict[str, Regime] = {
    "tendencia_alcista": Regime("tendencia_alcista", 0.0030, 0.0075, 0.0020),
    "tendencia_bajista": Regime("tendencia_bajista", -0.0030, 0.0095, 0.0030),
    "lateral": Regime("lateral", 0.0000, 0.0060, 0.0015),
    "caida": Regime("caida", -0.0120, 0.0160, 0.0070),
    "rebote": Regime("rebote", 0.0070, 0.0120, 0.0040),
}

# Probabilidad de pasar de un régimen a otro cada día (el resto del tiempo se queda).
_MIXTO_STAY = {"tendencia_alcista": 0.93, "tendencia_bajista": 0.92, "lateral": 0.90, "caida": 0.80, "rebote": 0.82}
_MIXTO_NEXT = {
    "tendencia_alcista": {"lateral": 0.55, "tendencia_bajista": 0.25, "caida": 0.20},
    "tendencia_bajista": {"lateral": 0.40, "rebote": 0.40, "caida": 0.20},
    "lateral": {"tendencia_alcista": 0.45, "tendencia_bajista": 0.40, "caida": 0.15},
    "caida": {"rebote": 0.55, "tendencia_bajista": 0.30, "lateral": 0.15},
    "rebote": {"tendencia_alcista": 0.60, "lateral": 0.30, "tendencia_bajista": 0.10},
}


def regime_path(scenario: str, n_days: int, rng: random.Random) -> list[Regime]:
    """Un régimen de mercado por día de sesión."""
    if scenario not in SCENARIOS:
        raise ValueError(f"escenario desconocido: {scenario} (usa {', '.join(SCENARIOS)})")
    fixed = {"alcista": "tendencia_alcista", "bajista": "tendencia_bajista", "lateral": "lateral"}
    if scenario in fixed:
        base = REGIMES[fixed[scenario]]
        out = []
        for i in range(n_days):
            if scenario == "bajista" and i % 17 == 9:  # un par de caídas bruscas dentro de la tendencia bajista
                out.append(REGIMES["caida"])
            elif scenario == "alcista" and i % 19 == 11:
                out.append(REGIMES["lateral"])
            else:
                out.append(base)
        return out
    current = "lateral"
    out = []
    for _ in range(n_days):
        out.append(REGIMES[current])
        if rng.random() > _MIXTO_STAY[current]:
            options = _MIXTO_NEXT[current]
            current = rng.choices(list(options), weights=list(options.values()))[0]
    return out


def session_days(first: date, n_days: int) -> list[date]:
    """``n_days`` días de lunes a viernes a partir de ``first`` (los festivos no se conocen aquí, como en data/)."""
    out: list[date] = []
    day = first
    while len(out) < n_days:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


@dataclass(slots=True)
class SyntheticMarket:
    """Velas de 1 h (o diarias) de todo el universo, con semilla fija.

    Cada día: un régimen de mercado común (deriva, volatilidad, hueco de apertura) más, por activo, su beta, una
    deriva propia que persiste unos días (AR(1)) y ruido propio. Dentro del día la volatilidad tiene forma de U.
    """

    bars: dict[str, list[Bar]]
    days: list[date]
    regimes: list[Regime]
    frame: str

    def all_bars(self) -> list[Bar]:
        return [b for series in self.bars.values() for b in series]

    def times(self) -> list[datetime]:
        """Cierres de vela (iguales para todos los activos: misma sesión), en orden."""
        first = next(iter(self.bars.values()))
        return [b.timestamp for b in first]


def generate_market(
    universe: Sequence[Instrument],
    *,
    days: int,
    warmup_days: int,
    scenario: str = "mixto",
    seed: int = 7,
    frame: str = "1h",
    first_day: date = date(2026, 10, 26),
    change_after_day: int | None = None,
    alt_seed: int | None = None,
) -> SyntheticMarket:
    """Genera ``warmup_days + days`` sesiones. El calentamiento siempre es ``mixto``; el escenario vale para los
    ``days`` últimos días.

    ``change_after_day`` + ``alt_seed`` (solo para tests de fuga de futuro): a partir de ese día de la parte
    simulada, el azar sale de otra semilla; lo anterior es idéntico bit a bit.
    """
    if frame not in ("1h", "1d"):
        raise ValueError("frame debe ser '1h' o '1d'")
    data_cfg = load_data_config()
    all_days = session_days(first_day, warmup_days + days)
    rng_regime = random.Random(seed * 7919 + 1)
    regimes = regime_path("mixto", warmup_days, rng_regime) + regime_path(scenario, days, rng_regime)
    market_rng = random.Random(seed)
    asset_rng = {i.symbol: random.Random(seed * 1009 + k) for k, i in enumerate(universe)}
    alt_market = random.Random(alt_seed) if alt_seed is not None else None
    alt_assets = (
        {i.symbol: random.Random((alt_seed or 0) * 1009 + k) for k, i in enumerate(universe)}
        if alt_seed is not None
        else None
    )
    state = {
        i.symbol: {"price": ASSET_PROFILE.get(i.symbol, (1.0, 0.006, 0.0, 100.0))[3], "trend": 0.0} for i in universe
    }
    out: dict[str, list[Bar]] = {i.symbol: [] for i in universe}
    switched = False
    for d_index, (day, regime) in enumerate(zip(all_days, regimes, strict=True)):
        sim_day = d_index - warmup_days
        if change_after_day is not None and alt_market is not None and sim_day >= change_after_day and not switched:
            market_rng, asset_rng, switched = alt_market, alt_assets or asset_rng, True
        mkt_gap = market_rng.gauss(0.0, regime.gap_vol)
        mkt_noise = [market_rng.gauss(0.0, 1.0) for _ in range(len(INTRADAY_SHAPE))]
        for inst in universe:
            beta, idio_vol, own_drift, _ = ASSET_PROFILE.get(inst.symbol, (1.0, 0.006, 0.0, 100.0))
            rng = asset_rng[inst.symbol]
            st = state[inst.symbol]
            st["trend"] = 0.85 * st["trend"] + rng.gauss(0.0, idio_vol * 0.25)  # deriva propia que persiste días
            drift_day = beta * regime.drift + own_drift + st["trend"]
            gap = beta * mkt_gap + rng.gauss(0.0, idio_vol * 0.5)
            session = data_cfg.sessions.close_for(inst)
            hours = session.hour_bars(day)
            shape_sum = sum(w * w for w in INTRADAY_SHAPE[: len(hours)])
            scale_day = math.sqrt(1.0 / shape_sum)
            open_price = st["price"] * math.exp(gap)
            prev = open_price
            first_open = open_price
            series = out[inst.symbol]
            day_bars: list[tuple[datetime, float, float, float, float]] = []
            for k, (_, close_at) in enumerate(hours):
                w = INTRADAY_SHAPE[k]
                sigma_day = math.hypot(beta * regime.vol, idio_vol)
                r_bar = drift_day / len(hours) + sigma_day * scale_day * w * (
                    0.55 * mkt_noise[k] * (1 if beta >= 0 else -1) * min(1.0, abs(beta)) + 0.83 * rng.gauss(0.0, 1.0)
                )
                c = prev * math.exp(r_bar)
                wick = abs(rng.gauss(0.0, sigma_day * scale_day * w * 0.45))
                hi = max(prev, c) * (1 + wick)
                lo = min(prev, c) * (1 - abs(rng.gauss(0.0, sigma_day * scale_day * w * 0.45)))
                day_bars.append((close_at, prev, hi, lo, c))
                prev = c
            if frame == "1d":
                close_at = day_bars[-1][0]
                series.append(
                    Bar(
                        inst,
                        close_at,
                        close_at + timedelta(hours=1),
                        first_open,
                        max(b[2] for b in day_bars),
                        min(b[3] for b in day_bars),
                        day_bars[-1][4],
                        5e6,
                    )
                )
            else:
                for k, (close_at, o, hi, lo, c) in enumerate(day_bars):
                    vol = 1e6 * INTRADAY_SHAPE[k] * (0.8 + 0.4 * rng.random())
                    series.append(Bar(inst, close_at, close_at + MARGIN, o, hi, lo, c, vol))
            st["price"] = prev
    return SyntheticMarket(out, all_days, regimes, frame)


# --------------------------------------------------------------------------------------------------- IBKR falso


@dataclass(slots=True)
class Execution:
    """Una ejecución del IBKR falso (para el informe: quién cerró qué y a qué precio)."""

    time: datetime
    symbol: str
    signed_qty: float
    price: float
    commission: float
    order_type: str  # MKT, STP o TRAIL
    ref: str


class SimIbkrClient(FakeIbkrClient):
    """El IBKR falso de los tests, con mercado: ejecuta órdenes de mercado y dispara los stops con cada vela."""

    def __init__(self) -> None:
        super().__init__()
        self.log: list[Execution] = []
        self._best: dict[str, float] = {}  # TRAIL: mejor precio visto desde que nació la orden
        self.marks: dict[str, float] = {}

    def set_marks(self, bars: Mapping[str, Bar]) -> None:
        for symbol, bar in bars.items():
            self.marks[symbol] = bar.close
            self.prices[f"STK:{symbol}:USD:SMART"] = bar.close

    def _commission(self, qty: float, price: float) -> float:
        return min(max(1.0, 0.005 * abs(qty)), 0.01 * abs(qty) * price)

    def _fill(self, ref: str, price: float, at: datetime) -> None:
        order = self.orders[ref]
        qty = order.request.quantity - order.filled
        signed = qty if order.request.action.value == "BUY" else -qty
        self.execute(ref, qty, price, commission=self._commission(qty, price), at=at)
        self.log.append(
            Execution(
                at,
                order.request.contract.symbol,
                signed,
                price,
                self._commission(qty, price),
                order.request.order_type,
                ref,
            )
        )

    def settle_market_orders(self, now: datetime) -> int:
        """Ejecuta las órdenes de mercado vivas al último precio con deslizamiento adverso. Devuelve cuántas."""
        n = 0
        for ref, order in list(self.orders.items()):
            if order.status.is_terminal or order.request.order_type not in ("MKT", "MOC"):
                continue
            mark = self.marks.get(order.request.contract.symbol)
            if mark is None:
                continue
            buy = order.request.action.value == "BUY"
            self._fill(ref, mark * (1 + SLIPPAGE if buy else 1 - SLIPPAGE), now + timedelta(seconds=5))
            n += 1
        return n

    def process_bar(self, bars: Mapping[str, Bar], at: datetime) -> int:
        """Los stops vivos del broker contra la vela que acaba de cerrar (máximo/mínimo; con hueco si abre más allá)."""
        n = 0
        for ref, order in list(self.orders.items()):
            req = order.request
            if order.status.is_terminal or req.order_type not in ("STP", "TRAIL"):
                continue
            bar = bars.get(req.contract.symbol)
            if bar is None:
                continue
            sell = req.action.value == "SELL"  # vender para cerrar un largo
            if req.order_type == "STP":
                level = float(req.stop_price or 0.0)
            else:
                best = self._best.setdefault(ref, bar.open)
                pct = float(req.trailing_percent or 0.0) / 100.0
                level = best * (1 - pct) if sell else best * (1 + pct)
            if sell and bar.low <= level:
                price = min(level, bar.open)
            elif not sell and bar.high >= level:
                price = max(level, bar.open)
            else:
                if req.order_type == "TRAIL":
                    self._best[ref] = max(self._best[ref], bar.high) if sell else min(self._best[ref], bar.low)
                continue
            price = price * (1 - SLIPPAGE if sell else 1 + SLIPPAGE)
            self._fill(ref, price, at)
            n += 1
        return n


# ------------------------------------------------------------------------------------------- motivos de «no entrar»


class ReasonCounter:
    """Envuelve ``director.propose`` y apunta POR QUÉ no propuso una entrada (el motor no lo guarda)."""

    def __init__(self, director: Any) -> None:
        self.director = director
        self.reasons: Counter[str] = Counter()
        self.by_symbol: dict[str, Counter[str]] = {}
        self.proposals: int = 0
        self._orig: Callable[..., Any] = director.propose
        director.propose = self._propose

    def _note(self, symbol: str, reason: str) -> None:
        self.reasons[reason] += 1
        self.by_symbol.setdefault(symbol, Counter())[reason] += 1

    def _propose(
        self, instrument: Instrument, signals: Sequence[Signal], events: Any, state: Any, now: datetime
    ) -> Any:
        holding = any(p.instrument == instrument and p.quantity != 0 for p in state.positions)
        proposal = self._orig(instrument, signals, events, state, now)
        if holding:
            return proposal
        if proposal is not None:
            self.proposals += 1
            return proposal
        self._note(instrument.symbol, self._classify(instrument, signals, events, now))
        return proposal

    def _classify(self, instrument: Instrument, signals: Sequence[Signal], events: Any, now: datetime) -> str:
        d = self.director
        skip = getattr(d, "last_skip_reason", None)
        if skip:
            if skip.startswith("presupuesto diario"):
                return "presupuesto diario agotado"
            if "beneficio esperado" in skip:
                return "plan R:R < 2"
            if "apertura" in skip:
                return "avoid_open (apertura)"
            return str(skip.split(":")[0][:60])
        overlay = getattr(d, "last_overlay", None)
        if overlay is not None and overlay.multiplier <= 0:
            return "evento/noticia bloquea el activo"
        from portfolio.voting import tally

        p = d.params
        votes = tally(signals, p.correlation_groups, abstain_zero_confidence=p.abstain_zero_confidence, multipliers={})
        active = [s for s in signals if s.direction is not Direction.FLAT and s.strength * s.confidence > 0]
        if votes.direction is Direction.FLAT:
            return "sin voto claro (todas FLAT o abstención/empate)" if not active else "votos que se anulan (empate)"
        if votes.probability < p.min_probability:
            return f"votación con p < {p.min_probability:g}"
        if votes.direction is Direction.SHORT and not d.allow_short:
            return "corto no permitido"
        return "Monte Carlo / costes: p < mínimo"


# ---------------------------------------------------------------------------------------------------- el simulacro


@dataclass(slots=True)
class Round:
    """Una entrada y su salida (ya neta de costes)."""

    symbol: str
    side: str
    opened: datetime
    qty: float
    entry: float
    stop_distance: float | None = None
    risk_pct: float | None = None
    closed: datetime | None = None
    exit: float | None = None
    close_kind: str = ""
    pnl: float = 0.0
    commissions: float = 0.0


def build_universe(config: LiveConfig | None = None) -> tuple[Instrument, ...]:
    return (config or LiveConfig.from_dict(load_config("live"))).universe


class Simulacro:
    """Monta el motor de ``config/live.example.yaml`` con un IBKR falso y lo hace vivir sobre velas sintéticas."""

    def __init__(
        self,
        *,
        days: int = 20,
        scenario: str = "mixto",
        seed: int = 7,
        frame: str = "1h",
        workdir: Path | None = None,
        warmup_days: int | None = None,
        capital: float = CAPITAL,
        market: SyntheticMarket | None = None,
        config_hook: Callable[[Any], Any] | None = None,
        calendar: bool = True,
    ) -> None:
        self.frame = frame
        self.capital = capital
        cfg = LiveConfig.from_dict(load_config("live"))
        self.live_cfg = replace(cfg, assets=tuple(replace(a, source=f"yahoo:{frame}") for a in cfg.assets))
        self.universe = self.live_cfg.universe
        if warmup_days is None:
            warmup_days = 50 if frame == "1h" else 330
        self.warmup_days = warmup_days
        self.market = market or generate_market(
            self.universe, days=days, warmup_days=warmup_days, scenario=scenario, seed=seed, frame=frame
        )
        self.tmp = tempfile.TemporaryDirectory() if workdir is None else None
        self.dir = Path(self.tmp.name) if self.tmp is not None else workdir
        assert self.dir is not None
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path: Path = self.dir
        self.journal = MemoryJournal()
        self.client = SimIbkrClient()
        self.client.connected = False
        self.data_config = load_data_config()
        self.store = BarStore(MemoryBackend())
        self.store.write(self.market.all_bars())
        self.config_hook = config_hook
        self.calendar = calendar
        self.session = self._open_session()
        self.reasons = ReasonCounter(self.session.engine.director)
        self._times = self.market.times()
        self._warm = sum(
            len(self.data_config.sessions.close_for(self.universe[0]).hour_bars(d)) if frame == "1h" else 1
            for d in self.market.days[:warmup_days]
        )
        self.index = self._warm  # primera vela simulada
        self.by_symbol = {sym: {b.timestamp: b for b in series} for sym, series in self.market.bars.items()}
        self.restarts = 0
        self.step_errors: list[str] = []

    # ---- montaje -----------------------------------------------------------------------------------------------

    def _open_session(self) -> LiveSession:
        settings = replace(
            IbkrSettings(),
            account=ACCOUNT,
            reconnect_backoff_s=0.0,
            ledger_path=self.path / "ledger.json",
            protective_stops=True,
            entry_fill_wait_s=0.0,  # aquí la orden se ejecuta en la vela siguiente: esperarla 5 s de reloj no sirve
        )
        engine_config = replace(
            EngineConfig.from_config(),
            state_path=self.path / "engine_state.json",
            lookback_bars=EngineConfig.from_config().lookback_bars,
        )
        live = replace(self.live_cfg, refresh_data=False, lock_path=self.path / "live.lock")
        session = build_session(
            client=self.client,
            config=live,
            store=self.store,
            data_config=self.data_config,
            journal=self.journal,
            settings=settings,
            engine_config=engine_config,
            capital=self.capital,
        )
        if self.calendar:
            # live_pro.calendar viene apagado en la config de ejemplo; aquí se enciende con las fechas macro reales
            # de config/events.example.yaml (enero de 2027: empleo, IPC, FOMC). Sin red: sin calendario de resultados.
            from events.live.calendar import EventCalendar, macro_events
            from events.live.settings import load_live_settings

            cal = load_live_settings().calendar
            session.engine.calendar = EventCalendar(macro_events(cal.macro_events), cal)
        if self.config_hook is not None:
            self.config_hook(session)
        return session

    def restart(self) -> None:
        """Como cerrar y volver a abrir el motor a mitad de día: sesión nueva sobre el mismo estado en disco e IBKR."""
        old = self.session
        self.session = self._open_session()
        self.reasons.director = self.session.engine.director
        self.reasons._orig = self.session.engine.director.propose
        self.session.engine.director.propose = self.reasons._propose  # type: ignore[method-assign]
        del old
        self.restarts += 1

    # ---- avance ------------------------------------------------------------------------------------------------

    @property
    def done(self) -> bool:
        return self.index >= len(self._times)

    @property
    def now_bar(self) -> datetime:
        return self._times[self.index]

    def step_bar(self) -> datetime:
        """Una vela completa: stops del broker contra la vela → paso de decisión → ejecuciones → paso de sincronía."""
        t = self._times[self.index]
        bars = {sym: series[t] for sym, series in self.by_symbol.items()}
        self.client.set_marks(bars)
        self.client.process_bar(bars, t)
        lag = next(iter(bars.values())).available_at - t  # 5 min con velas de 1 h, 1 h con velas diarias
        now = t + lag + timedelta(minutes=1)
        try:
            self.session.run_once(now)
            self.client.settle_market_orders(now)
            self.session.run_once(now + timedelta(minutes=5))
        except Exception as exc:  # el bucle real también sigue tras un error, que queda en el diario
            self.step_errors.append(f"{t.isoformat()}: {type(exc).__name__}: {exc}")
        self.index += 1
        return t

    def run(self, until: datetime | None = None) -> Simulacro:
        while not self.done and (until is None or self._times[self.index] <= until):
            self.step_bar()
        return self

    def run_days(self, n: int) -> Simulacro:
        """Avanza ``n`` días de sesión completos."""
        target = self._times[self.index].astimezone(UTC).date()
        count = 0
        while not self.done and count < n:
            day = self._times[self.index].astimezone(UTC).date()
            self.step_bar()
            if self.done or self._times[self.index].astimezone(UTC).date() != day:
                count += 1
        del target
        return self

    # ---- lectura -----------------------------------------------------------------------------------------------

    def entries(self) -> list[DecisionRecord]:
        """Decisiones de ABRIR (largo o corto) que ``risk/`` aprobó o recortó."""
        return [
            r
            for r in self.journal.decisions
            if r.verdict.proposal.direction in (Direction.LONG, Direction.SHORT)
            and r.verdict.decision is not RiskDecision.BLOCK
            and r.verdict.approved_quantity > 0
        ]

    def blocked(self) -> list[DecisionRecord]:
        return [
            r
            for r in self.journal.decisions
            if r.verdict.proposal.direction in (Direction.LONG, Direction.SHORT)
            and (r.verdict.decision is RiskDecision.BLOCK or r.verdict.approved_quantity <= 0)
        ]

    def rounds(self) -> list[Round]:
        """Empareja las ejecuciones del IBKR falso en operaciones completas (con parciales)."""
        return build_rounds(self)

    def equity_by_day(self) -> dict[date, list[float]]:
        out: dict[date, list[float]] = {}
        for p in self.journal.equity:
            out.setdefault(p.at.astimezone(UTC).date(), []).append(p.equity)
        return out

    def send_command(self, kind: str, args: Mapping[str, Any] | None = None, at: datetime | None = None) -> None:
        """Una orden de la app (``Parar todo`` = ``kill_switch_on``) por el mismo buzón que usa la API local."""
        from engine.control import CommandInbox

        CommandInbox(self.path / "commands.jsonl").send(kind, args or {}, at or self._times[max(0, self.index - 1)])

    def open_positions(self) -> dict[str, float]:
        return {p.contract.symbol: p.quantity for p in self.client.broker_positions.values()}


def _close_kind(sim: Simulacro, symbol: str, execution: Execution) -> str:
    if execution.order_type in ("STP", "TRAIL"):
        return "stop del broker"
    # una orden de mercado que cierra: se mira el motivo de la última decisión FLAT de ese activo
    for rec in reversed(sim.journal.decisions):
        prop = rec.verdict.proposal
        if prop.instrument.symbol == symbol and prop.direction is Direction.FLAT and rec.decided_at <= execution.time:
            reason = prop.reason
            if reason.startswith("salida parcial"):
                return "parcial"
            if reason.startswith("stop:"):
                return "stop del motor"
            if "por tiempo" in reason:
                return "tiempo"
            if "objetivo" in reason:
                return "objetivo"
            if "kill" in reason.lower() or "parar todo" in reason.lower():
                return "parar todo"
            return "señal en contra"
    return "otro"


def build_rounds(sim: Simulacro) -> list[Round]:
    entry_records = {(r.verdict.proposal.instrument.symbol, r.decided_at): r for r in sim.entries()}
    open_: dict[str, Round] = {}
    done: list[Round] = []
    position: dict[str, float] = {}
    for ex in sorted(sim.client.log, key=lambda e: e.time):
        sym = ex.symbol
        held = position.get(sym, 0.0)
        new = held + ex.signed_qty
        if abs(held) < 1e-9:  # abre
            decided = [rec for (s, at), rec in entry_records.items() if s == sym and at <= ex.time]
            rec = max(decided, key=lambda r: r.decided_at) if decided else None
            stop = rec.verdict.proposal.stop_distance if rec else None
            r = Round(sym, "largo" if ex.signed_qty > 0 else "corto", ex.time, abs(ex.signed_qty), ex.price, stop)
            if stop is not None:
                r.risk_pct = abs(ex.signed_qty) * ex.price * stop / sim.capital
            r.commissions += ex.commission
            r.pnl -= ex.commission
            open_[sym] = r
        else:
            r = open_[sym]
            direction = 1.0 if held > 0 else -1.0
            closing = min(abs(ex.signed_qty), abs(held))
            r.pnl += direction * (ex.price - r.entry) * closing - ex.commission
            r.commissions += ex.commission
            kind = _close_kind(sim, sym, ex)
            if abs(new) < 1e-9:
                r.closed, r.exit, r.close_kind = ex.time, ex.price, kind
                done.append(r)
                open_.pop(sym)
            elif kind == "parcial":
                r.close_kind = "parcial+"
        position[sym] = new
    done.extend(open_.values())
    return sorted(done, key=lambda r: r.opened)


# ------------------------------------------------------------------------------------------------------- informe


def report(sim: Simulacro) -> str:
    cfg_days = sorted({t.astimezone(UTC).date() for t in sim._times[sim._warm :]})
    entries = sim.entries()
    rounds = sim.rounds()
    cap = sim.capital
    longs = sum(1 for r in entries if r.verdict.proposal.direction is Direction.LONG)
    shorts = len(entries) - longs
    kinds = Counter(r.close_kind for r in rounds if r.closed is not None)
    partials = sum(1 for r in sim.journal.decisions if r.verdict.proposal.reason.startswith("salida parcial"))
    per_day = Counter(r.decided_at.astimezone(UTC).date() for r in entries)
    risks = [r.risk_pct for r in rounds if r.risk_pct is not None]
    eq = sim.equity_by_day()
    worst_day = 0.0
    for day, series in eq.items():
        if day not in cfg_days:
            continue
        prev_days = [d for d in eq if d < day]
        start = eq[max(prev_days)][-1] if prev_days else series[0]
        worst_day = max(worst_day, (start - min(series)) / cap)
    first, last = sim.journal.equity[0].equity, sim.journal.equity[-1].equity
    fills_cost = sum(f.costs for f in sim.journal.fills)
    blocks = Counter(reason for r in sim.blocked() for reason in r.verdict.reasons)
    lines = [
        "=== SIMULACRO DEL BOT (instalación nueva, config/*.example.yaml tal cual) ===",
        f"Días simulados: {len(cfg_days)} ({cfg_days[0]} .. {cfg_days[-1]}), marco {sim.frame}, "
        f"capital asignado {cap:,.0f} USD, activos {len(sim.universe)}",
        f"Reinicios simulados: {sim.restarts}; errores de paso: {len(sim.step_errors)}",
        "",
        f"ENTRADAS aprobadas por risk/: {len(entries)}  (largas {longs}, cortas {shorts})",
        f"Operaciones por día: media {len(entries) / max(1, len(cfg_days)):.2f}, "
        f"máximo {max(per_day.values(), default=0)}",
        f"Cierres: {dict(kinds)}; salidas parciales: {partials}",
        f"Operaciones abiertas al final: {len(sim.open_positions())}",
    ]
    if risks:
        lines.append(
            f"Riesgo por operación (si salta el stop): media {100 * sum(risks) / len(risks):.2f} %, "
            f"mín {100 * min(risks):.2f} %, máx {100 * max(risks):.2f} %"
        )
    lines += [
        f"Pérdida diaria máxima (equity): {100 * worst_day:.2f} % del capital",
        f"Resultado neto de costes: {sum(r.pnl for r in rounds):+,.2f} USD "
        f"({100 * (last - first) / cap:+.2f} % del capital; comisiones {sum(r.commissions for r in rounds):,.2f}, "
        f"costes de los Fill {fills_cost:,.2f})",
        "",
        "MOTIVOS DE NO ENTRAR (cada vez que el director miró un activo sin posición y no propuso):",
    ]
    total_no = sum(sim.reasons.reasons.values())
    for reason, n in sim.reasons.reasons.most_common(12):
        lines.append(f"  {n:6d}  {100 * n / max(1, total_no):5.1f} %  {reason}")
    lines.append(f"  (propuestas del director: {sim.reasons.proposals}; miradas sin propuesta: {total_no})")
    if blocks:
        lines.append("RECHAZOS de risk/ (BLOCK):")
        for reason, n in blocks.most_common(8):
            lines.append(f"  {n:6d}  {reason}")
    notes = Counter(n.message.split(":")[0][:50] for n in sim.journal.notes)
    if notes:
        lines.append("AVISOS del diario más frecuentes:")
        for text, n in notes.most_common(6):
            lines.append(f"  {n:6d}  {text}")
    if sim.step_errors:
        lines.append("ERRORES: " + "; ".join(sim.step_errors[:3]))
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Simulacro del bot con velas sintéticas (mismo camino que el motor en vivo)"
    )
    ap.add_argument("--dias", type=int, default=20)
    ap.add_argument("--escenario", choices=SCENARIOS, default="mixto")
    ap.add_argument("--semilla", type=int, default=7)
    ap.add_argument("--marco", choices=("1h", "1d"), default="1h")
    ap.add_argument("--sin-calendario", action="store_true", help="no encender el calendario macro (S36)")
    args = ap.parse_args(argv)
    import logging

    logging.disable(logging.WARNING)  # los avisos del broker ya salen en el resumen; aquí solo el informe
    sim = Simulacro(
        days=args.dias, scenario=args.escenario, seed=args.semilla, frame=args.marco, calendar=not args.sin_calendario
    ).run()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    print(report(sim))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
