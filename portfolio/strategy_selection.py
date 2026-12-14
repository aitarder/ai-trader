"""Validación continua de estrategias (bloque C28): quita peso a las que dejan de ganar y lo da a las que ganan.

Cada semana (``every_days``) o cada ``every_n_trades`` operaciones nuevas, ``run_selection`` recalcula, con el diario y
el backtest (operaciones cerradas, netas de costes, en múltiplos de riesgo R), el rendimiento de cada estrategia:

- A cada operación cerrada se le asigna a las estrategias que votaban A FAVOR, en proporción a su voto.
- Con las últimas ``lookback_trades`` de cada estrategia: media ``m`` de R y ``t = m·√n / s``. Hace falta
  ``min_trades``; con menos, no se toca nada.
- Histéresis: ``t >= promote_t`` sube el multiplicador un ``step``; ``t <= demote_t`` lo baja un ``step``; entre ambos
  umbrales se mantiene. Además un mismo valor no cambia más de una vez cada ``cooldown_days``.
- Límites: el multiplicador siempre queda en ``[min_multiplier, max_multiplier]`` (nunca se apaga del todo: apagar una
  estrategia es cosa de la validación).
- **Nunca activa lo que no ha aprobado la validación**: una estrategia que no está en ``approved`` no sube (como mucho
  baja), y si su multiplicador es 0 se queda en 0.
- Cada cambio queda en el registro del archivo con su motivo. Point-in-time: solo cuentan operaciones con
  ``closed_at <= now``.

El resultado se guarda en un JSON (``state_path``) que el director lee (``VotingDirector(strategy_state_path=...)``).
Las operaciones del backtest deben ser las de la parte fuera de muestra del walk-forward; el diario de paper/real
lo es por construcción.
"""

from __future__ import annotations

import json
import math
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.config import load_config
from portfolio.meta_label import MetaSample

_MAX_LOG = 500
_HARD_MAX = 10.0  # tope de PortfolioParams para multiplicadores


@dataclass(frozen=True, slots=True)
class SelectionConfig:
    """Parámetros de ``config/strategy_selection.example.yaml``."""

    enabled: bool = False
    state_path: Path = Path("engine_state/strategy_weights.json")
    every_days: int = 7
    every_n_trades: int = 0  # 0 = solo por calendario
    lookback_trades: int = 40
    min_trades: int = 20
    promote_t: float = 1.0
    demote_t: float = -0.5
    step: float = 0.25
    min_multiplier: float = 0.25
    max_multiplier: float = 1.5
    cooldown_days: int = 7

    def __post_init__(self) -> None:
        if self.every_days < 1 or self.every_n_trades < 0 or self.cooldown_days < 0:
            raise ValueError("strategy_selection: every_days >= 1, every_n_trades >= 0, cooldown_days >= 0")
        if self.min_trades < 5 or self.lookback_trades < self.min_trades:
            raise ValueError("strategy_selection: min_trades >= 5 y lookback_trades >= min_trades")
        if not self.demote_t < self.promote_t:
            raise ValueError("strategy_selection: demote_t debe ser menor que promote_t (banda de histéresis)")
        if self.step <= 0:
            raise ValueError("strategy_selection: step > 0")
        if not 0 < self.min_multiplier <= 1 <= self.max_multiplier <= _HARD_MAX:
            raise ValueError(f"strategy_selection: 0 < min_multiplier <= 1 <= max_multiplier <= {_HARD_MAX}")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SelectionConfig:
        unknown = set(data) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"strategy_selection: claves desconocidas {sorted(unknown)}")
        values: dict[str, Any] = dict(data)
        if "state_path" in values:
            values["state_path"] = Path(str(values["state_path"]))
        return cls(**values)

    @classmethod
    def from_config(cls) -> SelectionConfig:
        return cls.from_dict(load_config("strategy_selection"))


