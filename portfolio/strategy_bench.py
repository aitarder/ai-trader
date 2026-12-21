"""Banquillo de estrategias: la que lleva una mala racha EN REAL deja de votar hasta que se recupera EN SIMULACIÓN.

Un trader profesional deja de usar una herramienta que le está fallando, pero no la tira: la sigue probando aparte y
la vuelve a usar cuando demuestra que ha vuelto a funcionar. Aquí:

1. Cada ``every_days`` (una semana) ``run_bench`` mide, con las operaciones CERRADAS del diario de paper/real (netas de
   costes, en múltiplos del riesgo R), cómo le va a cada estrategia que vota. A cada operación se le atribuye a las
   estrategias que votaban a favor, en proporción a su voto (``portfolio.strategy_selection.strategy_returns``).
2. **Mala racha**: con al menos ``min_trades`` de sus últimas ``lookback_trades`` operaciones, R medio
   ``< bench_mean_r`` y ``t = media·√n / desviación <= bench_t``. Esa estrategia va al banquillo: el director quita
   su voto (``VotingDirector(bench_path=...)``), así que ni suma ni resta en la votación.
3. **Recuperación**: pasados ``min_bench_days`` en el banquillo, se simula esa estrategia SOLA (mismo motor, costes
   reales, velas de los últimos ``sim_days``). Si en la simulación hace al menos ``sim_min_trades`` operaciones con
   R medio ``> recover_mean_r`` y ``t >= recover_t``, vuelve a votar. Si la simulación falla, sigue en el banquillo.
4. Nunca se deja votando a menos de ``min_voting`` estrategias: si hay más candidatas, van al banquillo las peores.
5. Tras volver, solo cuentan sus operaciones cerradas DESPUÉS de volver (las viejas ya se pagaron con el banquillo).

Es determinista y point-in-time (solo operaciones con ``closed_at <= now``). No toca riesgo, tamaño ni capital, y no
se aplica al backtest (que tiene que dar lo mismo hoy y mañana). Cada cambio queda en el archivo con su motivo.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.config import load_config
from portfolio.meta_label import MetaSample
from portfolio.strategy_selection import strategy_returns

_MAX_LOG = 500

# (id de estrategia, desde, hasta) -> R neto de cada operación simulada, por orden de cierre
Simulator = Callable[[str, datetime, datetime], Sequence[float]]


@dataclass(frozen=True, slots=True)
class BenchConfig:
    """Parámetros de ``config/strategy_bench.example.yaml``."""

    enabled: bool = False
    state_path: Path = Path("engine_state/strategy_bench.json")
    every_days: int = 7
    lookback_trades: int = 12
    min_trades: int = 6
    bench_mean_r: float = 0.0
    bench_t: float = -1.0
    min_bench_days: int = 7
    sim_days: int = 30
    sim_min_trades: int = 5
    recover_mean_r: float = 0.0
    recover_t: float = 0.5
    min_voting: int = 3

    def __post_init__(self) -> None:
        if self.every_days < 1 or self.min_bench_days < 0 or self.sim_days < 1:
            raise ValueError("strategy_bench: every_days >= 1, min_bench_days >= 0 y sim_days >= 1")
        if self.min_trades < 3 or self.lookback_trades < self.min_trades or self.sim_min_trades < 3:
            raise ValueError("strategy_bench: min_trades >= 3, lookback_trades >= min_trades y sim_min_trades >= 3")
        if self.min_voting < 1:
            raise ValueError("strategy_bench: min_voting >= 1")
        for name in ("bench_mean_r", "bench_t", "recover_mean_r", "recover_t"):
            if not math.isfinite(float(getattr(self, name))):
                raise ValueError(f"strategy_bench: {name} debe ser un número finito")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BenchConfig:
        unknown = set(data) - set(cls.__dataclass_fields__)
        if unknown:
            raise ValueError(f"strategy_bench: claves desconocidas {sorted(unknown)}")
        values: dict[str, Any] = dict(data)
        if "state_path" in values:
            values["state_path"] = Path(str(values["state_path"]))
        return cls(**values)

    @classmethod
    def from_config(cls) -> BenchConfig:
        return cls.from_dict(load_config("strategy_bench"))


@dataclass(frozen=True, slots=True)
class BenchEntry:
    """Una estrategia en el banquillo."""

    since: datetime
    reason: str
    checked: str = "sin simular todavía"

    def to_dict(self) -> dict[str, Any]:
        return {"since": self.since.isoformat(), "reason": self.reason, "checked": self.checked}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> BenchEntry:
        return cls(datetime.fromisoformat(str(d["since"])).astimezone(UTC), str(d["reason"]), str(d.get("checked", "")))


@dataclass(slots=True)
class BenchState:
    """Contenido del archivo: quién está en el banquillo, cuándo volvió cada una y el registro de cambios."""

    path: Path
    benched: dict[str, BenchEntry] = field(default_factory=dict)
    released_at: dict[str, datetime] = field(default_factory=dict)
    last_run_at: datetime | None = None
    last_report: dict[str, str] = field(default_factory=dict)
    log: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> BenchState:
        if not path.exists():
            return cls(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        last = data.get("last_run_at")
        return cls(
            path,
            {k: BenchEntry.from_dict(v) for k, v in data.get("benched", {}).items()},
            {k: datetime.fromisoformat(str(v)).astimezone(UTC) for k, v in data.get("released_at", {}).items()},
            None if last is None else datetime.fromisoformat(str(last)).astimezone(UTC),
            {str(k): str(v) for k, v in data.get("last_report", {}).items()},
            list(data.get("log", [])),
        )

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        payload = {
            "last_run_at": None if self.last_run_at is None else self.last_run_at.isoformat(),
            "benched": {k: v.to_dict() for k, v in sorted(self.benched.items())},
            "released_at": {k: v.isoformat() for k, v in sorted(self.released_at.items())},
            "last_report": dict(sorted(self.last_report.items())),
            "log": self.log[-_MAX_LOG:],
        }
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)


def load_benched(path: Path) -> frozenset[str]:
    """Estrategias en el banquillo, para el director. Archivo ausente o roto → ninguna (todas votan); nunca lanza,
    porque un archivo de estado dañado no debe parar el motor."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return frozenset(str(k) for k in data.get("benched", {}))
    except (OSError, ValueError, AttributeError):
        return frozenset()


