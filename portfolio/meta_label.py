"""Meta-labeling (bloque C27): un modelo ligero que estima la probabilidad de que una señal concreta GANE tras costes.

Idea (López de Prado, "meta-labeling"): las estrategias y el director deciden el sentido; este modelo solo contesta
"¿merece la pena esta entrada?". Si la probabilidad < umbral, no se opera y se registra el motivo. Es un filtro
OPCIONAL del director, apagado por defecto (``config/meta_label.example.yaml``): apagado, nada cambia.

Piezas (Python puro, sin dependencias nuevas; determinista, sin azar):

1. **Etiquetas con triple barrera y costes**: ``triple_barrier`` mira las velas POSTERIORES a la decisión (la orden
   entra en la apertura de la vela siguiente) y devuelve cuál de las tres barreras salta antes: stop, objetivo o
   tiempo. Resultado = retorno neto de costes. Con el diario, la etiqueta es el resultado real de la operación
   cerrada (precio real + todos los costes), que es la misma idea con las barreras reales (stop, salida, tiempo).
2. **Variables** (``proposal_features``): solo lo que se sabía al proponer (probabilidad, stop, acuerdo entre
   estrategias, convicción, tamaño). La MISMA función se usa al entrenar y al filtrar, así que no hay sesgo entre ambos.
3. **Modelo**: regresión logística con L2 sobre variables estandarizadas.
4. **Reentreno solo en cada ciclo de walk-forward** (``retrain_every_days`` y ``min_samples``): ajusta con lo antiguo,
   purga + embargo, mide la pérdida logarítmica fuera de muestra y solo se APRUEBA si mejora a la tasa de acierto sola.
5. **Versiones con fecha y métricas** (``MetaStore``, un JSON): se guardan todas (también las rechazadas),
   ``rollback`` vuelve a una anterior aprobada y la fija (``pinned``) hasta que alguien llame a ``unpin``.
6. **Filtro** (``MetaFilter``): lo usa ``VotingDirector`` con un hook mínimo. Sin modelo aprobado deja pasar todo (como
   si estuviera apagado) y lo dice en el motivo.

Point-in-time: solo se entrena con operaciones con ``closed_at <= now``; una etiqueta que necesita velas aún no
disponibles devuelve ``None`` (no se rellena con el futuro).
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.config import load_config
from core.contracts import Bar, DecisionRecord, Direction, Fill, Instrument, RiskDecision, TradeProposal
from core.files import write_text
from portfolio.ml_weights import _entry_decision, _sigmoid
from portfolio.voting import signal_vote

_SIGN = {Direction.LONG: 1.0, Direction.SHORT: -1.0}
FEATURES = ("edge", "stop", "n_favor", "agreement", "conviction", "fraction")
_MAX_LOG = 500


# --- configuración ------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MetaLabelConfig:
    """Parámetros de ``config/meta_label.example.yaml``."""

    enabled: bool = False
    threshold: float = 0.5
    model_path: Path = Path("engine_state/meta_label.json")
    min_samples: int = 60
    min_test: int = 10
    retrain_every_days: int = 63
    holdout_fraction: float = 0.3
    embargo_days: int = 5
    l2: float = 1.0
    iterations: int = 1000
    learning_rate: float = 0.2
    min_improvement: float = 0.0
    target_multiple: float = 2.0  # barrera de objetivo = múltiplo del stop (solo para etiquetas por velas)
    max_bars: int = 20  # barrera de tiempo (solo para etiquetas por velas)

    def __post_init__(self) -> None:
        if not 0 < self.threshold < 1:
            raise ValueError("meta_label: threshold debe estar entre 0 y 1")
        if self.min_samples < 30 or self.min_test < 5:
            raise ValueError("meta_label: min_samples >= 30 y min_test >= 5")
        if self.retrain_every_days < 1 or self.embargo_days < 0:
            raise ValueError("meta_label: retrain_every_days >= 1 y embargo_days >= 0")
        if not 0.1 <= self.holdout_fraction <= 0.5:
            raise ValueError("meta_label: holdout_fraction entre 0,1 y 0,5")
        if self.l2 < 0 or self.iterations < 1 or not self.learning_rate > 0:
            raise ValueError("meta_label: l2 >= 0, iterations >= 1 y learning_rate > 0")
        if self.target_multiple <= 0 or self.max_bars < 1:
            raise ValueError("meta_label: target_multiple > 0 y max_bars >= 1")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MetaLabelConfig:
        unknown = set(data) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"meta_label: claves desconocidas {sorted(unknown)}")
        values: dict[str, Any] = dict(data)
        if "model_path" in values:
            values["model_path"] = Path(str(values["model_path"]))
        return cls(**values)

    @classmethod
    def from_config(cls) -> MetaLabelConfig:
        return cls.from_dict(load_config("meta_label"))


# --- muestras y etiquetas -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MetaSample:
    """Una señal ya resuelta: variables conocidas al decidir y resultado neto de costes."""

    instrument: Instrument
    opened_at: datetime
    closed_at: datetime
    direction: Direction
    features: Mapping[str, float]
    votes: Mapping[str, float]  # strategy_id → voto × signo de la operación (para validación continua, C28)
    net_r: float  # resultado neto de costes en múltiplos del riesgo asumido
    won: bool


def proposal_features(proposal: TradeProposal) -> dict[str, float]:
    """Variables de una propuesta, usando solo lo que se sabía al hacerla (misma función al entrenar y al filtrar)."""
    favor = [s for s in proposal.contributing_signals if s.direction is proposal.direction]
    against = [s for s in proposal.contributing_signals if s.direction not in (proposal.direction, Direction.FLAT)]
    conviction = [s.strength * s.confidence for s in favor]
    return {
        "edge": proposal.probability - 0.5,
        "stop": proposal.stop_distance,
        "n_favor": float(len(favor)),
        "agreement": len(favor) / max(1, len(favor) + len(against)),
        "conviction": sum(conviction) / len(conviction) if conviction else 0.0,
        "fraction": proposal.proposed_fraction,
    }


def samples_from_journal(decisions: Sequence[DecisionRecord], fills: Sequence[Fill]) -> list[MetaSample]:
    """Operaciones cerradas del diario o del backtest (de posición 0 a 0), netas de costes, con las variables de la
    decisión que las abrió. Sin decisión de entrada reconocible o aún abierta → se descarta."""
    entries: dict[Instrument, list[DecisionRecord]] = {}
    for d in decisions:
        if d.verdict.decision is RiskDecision.BLOCK or d.verdict.proposal.direction not in _SIGN:
            continue
        entries.setdefault(d.verdict.proposal.instrument, []).append(d)
    by_instrument: dict[Instrument, list[Fill]] = {}
    for f in fills:
        by_instrument.setdefault(f.instrument, []).append(f)

    out: list[MetaSample] = []
    for instrument, own in by_instrument.items():
        own.sort(key=lambda f: f.filled_at)
        position = 0.0
        cash = 0.0
        invested = 0.0  # valor de TODAS las compras de la entrada: IBKR puede ejecutar una orden en varios trozos
        opened_at: datetime | None = None
        for f in own:
            if opened_at is None and position == 0:
                opened_at, cash, invested = f.filled_at, 0.0, 0.0
            if position * f.quantity >= 0:  # abre o amplía (no reduce)
                invested += abs(f.quantity) * f.price
            position += f.quantity
            cash += -f.quantity * f.price - f.costs
            if abs(position) < 1e-9 and opened_at is not None:
                decision = _entry_decision(entries.get(instrument, []), opened_at)
                if decision is not None:
                    proposal = decision.verdict.proposal
                    sign = _SIGN[proposal.direction]
                    risked = invested * proposal.stop_distance
                    won = cash > 0
                    net_r = cash / risked if risked > 0 else (1.0 if won else -1.0)
                    votes = {s.strategy_id: sign * signal_vote(s) for s in proposal.contributing_signals}
                    out.append(
                        MetaSample(
                            instrument,
                            opened_at,
                            f.filled_at,
                            proposal.direction,
                            proposal_features(proposal),
                            votes,
                            net_r,
                            won,
                        )
                    )
                position, opened_at = 0.0, None
    out.sort(key=lambda s: s.closed_at)
    return out


@dataclass(frozen=True, slots=True)
class BarrierResult:
    outcome: str  # "stop", "objetivo" o "tiempo"
    exit_time: datetime  # cuándo se conoce el resultado (``available_at`` de la vela de salida)
    net_return: float  # retorno de la operación neto de costes (fracción del precio de entrada)


def triple_barrier(
    bars: Sequence[Bar],
    direction: Direction,
    stop_distance: float,
    target_distance: float,
    max_bars: int,
    cost_fraction: float,
) -> BarrierResult | None:
    """Etiqueta de triple barrera. ``bars`` = velas POSTERIORES a la decisión: entra en la apertura de la primera.

    Dentro de una vela, si tocara stop y objetivo a la vez, gana el stop (lado prudente). Un hueco más allá del stop
    sale a la apertura (peor precio). Si no salta ninguna barrera y aún faltan velas para ``max_bars`` → ``None``:
    todavía no se sabe (no se rellena con el futuro). El retorno es neto de ``cost_fraction`` (ida y vuelta).
    """
    sign = _SIGN.get(direction)
    if sign is None or stop_distance <= 0 or target_distance <= 0 or max_bars < 1 or not bars:
        return None
    entry = bars[0].open
    stop_px = entry * (1 - sign * stop_distance)
    target_px = entry * (1 + sign * target_distance)
    last = min(max_bars, len(bars))
    for i in range(last):
        b = bars[i]
        hit_stop = b.low <= stop_px if sign > 0 else b.high >= stop_px
        hit_target = b.high >= target_px if sign > 0 else b.low <= target_px
        if hit_stop:
            gap = (min(b.open, stop_px) if sign > 0 else max(b.open, stop_px)) if i > 0 else stop_px
            return BarrierResult("stop", b.available_at, sign * (gap / entry - 1) - cost_fraction)
        if hit_target:
            return BarrierResult("objetivo", b.available_at, sign * (target_px / entry - 1) - cost_fraction)
    if len(bars) < max_bars:
        return None
    b = bars[last - 1]
    return BarrierResult("tiempo", b.available_at, sign * (b.close / entry - 1) - cost_fraction)


def sample_from_barrier(
    proposal: TradeProposal, bars: Sequence[Bar], cfg: MetaLabelConfig, cost_fraction: float
) -> MetaSample | None:
    """Etiqueta una propuesta (con o sin orden real) con la triple barrera. ``bars`` = velas posteriores a
    ``proposal.created_at``. ``None`` si aún no se resuelve o la propuesta no es de entrada."""
    after = [b for b in bars if b.timestamp > proposal.created_at]
    result = triple_barrier(
        after,
        proposal.direction,
        proposal.stop_distance,
        proposal.stop_distance * cfg.target_multiple,
        cfg.max_bars,
        cost_fraction,
    )
    if result is None:
        return None
    sign = _SIGN[proposal.direction]
    votes = {s.strategy_id: sign * signal_vote(s) for s in proposal.contributing_signals}
    return MetaSample(
        proposal.instrument,
        proposal.created_at,
        result.exit_time,
        proposal.direction,
        proposal_features(proposal),
        votes,
        result.net_return / proposal.stop_distance,
        result.net_return > 0,
    )


# --- modelo -------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MetaModel:
    """Una versión del modelo. Solo se usa si ``approved``."""

    version: int
    trained_at: datetime
    data_end: datetime
    n_samples: int
    means: Mapping[str, float]
    stds: Mapping[str, float]
    intercept: float
    betas: Mapping[str, float]
    approved: bool
    metrics: Mapping[str, float] = field(default_factory=dict)  # test_log_loss, base_log_loss, test_brier, test_n...
    notes: str = ""

    def probability(self, features: Mapping[str, float]) -> float:
        z = self.intercept
        for name, beta in self.betas.items():
            std = self.stds.get(name, 0.0)
            if std > 0:
                z += beta * (features.get(name, 0.0) - self.means.get(name, 0.0)) / std
        return _sigmoid(z)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "trained_at": self.trained_at.isoformat(),
            "data_end": self.data_end.isoformat(),
            "n_samples": self.n_samples,
            "means": dict(self.means),
            "stds": dict(self.stds),
            "intercept": self.intercept,
            "betas": dict(self.betas),
            "approved": self.approved,
            "metrics": dict(self.metrics),
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> MetaModel:
        return cls(
            version=int(data["version"]),
            trained_at=datetime.fromisoformat(str(data["trained_at"])).astimezone(UTC),
            data_end=datetime.fromisoformat(str(data["data_end"])).astimezone(UTC),
            n_samples=int(data["n_samples"]),
            means={str(k): float(v) for k, v in dict(data["means"]).items()},
            stds={str(k): float(v) for k, v in dict(data["stds"]).items()},
            intercept=float(data["intercept"]),
            betas={str(k): float(v) for k, v in dict(data["betas"]).items()},
            approved=bool(data["approved"]),
            metrics={str(k): float(v) for k, v in dict(data.get("metrics", {})).items()},
            notes=str(data.get("notes", "")),
        )


def _standardise(samples: Sequence[MetaSample]) -> tuple[dict[str, float], dict[str, float]]:
    means: dict[str, float] = {}
    stds: dict[str, float] = {}
    n = len(samples)
    for name in FEATURES:
        values = [s.features.get(name, 0.0) for s in samples]
        mean = sum(values) / n
        var = sum((v - mean) ** 2 for v in values) / n
        means[name] = mean
        stds[name] = math.sqrt(var) if var > 1e-18 else 0.0  # variable constante: no aporta (queda fuera)
    return means, stds


def _fit(samples: Sequence[MetaSample], cfg: MetaLabelConfig, *, use_features: bool) -> MetaModel:
    """Ajuste determinista (descenso de gradiente con nº fijo de pasos). ``use_features=False`` = solo la constante."""
    n = len(samples)
    means, stds = _standardise(samples)
    names = [k for k in FEATURES if use_features and stds[k] > 0]
    xs = [[(s.features.get(k, 0.0) - means[k]) / stds[k] for k in names] for s in samples]
    ys = [1.0 if s.won else 0.0 for s in samples]
    b0 = 0.0
    beta = [0.0] * len(names)
    for _ in range(cfg.iterations):
        g0 = 0.0
        g = [0.0] * len(names)
        for x, y in zip(xs, ys, strict=True):
            err = _sigmoid(b0 + sum(bj * xj for bj, xj in zip(beta, x, strict=True))) - y
            g0 += err
            for j, xj in enumerate(x):
                g[j] += err * xj
        b0 -= cfg.learning_rate * g0 / n
        beta = [bj - cfg.learning_rate * (gj / n + cfg.l2 * bj / n) for bj, gj in zip(beta, g, strict=True)]
    return MetaModel(
        version=0,
        trained_at=datetime.min.replace(tzinfo=UTC),
        data_end=datetime.min.replace(tzinfo=UTC),
        n_samples=n,
        means=means,
        stds=stds,
        intercept=b0,
        betas=dict(zip(names, beta, strict=True)),
        approved=False,
    )


def _log_loss(model: MetaModel, samples: Sequence[MetaSample]) -> float:
    eps = 1e-12
    total = 0.0
    for s in samples:
        p = min(1 - eps, max(eps, model.probability(s.features)))
        total += -math.log(p) if s.won else -math.log(1 - p)
    return total / len(samples)


def _brier(model: MetaModel, samples: Sequence[MetaSample]) -> float:
    return sum((model.probability(s.features) - (1.0 if s.won else 0.0)) ** 2 for s in samples) / len(samples)


def _purged_split(samples: Sequence[MetaSample], cfg: MetaLabelConfig) -> tuple[list[MetaSample], list[MetaSample]]:
    cut = int(len(samples) * (1 - cfg.holdout_fraction))
    train = list(samples[:cut])
    if not train:
        return [], []
    limit = max(s.closed_at for s in train) + timedelta(days=cfg.embargo_days)
    return train, [s for s in samples[cut:] if s.opened_at > limit]


def train_model(samples: Sequence[MetaSample], cfg: MetaLabelConfig, *, version: int, now: datetime) -> MetaModel:
    """Valida fuera de muestra (walk-forward con purga + embargo) y, si pasa, ajusta con todo."""
    ordered = sorted(samples, key=lambda s: s.closed_at)
    data_end = ordered[-1].closed_at
    train, test = _purged_split(ordered, cfg)

    def build(model: MetaModel, **kw: Any) -> MetaModel:
        return MetaModel(**{**{f: getattr(model, f) for f in MetaModel.__dataclass_fields__}, **kw})

    if len(test) < cfg.min_test:
        empty = _fit(ordered, cfg, use_features=False)
        return build(
            empty,
            version=version,
            trained_at=now,
            data_end=data_end,
            approved=False,
            notes=f"rechazado: solo {len(test)} operaciones fuera de muestra (mínimo {cfg.min_test})",
        )
    candidate = _fit(train, cfg, use_features=True)
    base = _fit(train, cfg, use_features=False)
    cand_loss, base_loss = _log_loss(candidate, test), _log_loss(base, test)
    approved = cand_loss <= base_loss - cfg.min_improvement
    final = _fit(ordered, cfg, use_features=True) if approved else candidate
    return build(
        final,
        version=version,
        trained_at=now,
        data_end=data_end,
        n_samples=len(ordered),
        approved=approved,
        metrics={
            "test_n": float(len(test)),
            "test_log_loss": cand_loss,
            "base_log_loss": base_loss,
            "test_brier": _brier(candidate, test),
            "win_rate": sum(1 for s in ordered if s.won) / len(ordered),
        },
        notes="aprobado: mejora fuera de muestra" if approved else "rechazado: no mejora a la tasa de acierto sola",
    )


# --- versiones ----------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class MetaStore:
    """Historial de versiones en un JSON. La activa es la última aprobada, salvo que un ``rollback`` la haya fijado."""

    path: Path
    versions: list[MetaModel] = field(default_factory=list)
    active_version: int | None = None
    pinned: bool = False

    @classmethod
    def load(cls, path: Path) -> MetaStore:
        if not path.exists():
            return cls(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        active = data.get("active_version")
        return cls(
            path,
            [MetaModel.from_dict(v) for v in data.get("versions", [])],
            None if active is None else int(active),
            bool(data.get("pinned", False)),
        )

    def save(self) -> None:
        payload = {
            "versions": [v.to_dict() for v in self.versions],
            "active_version": self.active_version,
            "pinned": self.pinned,
        }
        write_text(self.path, json.dumps(payload, indent=2))

    @property
    def last(self) -> MetaModel | None:
        return self.versions[-1] if self.versions else None

    def get(self, version: int) -> MetaModel | None:
        return next((v for v in self.versions if v.version == version), None)

    @property
    def active(self) -> MetaModel | None:
        if self.active_version is not None:
            chosen = self.get(self.active_version)
            if chosen is not None and chosen.approved:
                return chosen
        for v in reversed(self.versions):
            if v.approved:
                return v
        return None

    def add(self, model: MetaModel) -> None:
        """Guarda la versión; si está aprobada y no hay un rollback fijado, pasa a ser la activa."""
        self.versions.append(model)
        if model.approved and not self.pinned:
            self.active_version = model.version

    def rollback(self, version: int | None = None) -> MetaModel:
        """Vuelve a una versión aprobada anterior (por defecto, la aprobada anterior a la activa) y la fija: los
        reentrenos siguientes se guardan pero no la sustituyen hasta ``unpin``."""
        current = self.active
        if version is None:
            older = [v for v in self.versions if v.approved and (current is None or v.version < current.version)]
            if not older:
                raise ValueError("no hay una versión aprobada anterior a la activa")
            target = older[-1]
        else:
            found = self.get(version)
            if found is None or not found.approved:
                raise ValueError(f"la versión {version} no existe o no está aprobada")
            target = found
        self.active_version, self.pinned = target.version, True
        return target

    def unpin(self) -> None:
        """Quita la fijación: vuelve a usarse la última versión aprobada."""
        self.pinned = False
        self.active_version = None


@dataclass(frozen=True, slots=True)
class MetaTrainResult:
    model: MetaModel | None  # None = no tocaba reentrenar
    message: str


def retrain_meta(
    decisions: Sequence[DecisionRecord],
    fills: Sequence[Fill],
    cfg: MetaLabelConfig,
    now: datetime,
    *,
    store: MetaStore | None = None,
    extra_samples: Sequence[MetaSample] = (),
    force: bool = False,
) -> MetaTrainResult:
    """Un ciclo de reentreno. Solo si toca (``retrain_every_days``) y hay ``min_samples`` operaciones cerradas en
    ``now``. ``extra_samples`` = etiquetas de triple barrera de señales sin orden real (backtest). Guarda la versión
    nueva, aprobada o no."""
    store = store if store is not None else MetaStore.load(cfg.model_path)
    last = store.last
    if not force and last is not None and now < last.trained_at + timedelta(days=cfg.retrain_every_days):
        due = (last.trained_at + timedelta(days=cfg.retrain_every_days)).date()
        return MetaTrainResult(None, f"no toca reentrenar hasta {due}")
    samples = [s for s in (*samples_from_journal(decisions, fills), *extra_samples) if s.closed_at <= now]
    if len(samples) < cfg.min_samples:
        return MetaTrainResult(None, f"solo {len(samples)} operaciones cerradas (mínimo {cfg.min_samples})")
    version = (last.version + 1) if last is not None else 1
    model = train_model(samples, cfg, version=version, now=now)
    store.add(model)
    store.save()
    return MetaTrainResult(model, f"v{model.version}: {model.notes} ({model.n_samples} operaciones)")


# --- filtro del director ------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MetaDecision:
    """Lo que decidió el filtro con una entrada propuesta (se guarda en ``VotingDirector.meta_log``)."""

    at: datetime
    symbol: str
    allowed: bool
    probability: float | None  # None = sin modelo aprobado
    threshold: float
    version: int | None
    reason: str


class MetaFilter:
    """Filtro opcional del director: ``evaluate(proposal)`` devuelve si se opera y por qué."""

    def __init__(self, store: MetaStore, cfg: MetaLabelConfig) -> None:
        self.store = store
        self.cfg = cfg

    @classmethod
    def from_config(cls, cfg: MetaLabelConfig | None = None) -> MetaFilter | None:
        """El filtro configurado, o ``None`` si ``enabled`` es falso (por defecto)."""
        cfg = cfg if cfg is not None else MetaLabelConfig.from_config()
        return cls(MetaStore.load(cfg.model_path), cfg) if cfg.enabled else None

    def evaluate(self, proposal: TradeProposal) -> MetaDecision:
        model = self.store.active
        symbol = proposal.instrument.symbol
        if model is None:
            return MetaDecision(
                proposal.created_at, symbol, True, None, self.cfg.threshold, None, "meta-label: sin modelo aprobado"
            )
        p = model.probability(proposal_features(proposal))
        ok = p >= self.cfg.threshold
        why = (
            f"meta-label v{model.version}: p(gana tras costes)={p:.3f} "
            f"{'>=' if ok else '<'} umbral {self.cfg.threshold:.2f}"
        )
        return MetaDecision(
            proposal.created_at, symbol, ok, p, self.cfg.threshold, model.version, why if ok else f"sin entrada: {why}"
        )