@dataclass(frozen=True, slots=True)
class StrategyRecord:
    multiplier: float = 1.0
    last_change_at: datetime | None = None
    n: int = 0
    mean_r: float | None = None
    t_stat: float | None = None
    reason: str = "sin datos"

    def to_dict(self) -> dict[str, Any]:
        return {
            "multiplier": self.multiplier,
            "last_change_at": None if self.last_change_at is None else self.last_change_at.isoformat(),
            "n": self.n,
            "mean_r": self.mean_r,
            "t_stat": self.t_stat,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> StrategyRecord:
        last = d.get("last_change_at")
        return cls(
            float(d["multiplier"]),
            None if last is None else datetime.fromisoformat(str(last)).astimezone(UTC),
            int(d.get("n", 0)),
            None if d.get("mean_r") is None else float(d["mean_r"]),
            None if d.get("t_stat") is None else float(d["t_stat"]),
            str(d.get("reason", "")),
        )


@dataclass(slots=True)
class SelectionState:
    """Contenido del archivo de estado: multiplicadores vigentes + registro de cambios con motivo."""

    path: Path
    strategies: dict[str, StrategyRecord] = field(default_factory=dict)
    last_run_at: datetime | None = None
    last_run_trades: int = 0
    log: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> SelectionState:
        if not path.exists():
            return cls(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        last = data.get("last_run_at")
        return cls(
            path,
            {k: StrategyRecord.from_dict(v) for k, v in data.get("strategies", {}).items()},
            None if last is None else datetime.fromisoformat(str(last)).astimezone(UTC),
            int(data.get("last_run_trades", 0)),
            list(data.get("log", [])),
        )

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        payload = {
            "last_run_at": None if self.last_run_at is None else self.last_run_at.isoformat(),
            "last_run_trades": self.last_run_trades,
            "multipliers": {k: v.multiplier for k, v in sorted(self.strategies.items())},
            "strategies": {k: v.to_dict() for k, v in sorted(self.strategies.items())},
            "log": self.log[-_MAX_LOG:],
        }
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self.path)


def load_multipliers(path: Path) -> dict[str, float]:
    """Multiplicadores por estrategia para el director. Archivo ausente o roto → ``{}`` (pesos sin tocar); nunca
    lanza, porque un archivo de estado dañado no debe parar el motor."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        raw = data.get("multipliers", {})
        return {
            str(k): min(_HARD_MAX, max(0.0, float(v)))
            for k, v in raw.items()
            if isinstance(v, int | float) and math.isfinite(float(v))
        }
    except (OSError, ValueError, AttributeError):
        return {}


def strategy_returns(samples: Sequence[MetaSample], now: datetime) -> dict[str, list[float]]:
    """R neto atribuido a cada estrategia (solo las que votaban a favor, en proporción a su voto), por orden de
    cierre. Solo operaciones cerradas en ``now`` o antes."""
    out: dict[str, list[float]] = {}
    for s in sorted((s for s in samples if s.closed_at <= now), key=lambda s: s.closed_at):
        favor = {k: v for k, v in s.votes.items() if v > 0}
        total = sum(favor.values())
        if total <= 0:
            continue
        for k, v in favor.items():
            out.setdefault(k, []).append(s.net_r * (v / total) * len(favor))
    return out


def _t_stat(values: Sequence[float]) -> tuple[float, float]:
    n = len(values)
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    if var <= 1e-18:
        return mean, (math.inf if mean > 0 else -math.inf if mean < 0 else 0.0)
    return mean, mean * math.sqrt(n) / math.sqrt(var)


def is_due(cfg: SelectionConfig, state: SelectionState, now: datetime, n_trades: int) -> bool:
    if state.last_run_at is None:
        return True
    if now >= state.last_run_at + timedelta(days=cfg.every_days):
        return True
    return cfg.every_n_trades > 0 and n_trades - state.last_run_trades >= cfg.every_n_trades


def run_selection(
    samples: Sequence[MetaSample],
    approved: Collection[str],
    cfg: SelectionConfig,
    now: datetime,
    *,
    state: SelectionState | None = None,
    force: bool = False,
) -> tuple[SelectionState, list[dict[str, Any]]]:
    """Un ciclo de validación continua. Devuelve el estado (ya guardado) y los cambios hechos, cada uno con motivo.

    ``approved`` = estrategias que han pasado la validación (walk-forward, Sharpe deflactado…). Si no toca todavía
    (``every_days`` / ``every_n_trades``), no hace nada salvo que ``force``."""
    state = state if state is not None else SelectionState.load(cfg.state_path)
    closed = [s for s in samples if s.closed_at <= now]
    if not force and not is_due(cfg, state, now, len(closed)):
        return state, []
    changes: list[dict[str, Any]] = []
    returns = strategy_returns(closed, now)
    for sid in sorted(set(returns) | set(state.strategies)):
        rec = state.strategies.get(sid, StrategyRecord())
        values = returns.get(sid, [])[-cfg.lookback_trades :]
        ok = sid in approved
        new_mult, reason = rec.multiplier, rec.reason
        mean_r, t = rec.mean_r, rec.t_stat
        if len(values) < cfg.min_trades:
            reason = f"sin cambio: {len(values)} operaciones (mínimo {cfg.min_trades})"
            mean_r, t = None, None
        else:
            mean_r, t = _t_stat(values)
            until = None if rec.last_change_at is None else rec.last_change_at + timedelta(days=cfg.cooldown_days)
            if until is not None and now < until:
                reason = f"sin cambio: enfriamiento hasta {until.date()}"
            elif t >= cfg.promote_t:
                if not ok:
                    reason = "sin cambio: gana, pero no ha aprobado la validación (no se activa ni se sube)"
                elif rec.multiplier <= 0:
                    reason = "sin cambio: multiplicador 0 (apagada por la validación)"
                else:
                    new_mult = min(cfg.max_multiplier, rec.multiplier + cfg.step)
                    reason = f"sube: R medio {mean_r:+.3f}, t={t:.2f} >= {cfg.promote_t:g} ({len(values)} operaciones)"
            elif t <= cfg.demote_t:
                new_mult = max(cfg.min_multiplier, rec.multiplier - cfg.step) if rec.multiplier > 0 else 0.0
                reason = f"baja: R medio {mean_r:+.3f}, t={t:.2f} <= {cfg.demote_t:g} ({len(values)} operaciones)"
            else:
                reason = f"se mantiene: t={t:.2f} dentro de la banda ({cfg.demote_t:g}, {cfg.promote_t:g})"
        changed = abs(new_mult - rec.multiplier) > 1e-12
        if changed:
            changes.append(
                {"at": now.isoformat(), "strategy": sid, "from": rec.multiplier, "to": new_mult, "reason": reason}
            )
        state.strategies[sid] = StrategyRecord(
            new_mult, now if changed else rec.last_change_at, len(values), mean_r, t, reason
        )
    state.log.extend(changes)
    del state.log[:-_MAX_LOG]
    state.last_run_at, state.last_run_trades = now, len(closed)
    state.save()
    return state, changes
