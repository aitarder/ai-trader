"""Director con ML (bloque S20): pesos por estrategia aprendidos del diario, netos de costes.

Requisito 5 de ARQUITECTURA: el ML pondera el voto de cada estrategia según su historial y aprende de aciertos y
errores con resultados **netos de costes**. Diseño (todo determinista y reproducible, sin azar):

1. ``trades_from_journal``: cada operación cerrada del diario (de posición 0 a posición 0) con su resultado neto
   (precio real + todos los costes pagados) y los votos que tenía la decisión que la abrió, alineados con el sentido
   de la operación (+1 = la estrategia votaba a favor).
2. ``fit_weights``: regresión logística con L2 (descenso de gradiente con nº fijo de pasos, sin semilla) de
   "la operación ganó neto" sobre esos votos. Peso de cada estrategia = clip(exp(β), ``weight_min``, ``weight_max``):
   con pocas operaciones la L2 deja β ≈ 0 → peso ≈ 1 (la votación de S2/S9 sin cambios).
3. ``validate_and_fit``: walk-forward con purga. Ajusta con las operaciones antiguas, purga las que se abrieron
   antes de cerrar la última del entrenamiento (+ embargo) y mide la pérdida logarítmica en las más recientes. Solo
   se **aprueba** si mejora a la referencia (solo constante) en al menos ``min_improvement``. Se registra siempre en
   ``validation.trial_registry`` (cuenta para el Sharpe deflactado). Si se aprueba, el modelo final se ajusta con
   todas las operaciones.
4. ``apply_weights``: los pesos multiplican a los de régimen (S9) en ``PortfolioParams``; el director sigue siendo
   ``VotingDirector`` (mismo código, misma correlación entre estrategias, mismo Monte Carlo). Sin modelo aprobado,
   no cambia nada.

Solo se reentrena en cada ciclo (``retrain_every_days``, o antes si llegan ``retrain_every_trades`` operaciones nuevas)
y con un mínimo de operaciones reales (``min_trades``): aprender tras pocas operaciones es aprender ruido
(ARQUITECTURA, "Aprender demasiado rápido").

Aprender antes sin decidir peor (propuesta del 21 dic, pendiente de Carlos):

- **Operaciones sombra** (``shadow_samples``): cada propuesta de entrada que NO llegó a operarse (bloqueada por
  ``risk/``, sin cupo, orden rechazada) se etiqueta con la triple barrera de C27 sobre las velas POSTERIORES que ya se
  conocen (point-in-time: entra en la apertura de la primera vela que empieza después de decidir, stop = el de la
  propuesta, objetivo = ``shadow_target_r`` × stop, tope ``shadow_max_bars`` velas, costes ``shadow_cost_fraction``).
  Cuentan con peso ``shadow_weight`` (< 1: valen menos que una operación real) y, para no contar 20 veces la misma
  idea, solo una sombra a la vez por activo. Nunca sustituyen a las reales en ``min_trades`` ni en el registro de
  pruebas (Sharpe deflactado), que solo ve dinero real.
- **Encogimiento** (``shrink_trades``): con n operaciones reales, β se multiplica por n / (n + ``shrink_trades``):
  con 20 operaciones los pesos se quedan a mitad de camino de 1, con 100 casi enteros. Un modelo joven no puede
  mover mucho los votos aunque haya acertado por suerte en el holdout.
- La aprobación sigue igual: walk-forward con purga y embargo, y solo si mejora a la tasa de acierto fuera de muestra.
"""

from __future__ import annotations

import json
import math
from bisect import bisect_left
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.bars import usual_spacing
from core.config import load_config
from core.contracts import AssetClass, Bar, DecisionRecord, Direction, Fill, Instrument, RiskDecision
from core.files import write_text
from core.interfaces import BarReader
from portfolio.params import PortfolioParams
from portfolio.voting import signal_vote

