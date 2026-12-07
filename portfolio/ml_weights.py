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

Solo se reentrena en cada ciclo (``retrain_every_days``) y con un mínimo de operaciones (``min_trades``): aprender tras
pocas operaciones es aprender ruido (ARQUITECTURA, "Aprender demasiado rápido").
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.config import load_config
from core.contracts import DecisionRecord, Direction, Fill, Instrument, RiskDecision
from portfolio.params import PortfolioParams
from portfolio.voting import signal_vote

_SIGN = {Direction.LONG: 1.0, Direction.SHORT: -1.0}
_MAX_MULTIPLIER = 10.0  # tope de PortfolioParams para los multiplicadores de estrategia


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
    net_pnl: float

    @property
    def won(self) -> bool:
        return self.net_pnl > 0


def _entry_decision(decisions: Sequence[DecisionRecord], before: datetime) -> DecisionRecord | None:
    best: DecisionRecord | None = None
    for d in decisions:
        if d.decided_at <= before and (best is None or d.decided_at >= best.decided_at):
            best = d
    return best


def trades_from_journal(decisions: Sequence[DecisionRecord], fills: Sequence[Fill]) -> list[TradeSample]:
    """Operaciones cerradas del diario (de posición 0 a 0), con la decisión de entrada que las abrió.

    Una operación sin decisión de entrada reconocible (p. ej. posición adoptada de IBKR) se descarta: no hay votos
    de los que aprender. Una operación aún abierta no cuenta (no tiene resultado).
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
                if decision is not None:
                    proposal = decision.verdict.proposal
                    sign = _SIGN[proposal.direction]
                    votes = {s.strategy_id: sign * signal_vote(s) for s in proposal.contributing_signals}
                    samples.append(TradeSample(instrument, opened_at, f.filled_at, proposal.direction, votes, cash))
                position, opened_at = 0.0, None
    samples.sort(key=lambda s: s.closed_at)
    return samples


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
    n = len(samples)
    if n == 0:
        return LogisticFit(0.0, dict.fromkeys(ids, 0.0))
    xs = [[s.votes.get(k, 0.0) for k in ids] for s in samples]
    ys = [1.0 if s.won else 0.0 for s in samples]
    b0 = 0.0
    beta = [0.0] * len(ids)
    for _ in range(iterations):
        g0 = 0.0
        g = [0.0] * len(ids)
        for x, y in zip(xs, ys, strict=True):
            err = _sigmoid(b0 + sum(bj * xj for bj, xj in zip(beta, x, strict=True))) - y
            g0 += err
            for j, xj in enumerate(x):
                g[j] += err * xj
        b0 -= learning_rate * g0 / n
        beta = [bj - learning_rate * (gj / n + l2 * bj / n) for bj, gj in zip(beta, g, strict=True)]
    return LogisticFit(b0, dict(zip(ids, beta, strict=True)))


def log_loss(fit: LogisticFit, samples: Sequence[TradeSample]) -> float:
    eps = 1e-12
    total = 0.0
    for s in samples:
        p = min(1 - eps, max(eps, fit.probability(s.votes)))
        total += -math.log(p) if s.won else -math.log(1 - p)
    return total / len(samples) if samples else float("nan")


def weights_from_fit(fit: LogisticFit, cfg: MLConfig) -> dict[str, float]:
    return {k: min(cfg.weight_max, max(cfg.weight_min, math.exp(b))) for k, b in sorted(fit.betas.items())}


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
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"versions": [v.to_dict() for v in self.versions]}, indent=2), encoding="utf-8")
        tmp.replace(self.path)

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
    if len(test) < 5:
        return (
            WeightModel(version, now, data_end, len(samples), {}, False, notes="pocas operaciones fuera de muestra"),
            [],
        )
    candidate = fit(train, strategies)
    base = fit(train, [])  # solo constante: la tasa de acierto
    cand_loss, base_loss = log_loss(candidate, test), log_loss(base, test)
    approved = cand_loss <= base_loss - cfg.min_improvement
    taken = [s.net_pnl for s in test if candidate.probability(s.votes) >= 0.5]
    final = fit(samples, strategies) if approved else candidate
    model = WeightModel(
        version=version,
        trained_at=now,
        data_end=data_end,
        n_trades=len(samples),
        weights=weights_from_fit(final, cfg),
        approved=approved,
        test_log_loss=cand_loss,
        base_log_loss=base_loss,
        notes="aprobado: mejora fuera de muestra" if approved else "rechazado: no mejora a la referencia",
    )
    return model, taken


def retrain(
    decisions: Sequence[DecisionRecord],
    fills: Sequence[Fill],
    cfg: MLConfig,
    now: datetime,
    *,
    store: ModelStore | None = None,
    registry: Any | None = None,
    force: bool = False,
) -> TrainResult:
    """Un ciclo de reentreno: solo si toca (``retrain_every_days``) y hay ``min_trades``. Guarda la versión nueva
    (aprobada o no) y la registra en ``validation.trial_registry`` si se pasa ``registry``."""
    store = store if store is not None else ModelStore.load(cfg.model_path)
    last = store.last
    if not force and last is not None and now < last.trained_at + timedelta(days=cfg.retrain_every_days):
        return TrainResult(
            None, f"no toca reentrenar hasta {(last.trained_at + timedelta(days=cfg.retrain_every_days)).date()}"
        )
    samples = [s for s in trades_from_journal(decisions, fills) if s.closed_at <= now]
    if len(samples) < cfg.min_trades:
        return TrainResult(None, f"solo {len(samples)} operaciones cerradas (mínimo {cfg.min_trades})")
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
            data_start=samples[0].opened_at,
            data_end=model.data_end,
            notes=f"S20 v{model.version}: {model.notes}",
            now=now,
        )
    return TrainResult(model, f"v{model.version}: {model.notes} ({model.n_trades} operaciones)")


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
