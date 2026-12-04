"""Particionado temporal sin look-ahead: train / validation / OOS bloqueado / walk-forward.

Reglas:
1. Las particiones son **por tiempo**, nunca aleatorias (las series financieras no son i.i.d.).
2. Entre tramos se aplica *purga* + *embargo*: si una etiqueta mira ``label_horizon``
   sesiones hacia delante, las últimas sesiones de train verían datos de validación.
   Se descartan ``label_horizon + embargo`` sesiones en cada frontera (López de Prado).
3. El **OOS bloqueado** (todo lo posterior a ``validation_end``) no se devuelve en
   ``dev_splits`` ni en ``walk_forward``. Solo ``LockedHoldout.unlock`` lo entrega, exige
   un motivo y una variable de entorno, y deja traza auditable. ``engine_ai`` nunca la usa.
4. Las fechas de corte viven en ``config/data.yaml`` (versionado): moverlas tras ver
   resultados es una forma de sobreajuste.
"""
from __future__ import annotations

import json
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

UNLOCK_ENV = "AITRADER_UNLOCK_OOS"


class HoldoutLockedError(PermissionError):
    """Se intentó acceder al OOS bloqueado sin autorización."""


@dataclass(frozen=True)
class SplitSpec:
    train_end: pd.Timestamp
    validation_end: pd.Timestamp
    embargo_days: int = 5
    label_horizon: int = 1

    def __post_init__(self) -> None:
        if not self.train_end < self.validation_end:
            raise ValueError("train_end debe ser anterior a validation_end")
        if self.embargo_days < 0 or self.label_horizon < 0:
            raise ValueError("embargo y horizonte deben ser >= 0")

    @property
    def gap(self) -> int:
        return self.embargo_days + self.label_horizon


@dataclass(frozen=True)
class Fold:
    """Índices de sesión (fechas) de un pliegue. ``test`` nunca solapa con ``train``."""

    train: pd.DatetimeIndex
    test: pd.DatetimeIndex

    def __post_init__(self) -> None:
        if len(self.train) and len(self.test) and self.train.max() >= self.test.min():
            raise AssertionError("look-ahead: train termina después de que empiece test")


def _as_index(sessions: pd.DatetimeIndex | pd.Series) -> pd.DatetimeIndex:
    idx = pd.DatetimeIndex(pd.to_datetime(sessions)).unique().sort_values()
    return idx


def dev_splits(sessions: pd.DatetimeIndex | pd.Series, spec: SplitSpec) -> Fold:
    """Train y validation con purga/embargo. El OOS bloqueado queda fuera."""
    idx = _as_index(sessions)
    train = idx[idx <= spec.train_end]
    val = idx[(idx > spec.train_end) & (idx <= spec.validation_end)]
    if spec.gap and len(train) > spec.gap:
        train = train[: -spec.gap]  # purga: etiquetas de train no pueden mirar dentro de val
    return Fold(train=train, test=val)


def walk_forward(sessions: pd.DatetimeIndex | pd.Series, spec: SplitSpec, *,
                 train_size: int, test_size: int, step: int | None = None,
                 expanding: bool = True) -> Iterator[Fold]:
    """Pliegues walk-forward dentro del periodo de desarrollo (<= validation_end).

    expanding=True: train crece desde el inicio (más datos, régimen mezclado).
    expanding=False: ventana deslizante de ``train_size`` (más adaptativo, más varianza).
    """
    idx = _as_index(sessions)
    idx = idx[idx <= spec.validation_end]
    step = step or test_size
    if min(train_size, test_size, step) <= 0:
        raise ValueError("train_size, test_size y step deben ser > 0")
    start_test = train_size + spec.gap
    while start_test + test_size <= len(idx):
        tr_end = start_test - spec.gap
        tr_start = 0 if expanding else max(0, tr_end - train_size)
        yield Fold(train=idx[tr_start:tr_end], test=idx[start_test:start_test + test_size])
        start_test += step


class LockedHoldout:
    """Acceso controlado y auditado al tramo out-of-sample final."""

    def __init__(self, spec: SplitSpec, audit_log: str | Path) -> None:
        self.spec = spec
        self.audit_log = Path(audit_log)

    def unlock(self, sessions: pd.DatetimeIndex | pd.Series, reason: str,
               requested_by: str) -> pd.DatetimeIndex:
        if os.environ.get(UNLOCK_ENV) != "1":
            raise HoldoutLockedError(
                f"OOS bloqueado. Define {UNLOCK_ENV}=1 de forma explícita y manual. "
                "Cada apertura 'gasta' el holdout: tras usarlo para decidir, deja de ser OOS."
            )
        if not reason.strip():
            raise HoldoutLockedError("se requiere un motivo")
        idx = _as_index(sessions)
        oos = idx[idx > self.spec.validation_end]
        if len(oos) > self.spec.embargo_days:
            oos = oos[self.spec.embargo_days:]  # embargo respecto a validación
        self.audit_log.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "at": pd.Timestamp.now(tz="UTC").isoformat(),
            "requested_by": requested_by,
            "reason": reason,
            "validation_end": self.spec.validation_end.date().isoformat(),
            "n_sessions": len(oos),
        }
        with self.audit_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return oos

    def access_count(self) -> int:
        """Nº de veces que se ha abierto el holdout (a reportar junto a cualquier resultado OOS)."""
        if not self.audit_log.exists():
            return 0
        return sum(1 for _ in self.audit_log.open(encoding="utf-8"))