_SIGN = {Direction.LONG: 1.0, Direction.SHORT: -1.0}
_MAX_MULTIPLIER = 10.0  # tope de PortfolioParams para los multiplicadores de estrategia
_DAY = timedelta(days=1)
_SESSION = timedelta(hours=6, minutes=30)  # de la apertura al cierre de Nueva York
_SESSION_CLASSES = (AssetClass.STOCK, AssetClass.ETF, AssetClass.INDEX)


@dataclass(frozen=True, slots=True)
class MLConfig:
    """Parámetros de ``config/ml.example.yaml``."""

    enabled: bool = True
    model_path: Path = Path("engine_state/ml_model.json")
    registry_path: Path = Path("engine_state/trial_registry.jsonl")
    min_trades: int = 100
    retrain_every_days: int = 63
    holdout_fraction: float = 0.3
    embargo_days: int = 5
    l2: float = 1.0
    iterations: int = 2000
    learning_rate: float = 0.1
    weight_min: float = 0.25
    weight_max: float = 3.0
    min_improvement: float = 0.0
    retrain_every_trades: int = 0  # 0 = solo por días; n = reentrena también al llegar n operaciones reales nuevas
    shrink_trades: float = 0.0  # 0 = sin encogimiento; ver docstring del módulo
    shadow_weight: float = 0.0  # 0 = sin operaciones sombra; peso de cada una frente a una real (1)
    shadow_target_r: float = 2.0  # objetivo de la sombra en múltiplos del stop
    shadow_max_bars: int = 20  # velas como mucho hasta cerrar la sombra por tiempo
    shadow_cost_fraction: float = 0.002  # costes de ida y vuelta (fracción del precio) restados a la sombra
    shadow_lookback_bars: int = 3000  # velas leídas por activo para etiquetar sombras
    auto_retrain: bool = False  # el motor en vivo intenta reentrenar una vez al día con los mercados cerrados
    # Aprende solo de operaciones con velas de 1 día (True), solo de las de velas más cortas (False) o de todas (None).
    # No va en ``config/ml``: lo pone ``engine.ml_train.ml_config`` según las velas del bot.
    daily: bool | None = None

    def __post_init__(self) -> None:
        if self.min_trades < 10:
            raise ValueError("ml: min_trades debe ser al menos 10")
        if self.retrain_every_days < 1 or self.embargo_days < 0:
            raise ValueError("ml: retrain_every_days >= 1 y embargo_days >= 0")
        if not 0.1 <= self.holdout_fraction <= 0.5:
            raise ValueError("ml: holdout_fraction entre 0,1 y 0,5")
        if self.l2 < 0 or self.iterations < 1 or not self.learning_rate > 0:
            raise ValueError("ml: l2 >= 0, iterations >= 1 y learning_rate > 0")
        if not 0 < self.weight_min <= 1 <= self.weight_max <= _MAX_MULTIPLIER:
            raise ValueError(f"ml: 0 < weight_min <= 1 <= weight_max <= {_MAX_MULTIPLIER}")
        if self.retrain_every_trades < 0 or self.shrink_trades < 0:
            raise ValueError("ml: retrain_every_trades >= 0 y shrink_trades >= 0")
        if not 0 <= self.shadow_weight <= 1:
            raise ValueError("ml: shadow_weight entre 0 y 1 (una sombra nunca vale más que una operación real)")
        if self.shadow_target_r <= 0 or self.shadow_max_bars < 1 or self.shadow_lookback_bars < 2:
            raise ValueError("ml: shadow_target_r > 0, shadow_max_bars >= 1 y shadow_lookback_bars >= 2")
        if not 0 <= self.shadow_cost_fraction < 0.1:
            raise ValueError("ml: shadow_cost_fraction entre 0 y 0,1")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MLConfig:
        known = {f for f in cls.__dataclass_fields__}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"ml: claves desconocidas {sorted(unknown)}")
        values: dict[str, Any] = dict(data)
        for key in ("model_path", "registry_path"):
            if key in values:
                values[key] = Path(str(values[key]))
        return cls(**values)

    @classmethod
    def from_config(cls) -> MLConfig:
        return cls.from_dict(load_config("ml"))


