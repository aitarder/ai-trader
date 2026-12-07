"""Walk-forward con purga y embargo.

Cómo funciona:
- Ventanas que avanzan en el tiempo: se entrena con ``[train_start, train_end)`` y se prueba con
  ``[test_start, test_end)``. Las ventanas de prueba NO se solapan (``step >= test``), así cada día fuera de
  muestra cuenta una sola vez al unirlas.
- Entre entrenamiento y prueba hay un hueco de ``purge + embargo``:
  * ``purge`` = horizonte máximo de una operación o etiqueta. Un dato de entrenamiento en ``t`` cuyo resultado se
    conoce en ``t + purge`` no puede caer dentro de la prueba (López de Prado, AFML cap. 7).
  * ``embargo`` = margen extra por indicadores y correlación serial (por defecto el de ``config/data``).
- Una vela pertenece a un tramo con la MISMA regla que ``data/splits.py``: su cierre está dentro del tramo y ya
  estaba disponible (``available_at``) antes de que el tramo acabe.
- Con ``walk_forward_windows_for_split`` el walk-forward vive dentro del tramo de desarrollo de
  ``data.splits.DateSplit`` (``train_start`` → ``validation_end``): el tramo OOS sigue cerrado con llave.
- Cada ventana de prueba se evalúa con un backtest que empieza en ``test_start`` (puede LEER velas anteriores
  para calentar indicadores: eso es pasado). ``run_walk_forward`` comprueba que la curva y las ejecuciones de cada
  prueba caen dentro de su ventana; si no, es una fuga y se rechaza.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from core.contracts import Bar, Fill
from data.splits import DateSplit
from validation.metrics import (
    EquityCurve,
    PerformanceMetrics,
    Trade,
    build_trade_book,
    compute_metrics,
    exposure,
    metrics_from_parts,
    simple_returns,
)


def _require_utc(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} debe llevar zona horaria (UTC)")


@dataclass(frozen=True, slots=True)
class WalkForwardConfig:
    """Tamaños de las ventanas (PROVISIONAL en ``config/validation.example.yaml``)."""

    train: timedelta
    test: timedelta
    step: timedelta
    purge: timedelta
    embargo: timedelta
    anchored: bool = False  # True = el entrenamiento empieza siempre al principio (ventana creciente)

    def __post_init__(self) -> None:
        if self.train <= timedelta(0) or self.test <= timedelta(0):
            raise ValueError("train y test deben ser positivos")
        if self.purge < timedelta(0) or self.embargo < timedelta(0):
            raise ValueError("purge y embargo no pueden ser negativos")
        if self.step < self.test:
            raise ValueError("step debe ser >= test: las ventanas de prueba no pueden solaparse")

    @property
    def gap(self) -> timedelta:
        """Hueco total entre el fin del entrenamiento y el inicio de la prueba."""
        return self.purge + self.embargo

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any], *, default_embargo: timedelta) -> WalkForwardConfig:
        """Lee la sección ``walk_forward`` de la config (días naturales)."""

        def days(key: str, default: Any = None) -> timedelta:
            value = raw.get(key, default)
            if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
                raise ValueError(f"walk_forward.{key}: debe ser un número de días")
            return timedelta(days=value)

        test = days("test_days")
        embargo = default_embargo if raw.get("embargo_days") is None else days("embargo_days")
        anchored = raw.get("anchored", False)
        if not isinstance(anchored, bool):
            raise ValueError("walk_forward.anchored: debe ser true o false")
        return cls(
            train=days("train_days"),
            test=test,
            step=test if raw.get("step_days") is None else days("step_days"),
            purge=days("purge_days", 0),
            embargo=embargo,
            anchored=anchored,
        )


@dataclass(frozen=True, slots=True)
class WalkForwardWindow:
    """Una ventana: entrenamiento ``[train_start, train_end)`` y prueba ``[test_start, test_end)``."""

    index: int
    train_start: datetime
    train_end: datetime
    test_start: datetime
    test_end: datetime

    def __post_init__(self) -> None:
        for name in ("train_start", "train_end", "test_start", "test_end"):
            _require_utc(name, getattr(self, name))
        if not self.train_start < self.train_end <= self.test_start < self.test_end:
            raise ValueError("ventana incoherente: train_start < train_end <= test_start < test_end")

    @property
    def train(self) -> tuple[datetime, datetime]:
        return self.train_start, self.train_end

    @property
    def test(self) -> tuple[datetime, datetime]:
        return self.test_start, self.test_end


def walk_forward_windows(start: datetime, end: datetime, config: WalkForwardConfig) -> list[WalkForwardWindow]:
    """Ventanas completas dentro de ``[start, end)``. La última prueba acaba como mucho en ``end``.

    Si no cabe ninguna ventana completa devuelve una lista vacía (el informe lo marcará como suspenso).
    """
    _require_utc("start", start)
    _require_utc("end", end)
    # Aritmética en UTC: con una zona con horario de verano, ``+ timedelta`` suma hora de reloj y el hueco
    # purga + embargo podría quedarse una hora corto.
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    windows: list[WalkForwardWindow] = []
    test_start = start + config.train + config.gap
    while test_start + config.test <= end:
        train_end = test_start - config.gap
        train_start = start if config.anchored else train_end - config.train
        windows.append(WalkForwardWindow(len(windows), train_start, train_end, test_start, test_start + config.test))
        test_start += config.step
    return windows


def walk_forward_windows_for_split(split: DateSplit, config: WalkForwardConfig) -> list[WalkForwardWindow]:
    """Ventanas dentro del tramo de desarrollo (``train_start`` → ``validation_end``); nunca tocan el OOS."""
    return walk_forward_windows(split.train_start, split.validation_end, config)


def _in_segment(bar: Bar, start: datetime, end: datetime) -> bool:
    # Misma regla que data/splits.py (comprobado en los tests).
    return start <= bar.timestamp < end and bar.available_at < end


def window_bars(bars: Sequence[Bar], window: WalkForwardWindow) -> tuple[tuple[Bar, ...], tuple[Bar, ...]]:
    """Velas de entrenamiento y de prueba de una ventana, en orden de fecha. Las del hueco se descartan."""
    ordered = sorted(bars, key=lambda b: b.timestamp)
    train = tuple(b for b in ordered if _in_segment(b, *window.train))
    test = tuple(b for b in ordered if _in_segment(b, *window.test))
    return train, test


# ---------------------------------------------------------------------------------------------- ejecución


@dataclass(frozen=True, slots=True)
class FoldResult:
    """Resultado de la prueba de una ventana: curva de equity (neta) y ejecuciones, SOLO dentro de la prueba."""

    window: WalkForwardWindow
    equity_curve: tuple[tuple[datetime, float], ...]
    fills: tuple[Fill, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        start, end = self.window.test
        if len(self.equity_curve) < 2:
            raise ValueError(f"ventana {self.window.index}: la curva de prueba necesita al menos 2 puntos")
        for at, _ in self.equity_curve:
            _require_utc("equity_curve", at)
            if not start <= at <= end:
                raise ValueError(
                    f"ventana {self.window.index}: punto de equity {at.isoformat()} fuera de la prueba "
                    f"[{start.isoformat()}, {end.isoformat()}]"
                )
        for fill in self.fills:
            if not start <= fill.filled_at <= end:
                raise ValueError(
                    f"ventana {self.window.index}: ejecución {fill.filled_at.isoformat()} fuera de la prueba"
                )


@dataclass(frozen=True, slots=True)
class WalkForwardResult:
    """Todas las ventanas evaluadas y sus métricas, más la unión fuera de muestra."""

    folds: tuple[FoldResult, ...]
    fold_metrics: tuple[PerformanceMetrics, ...]
    stitched_curve: tuple[tuple[datetime, float], ...]  # pruebas unidas, cada una reescalada al final de la anterior
    stitched_returns: tuple[float, ...]
    trades: tuple[Trade, ...]  # operaciones cerradas de todas las pruebas (cada prueba se reconstruye por separado)
    open_trades: int
    total_costs: float
    exposure: float  # fracción del tiempo de prueba con posición, ponderada por la duración de cada prueba

    @property
    def n_folds(self) -> int:
        return len(self.folds)

    @property
    def positive_fold_fraction(self) -> float:
        """Fracción de pruebas con resultado neto positivo. Sin pruebas → ``nan``."""
        if not self.fold_metrics:
            return math.nan
        return sum(1 for m in self.fold_metrics if m.total_return > 0) / len(self.fold_metrics)

    def metrics(self, periods_per_year: float) -> PerformanceMetrics:
        """Métricas del conjunto fuera de muestra (las que juzga el informe)."""
        return metrics_from_parts(
            self.stitched_curve,
            self.stitched_returns,
            self.trades,
            open_trades=self.open_trades,
            total_costs=self.total_costs,
            exposure_fraction=self.exposure,
            periods_per_year=periods_per_year,
        )


def stitch_equity_curves(curves: Sequence[EquityCurve]) -> list[tuple[datetime, float]]:
    """Une curvas de prueba consecutivas encadenando sus retornos (sin inventar un retorno 0 entre ventanas).

    La primera curva se queda igual; cada siguiente se reescala para empezar donde acabó la anterior y se quita su
    primer punto (su equity inicial), así su primer retorno se aplica sobre el último punto de la anterior.
    """
    stitched: list[tuple[datetime, float]] = []
    for curve in curves:
        if len(curve) < 2:
            raise ValueError("cada curva necesita al menos 2 puntos")
        if not stitched:
            stitched.extend(curve)
            continue
        if curve[0][0] < stitched[-1][0] or curve[1][0] <= stitched[-1][0]:
            raise ValueError("las curvas deben ir en orden y sin solaparse")
        base = curve[0][1]
        if base <= 0:
            raise ValueError("la equity inicial de cada prueba debe ser positiva")
        scale = stitched[-1][1] / base
        stitched.extend((at, equity * scale) for at, equity in curve[1:])
    return stitched


def summarize_folds(folds: Sequence[FoldResult], periods_per_year: float) -> WalkForwardResult:
    """Calcula las métricas de cada ventana y las une fuera de muestra."""
    ordered = sorted(folds, key=lambda f: f.window.test_start)
    for prev, cur in zip(ordered, ordered[1:], strict=False):
        if cur.window.test_start < prev.window.test_end:
            raise ValueError("las ventanas de prueba se solapan: cada día fuera de muestra debe contar una vez")
    trades: list[Trade] = []
    open_trades = 0
    invested = timedelta(0)
    span = timedelta(0)
    fold_metrics: list[PerformanceMetrics] = []
    for fold in ordered:
        book = build_trade_book(fold.fills)
        trades.extend(book.closed)
        open_trades += len(book.open_instruments)
        start, end = fold.equity_curve[0][0], fold.equity_curve[-1][0]
        if end > start:
            invested += exposure(fold.fills, start, end) * (end - start)
            span += end - start
        fold_metrics.append(compute_metrics(fold.equity_curve, fold.fills, periods_per_year))
    stitched = stitch_equity_curves([f.equity_curve for f in ordered]) if ordered else []
    return WalkForwardResult(
        folds=tuple(ordered),
        fold_metrics=tuple(fold_metrics),
        stitched_curve=tuple(stitched),
        stitched_returns=tuple(simple_returns(stitched)),
        trades=tuple(trades),
        open_trades=open_trades,
        total_costs=math.fsum(f.costs for fold in ordered for f in fold.fills),
        exposure=invested / span if span > timedelta(0) else math.nan,
    )


def run_walk_forward(
    windows: Sequence[WalkForwardWindow],
    evaluate: Callable[[WalkForwardWindow], FoldResult],
    periods_per_year: float,
) -> WalkForwardResult:
    """Evalúa cada ventana con ``evaluate`` (lo pone el motor: entrena en ``train`` y hace backtest en ``test``).

    El resultado de ``evaluate`` debe ser de esa misma ventana; si no, se rechaza.
    """
    folds: list[FoldResult] = []
    for window in windows:
        result = evaluate(window)
        if result.window != window:
            raise ValueError(f"evaluate devolvió el resultado de otra ventana (esperada {window.index})")
        folds.append(result)
    return summarize_folds(folds, periods_per_year)