def is_due(cfg: BenchConfig, state: BenchState, now: datetime) -> bool:
    return state.last_run_at is None or now >= state.last_run_at + timedelta(days=cfg.every_days)


def _mean_t(values: Sequence[float]) -> tuple[float, float]:
    n = len(values)
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / (n - 1) if n > 1 else 0.0
    if var <= 1e-18:
        return mean, (math.inf if mean > 0 else -math.inf if mean < 0 else 0.0)
    return mean, mean * math.sqrt(n) / math.sqrt(var)


def _real_returns(
    samples: Sequence[MetaSample], now: datetime, since: Mapping[str, datetime]
) -> dict[str, list[float]]:
    """R real por estrategia; tras volver del banquillo solo cuentan las operaciones cerradas después."""
    out: dict[str, list[float]] = {}
    for sid in {k for s in samples for k in s.votes}:
        start = since.get(sid)
        own = [s for s in samples if s.closed_at <= now and (start is None or s.closed_at > start)]
        values = strategy_returns(own, now).get(sid)
        if values:
            out[sid] = values
    return out


def run_bench(
    samples: Sequence[MetaSample],
    voting: Collection[str],
    cfg: BenchConfig,
    now: datetime,
    simulate: Simulator,
    *,
    state: BenchState | None = None,
    force: bool = False,
) -> tuple[BenchState, list[dict[str, Any]]]:
    """Una revisión semanal. ``voting`` = estrategias que el motor tiene montadas (votan o están en el banquillo).
    Devuelve el estado (ya guardado) y los cambios, cada uno con su motivo. Si no toca (``every_days``), no hace nada
    salvo que ``force``."""
    state = state if state is not None else BenchState.load(cfg.state_path)
    if not force and not is_due(cfg, state, now):
        return state, []
    changes: list[dict[str, Any]] = []
    report: dict[str, str] = {}

    # 1) Las del banquillo: ¿se han recuperado en simulación?
    for sid, entry in sorted(state.benched.items()):
        if now < entry.since + timedelta(days=cfg.min_bench_days):
            report[sid] = (
                f"en el banquillo: se simula a partir del {(entry.since + timedelta(days=cfg.min_bench_days)).date()}"
            )
            continue
        try:
            values = list(simulate(sid, now - timedelta(days=cfg.sim_days), now))
        except Exception as exc:  # una simulación rota no debe devolver el voto ni parar el motor
            checked = f"simulación fallida ({type(exc).__name__}: {exc}); sigue en el banquillo"
            state.benched[sid] = BenchEntry(entry.since, entry.reason, checked)
            report[sid] = checked
            continue
        if len(values) < cfg.sim_min_trades:
            checked = f"simulación de {cfg.sim_days} días: {len(values)} operaciones (mínimo {cfg.sim_min_trades})"
        else:
            mean, t = _mean_t(values)
            checked = f"simulación de {cfg.sim_days} días: R medio {mean:+.3f}, t={t:.2f} ({len(values)} operaciones)"
            if mean > cfg.recover_mean_r and t >= cfg.recover_t:
                del state.benched[sid]
                state.released_at[sid] = now
                reason = f"vuelve a votar: {checked}"
                changes.append({"at": now.isoformat(), "strategy": sid, "action": "vuelve", "reason": reason})
                report[sid] = reason
                continue
        state.benched[sid] = BenchEntry(entry.since, entry.reason, checked)
        report[sid] = f"sigue en el banquillo: {checked}"

    # 2) Las que votan: ¿alguna en mala racha en real?
    returns = _real_returns(samples, now, state.released_at)
    candidates: list[tuple[float, str, str]] = []
    for sid in sorted(set(voting) - set(state.benched)):
        values = returns.get(sid, [])[-cfg.lookback_trades :]
        if len(values) < cfg.min_trades:
            report[sid] = f"vota: {len(values)} operaciones reales (mínimo {cfg.min_trades} para juzgarla)"
            continue
        mean, t = _mean_t(values)
        detail = f"R medio {mean:+.3f}, t={t:.2f} en sus últimas {len(values)} operaciones reales"
        if mean < cfg.bench_mean_r and t <= cfg.bench_t:
            candidates.append((t, sid, detail))
        else:
            report[sid] = f"vota: {detail}"
    still_voting = len(set(voting) - set(state.benched))
    for _t, sid, detail in sorted(candidates):
        if still_voting - 1 < cfg.min_voting:
            report[sid] = f"vota (mala racha, pero quedarían menos de {cfg.min_voting} votando): {detail}"
            continue
        reason = f"mala racha: {detail}"
        state.benched[sid] = BenchEntry(now, reason)
        still_voting -= 1
        changes.append({"at": now.isoformat(), "strategy": sid, "action": "banquillo", "reason": reason})
        report[sid] = f"al banquillo: {detail}"

    state.log.extend(changes)
    del state.log[:-_MAX_LOG]
    state.last_run_at, state.last_report = now, report
    state.save()
    return state, changes


def describe(change: Mapping[str, Any]) -> str:
    """Un cambio en lenguaje llano (diario y avisos)."""
    sid, reason = change["strategy"], change["reason"]
    if change["action"] == "banquillo":
        return f"Estrategia {sid} al banquillo: su voto deja de contar hasta que se recupere en simulación ({reason})."
    return f"Estrategia {sid} vuelve a votar ({reason})."