@dataclass(frozen=True, slots=True)
class TradeSample:
    """Una operación cerrada: votos alineados con su sentido y resultado neto de costes."""

    instrument: Instrument
    opened_at: datetime
    closed_at: datetime
    direction: Direction
    votes: Mapping[str, float]  # strategy_id → voto × signo de la operación, en [−1, 1]
    net_pnl: float  # real: dinero neto; sombra: retorno neto (fracción). Solo se usa su signo y, en reales, la suma
    weight: float = 1.0  # peso en el ajuste y en la pérdida (sombras: ``shadow_weight``)
    shadow: bool = False  # True = operación que no se hizo, etiquetada con las velas posteriores

    @property
    def won(self) -> bool:
        return self.net_pnl > 0


def _entry_decision(decisions: Sequence[DecisionRecord], before: datetime) -> DecisionRecord | None:
    best: DecisionRecord | None = None
    for d in decisions:
        if d.decided_at <= before and (best is None or d.decided_at >= best.decided_at):
            best = d
    return best


def trades_from_journal(
    decisions: Sequence[DecisionRecord],
    fills: Sequence[Fill],
    counts: Callable[[DecisionRecord], bool] | None = None,
) -> list[TradeSample]:
    """Operaciones cerradas del diario (de posición 0 a 0), con la decisión de entrada que las abrió.

    Una operación sin decisión de entrada reconocible (p. ej. posición adoptada de IBKR) se descarta: no hay votos
    de los que aprender. Una operación aún abierta no cuenta (no tiene resultado). Con ``counts``, solo salen las
    operaciones cuya decisión de entrada lo cumple.
    """
    entries: dict[Instrument, list[DecisionRecord]] = {}
    for d in decisions:
        if d.verdict.decision is RiskDecision.BLOCK or d.verdict.proposal.direction not in _SIGN:
            continue
        entries.setdefault(d.verdict.proposal.instrument, []).append(d)
    by_instrument: dict[Instrument, list[Fill]] = {}
    for f in fills:
        by_instrument.setdefault(f.instrument, []).append(f)

    samples: list[TradeSample] = []
    for instrument, own in by_instrument.items():
        own.sort(key=lambda f: f.filled_at)
        position = 0.0
        cash = 0.0
        opened_at: datetime | None = None
        for f in own:
            if opened_at is None and position == 0:
                opened_at, cash = f.filled_at, 0.0
            position += f.quantity
            cash += -f.quantity * f.price - f.costs
            if abs(position) < 1e-9 and opened_at is not None:
                decision = _entry_decision(entries.get(instrument, []), opened_at)
                if decision is not None and (counts is None or counts(decision)):
                    proposal = decision.verdict.proposal
                    sign = _SIGN[proposal.direction]
                    votes = {s.strategy_id: sign * signal_vote(s) for s in proposal.contributing_signals}
                    samples.append(TradeSample(instrument, opened_at, f.filled_at, proposal.direction, votes, cash))
                position, opened_at = 0.0, None
    samples.sort(key=lambda s: s.closed_at)
    return samples


def _real_intervals(fills: Sequence[Fill], now: datetime) -> dict[Instrument, list[tuple[datetime, datetime]]]:
    """Tramos con posición real por activo (de 0 a 0; una posición aún abierta llega hasta ``now``)."""
    by_instrument: dict[Instrument, list[Fill]] = {}
    for f in fills:
        if f.filled_at <= now:
            by_instrument.setdefault(f.instrument, []).append(f)
    out: dict[Instrument, list[tuple[datetime, datetime]]] = {}
    for instrument, own in by_instrument.items():
        own.sort(key=lambda f: f.filled_at)
        position = 0.0
        opened_at: datetime | None = None
        for f in own:
            if opened_at is None and position == 0:
                opened_at = f.filled_at
            position += f.quantity
            if abs(position) < 1e-9 and opened_at is not None:
                out.setdefault(instrument, []).append((opened_at, f.filled_at))
                position, opened_at = 0.0, None
        if opened_at is not None:
            out.setdefault(instrument, []).append((opened_at, now))
    return out


