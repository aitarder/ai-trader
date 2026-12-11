"""Presupuesto diario de operaciones, decidido y medido por el director (decisión #34, bloque S35).

Idea: cada operación cuesta comisión, spread y slippage. Si la ventaja neta que el sistema ha demostrado es pequeña
(o no demostrada), conviene operar poco; si es clara, se permiten más entradas. El director lo MIDE con su propio
diario y lo REGISTRA con su motivo. ``risk/`` tiene aparte un techo fijo (``max_trades_per_day``) que nunca se pasa.

Medida (point-in-time: solo operaciones con ``closed_at <= now``, nunca el futuro):
- Cada operación cerrada se expresa en múltiplos de riesgo ``R = resultado neto de costes / riesgo asumido``.
- Con las últimas ``lookback_trades``: media ``m`` y desviación ``s`` de R. Ventaja demostrada = límite inferior
  ``m − z·s/√n`` (así una racha corta de suerte no abre la mano).
- Sin ``min_trades`` operaciones cerradas: se usa ``initial_trades`` (prudente, para poder ir aprendiendo).
- Límite inferior ≤ 0: ``floor_trades`` (por defecto 1: se sigue explorando, pero muy poco).
- Si no: ``floor + (cap − floor) × min(1, límite / full_edge_r)``, redondeado y acotado a ``max_trades``, que a su vez
  nunca pasa del techo fijo de ``risk/`` (``hard_cap``).
Todo determinista: mismas operaciones y misma hora → mismo presupuesto.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any


@dataclass(frozen=True, slots=True)
class TradeOutcome:
    """Una operación cerrada: cuándo, cuánto ganó/perdió NETO de costes y cuánto riesgo se asumió al abrirla."""

    closed_at: datetime
    net_pnl: float
    risked: float  # pérdida máxima prevista al abrir (capital × fracción de riesgo), > 0

    @property
    def r_multiple(self) -> float:
        return self.net_pnl / self.risked


@dataclass(frozen=True, slots=True)
class BudgetConfig:
    """Parámetros de ``daily_budget`` en ``config/portfolio.example.yaml``."""

    enabled: bool = False
    initial_trades: int = 3
    floor_trades: int = 1
    max_trades: int = 8
    min_trades: int = 10  # operaciones cerradas mínimas para fiarse de la medida
    lookback_trades: int = 30
    z: float = 1.0
    full_edge_r: float = 0.20  # ventaja neta (límite inferior, en R) con la que se da el presupuesto completo

    def __post_init__(self) -> None:
        if not 0 <= self.floor_trades <= self.max_trades:
            raise ValueError("daily_budget: hace falta 0 <= floor_trades <= max_trades")
        if not self.floor_trades <= self.initial_trades <= self.max_trades:
            raise ValueError("daily_budget: initial_trades debe estar entre floor_trades y max_trades")
        if self.min_trades < 2 or self.lookback_trades < self.min_trades:
            raise ValueError("daily_budget: min_trades >= 2 y lookback_trades >= min_trades")
        if self.z < 0 or self.full_edge_r <= 0:
            raise ValueError("daily_budget: z >= 0 y full_edge_r > 0")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> BudgetConfig:
        if not data:
            return cls()
        enabled = data.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ValueError("daily_budget.enabled debe ser true o false")
        default = cls()

        def num(key: str, fallback: float) -> float:
            value = data.get(key, fallback)
            if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
                raise ValueError(f"daily_budget.{key} debe ser un número")
            return float(value)

        def whole(key: str, fallback: int) -> int:
            value = num(key, fallback)
            if value != int(value):
                raise ValueError(f"daily_budget.{key} debe ser un entero")
            return int(value)

        return cls(
            enabled=enabled,
            initial_trades=whole("initial_trades", default.initial_trades),
            floor_trades=whole("floor_trades", default.floor_trades),
            max_trades=whole("max_trades", default.max_trades),
            min_trades=whole("min_trades", default.min_trades),
            lookback_trades=whole("lookback_trades", default.lookback_trades),
            z=num("z", default.z),
            full_edge_r=num("full_edge_r", default.full_edge_r),
        )


@dataclass(frozen=True, slots=True)
class BudgetDecision:
    """El presupuesto del día y por qué (se guarda en el registro del director)."""

    day: date
    decided_at: datetime
    max_trades: int
    n_trades: int  # operaciones cerradas usadas en la medida
    mean_r: float | None
    lower_bound_r: float | None
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "day": self.day.isoformat(),
            "decided_at": self.decided_at.isoformat(),
            "max_trades": self.max_trades,
            "n_trades": self.n_trades,
            "mean_r": self.mean_r,
            "lower_bound_r": self.lower_bound_r,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BudgetDecision:
        mean_r, lower = data.get("mean_r"), data.get("lower_bound_r")
        return cls(
            date.fromisoformat(str(data["day"])),
            datetime.fromisoformat(str(data["decided_at"])),
            int(data["max_trades"]),
            int(data["n_trades"]),
            None if mean_r is None else float(mean_r),
            None if lower is None else float(lower),
            str(data["reason"]),
        )


def compute_budget(
    config: BudgetConfig, outcomes: Sequence[TradeOutcome], now: datetime, hard_cap: int | None = None
) -> BudgetDecision:
    """Presupuesto de entradas para el día de ``now`` con las operaciones ya cerradas en ``now``."""
    cap = config.max_trades if hard_cap is None else min(config.max_trades, hard_cap)
    floor = min(config.floor_trades, cap)
    day = now.astimezone(UTC).date()
    past = sorted(
        (o for o in outcomes if o.closed_at <= now and o.risked > 0 and math.isfinite(o.net_pnl)),
        key=lambda o: o.closed_at,
    )[-config.lookback_trades :]
    n = len(past)
    if n < config.min_trades:
        value = min(max(config.initial_trades, floor), cap)
        why = f"solo {n} operaciones cerradas (mínimo {config.min_trades}): presupuesto inicial prudente"
        return BudgetDecision(day, now, value, n, None, None, _tag(value, cap, hard_cap, why))
    rs = [o.r_multiple for o in past]
    mean = sum(rs) / n
    std = math.sqrt(sum((r - mean) ** 2 for r in rs) / (n - 1))
    lower = mean - config.z * std / math.sqrt(n)
    stats = f"ventaja neta de costes {mean:+.2f} R de media en {n} operaciones (límite inferior {lower:+.2f} R)"
    if lower <= 0:
        why = f"{stats}: ventaja no demostrada, se opera al mínimo"
        return BudgetDecision(day, now, floor, n, mean, lower, _tag(floor, cap, hard_cap, why))
    share = min(1.0, lower / config.full_edge_r)
    value = min(cap, max(floor, floor + round((cap - floor) * share)))
    why = f"{stats}: {share:.0%} del presupuesto máximo"
    return BudgetDecision(day, now, value, n, mean, lower, _tag(value, cap, hard_cap, why))


def _tag(value: int, cap: int, hard_cap: int | None, why: str) -> str:
    text = f"presupuesto diario {value} entradas (máx. {cap}"
    if hard_cap is not None:
        text += f", techo fijo de risk/ {hard_cap}"
    return f"{text}): {why}"