def _bars_after(bars: Sequence[Bar], moment: datetime, spacing: timedelta | None = None) -> Sequence[Bar]:
    """Velas que EMPIEZAN después de ``moment`` (la orden entraría en la apertura de la primera). Sin leer el futuro:
    una vela que ya estaba en curso al decidir se salta, porque su apertura es anterior a la decisión. ``bars`` va
    ordenada por cierre; ``spacing`` evita recalcular su duración en cada llamada. Con la separación mínima (la última
    vela de la sesión de EE. UU. dura 30 min) una vela de 1 h ya empezada pasaba por posterior a la decisión.

    Una vela diaria de bolsa empieza con la sesión, no 24 h antes de cerrar: si no, lo decidido a las 17:00 de Nueva
    York entraba un día tarde, porque se saltaba la apertura en la que de verdad entra la orden."""
    gap = usual_spacing(bars) if spacing is None else spacing
    if gap == _DAY and bars[0].instrument.asset_class in _SESSION_CLASSES:
        gap = _SESSION
    return bars[bisect_left(bars, moment + gap, key=lambda b: b.timestamp) :]


def shadow_samples(
    decisions: Sequence[DecisionRecord],
    fills: Sequence[Fill],
    reader: BarReader,
    cfg: MLConfig,
    now: datetime,
) -> list[TradeSample]:
    """Operaciones sombra: propuestas de entrada que no se operaron, etiquetadas con las velas posteriores.

    Se descarta la propuesta si ya había (o hubo en el día siguiente, o en la primera vela posterior: la orden del
    viernes entra el lunes) una operación real en ese activo: esa ya cuenta como real. Una sola sombra abierta a la
    vez por activo (la misma idea repetida en cada paso cuenta una vez). Solo se usan velas con
    ``available_at <= now`` (las da ``reader``); si aún no se sabe cómo acabaría, no se incluye.
    """
    if cfg.shadow_weight <= 0:
        return []
    from portfolio.meta_label import triple_barrier  # aquí: meta_label importa este módulo

    real = _real_intervals(fills, now)
    proposed: dict[Instrument, list[DecisionRecord]] = {}
    for d in sorted(decisions, key=lambda d: d.decided_at):
        proposal = d.verdict.proposal
        if proposal.direction in _SIGN and d.decided_at <= now and proposal.contributing_signals:
            proposed.setdefault(proposal.instrument, []).append(d)
    out: list[TradeSample] = []
    for instrument, records in proposed.items():  # activo por activo: no hace falta tener en RAM las velas de todos
        try:
            bars = list(reader.latest(instrument, as_of=now, count=cfg.shadow_lookback_bars))
        except (KeyError, ValueError, LookupError):
            continue
        spacing = usual_spacing(bars)
        trades = real.get(instrument, [])
        busy_until: datetime | None = None
        for d in records:
            if busy_until is not None and d.decided_at < busy_until:
                continue
            after = _bars_after(bars, d.decided_at, spacing)
            entered_by = max(d.decided_at + _DAY, after[0].timestamp) if after else d.decided_at + _DAY
            if any(o <= entered_by and c >= d.decided_at for o, c in trades):
                continue
            proposal = d.verdict.proposal
            result = triple_barrier(
                after,
                proposal.direction,
                proposal.stop_distance,
                proposal.stop_distance * cfg.shadow_target_r,
                cfg.shadow_max_bars,
                cfg.shadow_cost_fraction,
            )
            if result is None or result.exit_time > now:
                continue
            sign = _SIGN[proposal.direction]
            votes = {s.strategy_id: sign * signal_vote(s) for s in proposal.contributing_signals}
            out.append(
                TradeSample(
                    instrument,
                    d.decided_at,
                    result.exit_time,
                    proposal.direction,
                    votes,
                    result.net_return,
                    weight=cfg.shadow_weight,
                    shadow=True,
                )
            )
            busy_until = result.exit_time
    out.sort(key=lambda s: (s.closed_at, s.opened_at))
    return out


def _sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


@dataclass(frozen=True, slots=True)
class LogisticFit:
    intercept: float
    betas: Mapping[str, float]

    def probability(self, votes: Mapping[str, float]) -> float:
        return _sigmoid(self.intercept + sum(self.betas.get(k, 0.0) * v for k, v in votes.items()))


def fit_logistic(
    samples: Sequence[TradeSample], strategies: Sequence[str], *, l2: float, iterations: int, learning_rate: float
) -> LogisticFit:
    """Regresión logística con L2 (no penaliza la constante). Determinista: mismo dato → mismo resultado."""
    ids = list(strategies)
    n = sum(s.weight for s in samples)  # con todo a peso 1 es el nº de operaciones (igual que antes)
    if n <= 0:
        return LogisticFit(0.0, dict.fromkeys(ids, 0.0))
    xs = [[s.votes.get(k, 0.0) for k in ids] for s in samples]
    ys = [1.0 if s.won else 0.0 for s in samples]
    ws = [s.weight for s in samples]
    b0 = 0.0
    beta = [0.0] * len(ids)
    for _ in range(iterations):
        g0 = 0.0
        g = [0.0] * len(ids)
        for x, y, w in zip(xs, ys, ws, strict=True):
            err = w * (_sigmoid(b0 + sum(bj * xj for bj, xj in zip(beta, x, strict=True))) - y)
            g0 += err
            for j, xj in enumerate(x):
                g[j] += err * xj
        b0 -= learning_rate * g0 / n
        beta = [bj - learning_rate * (gj / n + l2 * bj / n) for bj, gj in zip(beta, g, strict=True)]
    return LogisticFit(b0, dict(zip(ids, beta, strict=True)))


def log_loss(fit: LogisticFit, samples: Sequence[TradeSample]) -> float:
    """Pérdida logarítmica media ponderada por ``weight`` (sombras valen menos)."""
    eps = 1e-12
    total = 0.0
    weight = 0.0
    for s in samples:
        p = min(1 - eps, max(eps, fit.probability(s.votes)))
        total += s.weight * (-math.log(p) if s.won else -math.log(1 - p))
        weight += s.weight
    return total / weight if weight > 0 else float("nan")


def shrink_factor(n_real: int, cfg: MLConfig) -> float:
    """Cuánto se fía el modelo de lo aprendido: n / (n + ``shrink_trades``) (1 sin encogimiento)."""
    if cfg.shrink_trades <= 0:
        return 1.0
    return n_real / (n_real + cfg.shrink_trades) if n_real > 0 else 0.0


def weights_from_fit(fit: LogisticFit, cfg: MLConfig, *, shrink: float = 1.0) -> dict[str, float]:
    return {k: min(cfg.weight_max, max(cfg.weight_min, math.exp(shrink * b))) for k, b in sorted(fit.betas.items())}


@dataclass(frozen=True, slots=True)
class WeightModel:
    """Versión del modelo de pesos. Solo se usa si ``approved``."""

    version: int
    trained_at: datetime
    data_end: datetime
    n_trades: int
    weights: Mapping[str, float]
    approved: bool
    test_log_loss: float | None = None
    base_log_loss: float | None = None
    notes: str = ""
    n_shadow: int = 0  # operaciones sombra usadas (``n_trades`` son solo las reales)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "trained_at": self.trained_at.isoformat(),
            "data_end": self.data_end.isoformat(),
            "n_trades": self.n_trades,
            "weights": dict(self.weights),
            "approved": self.approved,
            "test_log_loss": self.test_log_loss,
            "base_log_loss": self.base_log_loss,
            "notes": self.notes,
            "n_shadow": self.n_shadow,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WeightModel:
        return cls(
            version=int(data["version"]),
            trained_at=datetime.fromisoformat(str(data["trained_at"])).astimezone(UTC),
            data_end=datetime.fromisoformat(str(data["data_end"])).astimezone(UTC),
            n_trades=int(data["n_trades"]),
            weights={str(k): float(v) for k, v in dict(data["weights"]).items()},
            approved=bool(data["approved"]),
            test_log_loss=None if data.get("test_log_loss") is None else float(data["test_log_loss"]),
            base_log_loss=None if data.get("base_log_loss") is None else float(data["base_log_loss"]),
            notes=str(data.get("notes", "")),
            n_shadow=int(data.get("n_shadow", 0)),
        )


@dataclass(slots=True)
class ModelStore:
    """Historial de versiones en un JSON (la última aprobada es la que se usa)."""

    path: Path
    versions: list[WeightModel] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> ModelStore:
        if not path.exists():
            return cls(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(path, [WeightModel.from_dict(v) for v in data.get("versions", [])])

    def save(self) -> None:
        write_text(self.path, json.dumps({"versions": [v.to_dict() for v in self.versions]}, indent=2))

    @property
    def last(self) -> WeightModel | None:
        return self.versions[-1] if self.versions else None

    @property
    def active(self) -> WeightModel | None:
        for v in reversed(self.versions):
            if v.approved:
                return v
        return None


def _purged_split(samples: Sequence[TradeSample], cfg: MLConfig) -> tuple[list[TradeSample], list[TradeSample]]:
    """Entrenamiento = las más antiguas; prueba = las recientes abiertas después del último cierre de
    entrenamiento + embargo (sin solaparse en el tiempo)."""
    cut = int(len(samples) * (1 - cfg.holdout_fraction))
    train = list(samples[:cut])
    if not train:
        return [], []
    limit = max(s.closed_at for s in train) + timedelta(days=cfg.embargo_days)
    test = [s for s in samples[cut:] if s.opened_at > limit]
    return train, test


@dataclass(frozen=True, slots=True)
class TrainResult:
    model: WeightModel | None  # None = no tocaba reentrenar
    message: str


def validate_and_fit(
    samples: Sequence[TradeSample], cfg: MLConfig, *, version: int, now: datetime
) -> tuple[WeightModel, list[float]]:
    """Valida fuera de muestra y, si pasa, ajusta con todo. Devuelve el modelo y los resultados netos de prueba."""
    strategies = sorted({k for s in samples for k in s.votes})
    train, test = _purged_split(samples, cfg)

    def fit(rows: Sequence[TradeSample], ids: Sequence[str]) -> LogisticFit:
        return fit_logistic(rows, ids, l2=cfg.l2, iterations=cfg.iterations, learning_rate=cfg.learning_rate)

    data_end = max(s.closed_at for s in samples)
    n_real = sum(1 for s in samples if not s.shadow)
    n_shadow = len(samples) - n_real
    if len(test) < 5:
        return (
            WeightModel(
                version, now, data_end, n_real, {}, False, notes="pocas operaciones fuera de muestra", n_shadow=n_shadow
            ),
            [],
        )
    candidate = fit(train, strategies)
    base = fit(train, [])  # solo constante: la tasa de acierto
    cand_loss, base_loss = log_loss(candidate, test), log_loss(base, test)
    approved = cand_loss <= base_loss - cfg.min_improvement
    taken = [s.net_pnl for s in test if not s.shadow and candidate.probability(s.votes) >= 0.5]  # solo dinero real
    final = fit(samples, strategies) if approved else candidate
    model = WeightModel(
        version=version,
        trained_at=now,
        data_end=data_end,
        n_trades=n_real,
        weights=weights_from_fit(final, cfg, shrink=shrink_factor(n_real, cfg)),
        approved=approved,
        test_log_loss=cand_loss,
        base_log_loss=base_loss,
        notes="aprobado: mejora fuera de muestra" if approved else "rechazado: no mejora a la referencia",
        n_shadow=n_shadow,
    )
    return model, taken


def trades_to_retrain(cfg: MLConfig, trained_with: int, closed: int) -> int | None:
    """Operaciones reales nuevas que faltan para reentrenar sin esperar a la fecha; ``None`` = solo por fecha."""
    if cfg.retrain_every_trades <= 0:
        return None
    return max(0, cfg.retrain_every_trades - (closed - trained_with))


def retrain(
    decisions: Sequence[DecisionRecord],
    fills: Sequence[Fill],
    cfg: MLConfig,
    now: datetime,
    *,
    store: ModelStore | None = None,
    registry: Any | None = None,
    force: bool = False,
    shadows: Sequence[TradeSample] = (),
    counts: Callable[[DecisionRecord], bool] | None = None,
) -> TrainResult:
    """Un ciclo de reentreno: solo si toca (``retrain_every_days`` o ``retrain_every_trades`` operaciones reales
    nuevas) y hay ``min_trades`` reales. ``shadows`` = operaciones sombra (``shadow_samples``), que se añaden al
    ajuste con su peso. ``counts``: de qué operaciones aprende (:func:`trades_from_journal`). Guarda la versión nueva
    (aprobada o no) y la registra en ``validation.trial_registry`` si se pasa ``registry``."""
    store = store if store is not None else ModelStore.load(cfg.model_path)
    last = store.last
    real = [s for s in trades_from_journal(decisions, fills, counts) if s.closed_at <= now]
    if not force and last is not None and now < last.trained_at + timedelta(days=cfg.retrain_every_days):
        missing = trades_to_retrain(cfg, last.n_trades, len(real))
        if missing is None or missing > 0:
            until = (last.trained_at + timedelta(days=cfg.retrain_every_days)).date()
            extra = "" if missing is None else f" o hasta {missing} operaciones más"
            return TrainResult(None, f"no toca reentrenar hasta {until}{extra}")
    if len(real) < cfg.min_trades:
        candles = " con velas de 1 día" if cfg.daily else ""
        return TrainResult(None, f"solo {len(real)} operaciones cerradas{candles} (mínimo {cfg.min_trades})")
    extra_shadows = [s for s in shadows if s.closed_at <= now] if cfg.shadow_weight > 0 else []
    samples = sorted([*real, *extra_shadows], key=lambda s: s.closed_at)
    version = (last.version + 1) if last is not None else 1
    model, taken = validate_and_fit(samples, cfg, version=version, now=now)
    store.versions.append(model)
    store.save()
    if registry is not None and len(taken) >= 2:
        registry.record(
            "director_ml",
            {f"w_{k}": v for k, v in model.weights.items()},
            taken,
            periods_per_year=252.0,
            data_start=real[0].opened_at,
            data_end=model.data_end,
            notes=f"S20 v{model.version}: {model.notes}",
            now=now,
        )
    sombra = f" + {model.n_shadow} sombra" if model.n_shadow else ""
    return TrainResult(model, f"v{model.version}: {model.notes} ({model.n_trades} operaciones{sombra})")


def apply_weights(params: PortfolioParams, model: WeightModel | None) -> PortfolioParams:
    """Parámetros del director con los pesos del modelo aprobado (multiplican a los de régimen). Sin modelo
    aprobado devuelve ``params`` tal cual."""
    if model is None or not model.approved or not model.weights:
        return params
    merged: dict[Direction, dict[str, float]] = {}
    for regime in Direction:
        base = params.regime_multipliers.get(regime, {})
        ids = set(base) | set(model.weights)
        merged[regime] = {
            sid: min(_MAX_MULTIPLIER, base.get(sid, 1.0) * model.weights.get(sid, 1.0)) for sid in sorted(ids)
        }
    return replace(params, regime_multipliers=merged)
