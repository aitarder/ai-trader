"""CPCV: validación cruzada combinatoria con purga y embargo, y probabilidad de sobreajuste (PBO).

Referencias:
- López de Prado, *Advances in Financial Machine Learning* (2018), cap. 7 (purga y embargo) y cap. 12 (CPCV).
- Bailey, Borwein, López de Prado y Zhu, *The Probability of Backtest Overfitting* (2017) (CSCV → PBO).

**Observaciones.** Cada observación ``i`` (p. ej. una vela o una decisión) tiene un intervalo de etiqueta
``(start_i, end_i)``: ``start_i`` es cuando se decide y ``end_i`` cuando se conoce su resultado (para un retorno de
una vela, la apertura y el cierre de la vela siguiente; para una operación, su entrada y su salida). Deben venir
ordenadas por ``start`` y con ``end >= start``.

**Grupos.** Las ``T`` observaciones se parten, **sin barajar**, en ``N`` grupos contiguos de tamaño casi igual (los
``T mod N`` primeros llevan una observación más). Cada combinación de ``k`` grupos es un conjunto de prueba: hay
``C(N, k)`` particiones y cada grupo es prueba en ``C(N−1, k−1)`` de ellas, así que con las predicciones fuera de
muestra se montan ``φ = k/N · C(N, k) = C(N−1, k−1)`` caminos de backtest completos.

**Purga.** Se quita del entrenamiento toda observación cuyo intervalo se solape (extremos incluidos) con el de alguna
observación de prueba: su etiqueta usa información del periodo de prueba.

**Embargo.** Tras cada bloque contiguo de prueba se quita también del entrenamiento toda observación que empiece en
``(fin del bloque, fin del bloque + embargo]``: las variables de esas observaciones (medias, volatilidades…) se
calculan con datos del bloque de prueba. Antes del bloque basta la purga.

**PBO (CSCV).** Con los retornos de muchas pruebas (configuraciones) sobre las mismas fechas: en cada partición se
elige la mejor por Sharpe dentro de muestra y se mira qué puesto relativo ``ω`` tiene fuera de muestra
(``ω = rango / (S + 1)``, rango 1 = peor de ``S``). ``λ = ln(ω / (1 − ω))`` y PBO = fracción de particiones con
``λ ≤ 0`` (la elegida queda en la mitad mala o justo en la mediana). Con ``k = N/2`` y sin purga es exactamente el
CSCV de Bailey et al.; con purga y embargo es su versión con CPCV.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import combinations
from statistics import fmean, median

from validation.metrics import sharpe_ratio

Span = tuple[datetime, datetime]


@dataclass(frozen=True, slots=True)
class CpcvSplit:
    """Una partición: grupos de prueba e índices (ordenados) de entrenamiento y de prueba."""

    index: int  # posición en el orden lexicográfico de las combinaciones
    test_groups: tuple[int, ...]
    train_indices: tuple[int, ...]
    test_indices: tuple[int, ...]
    purged: int  # observaciones quitadas del entrenamiento por solaparse con la prueba
    embargoed: int  # observaciones quitadas del entrenamiento por el embargo (sin contar las purgadas)


def n_splits(n_groups: int, k_test: int) -> int:
    """Número de particiones: ``C(N, k)``."""
    _check_groups(n_groups, k_test)
    return math.comb(n_groups, k_test)


def n_paths(n_groups: int, k_test: int) -> int:
    """Número de caminos de backtest: ``φ = k/N · C(N, k) = C(N−1, k−1)``."""
    _check_groups(n_groups, k_test)
    return math.comb(n_groups - 1, k_test - 1)


def group_bounds(n_obs: int, n_groups: int) -> tuple[tuple[int, int], ...]:
    """Límites ``[inicio, fin)`` de cada grupo contiguo (los ``n_obs mod n_groups`` primeros, uno más largos)."""
    if n_groups < 2:
        raise ValueError("hacen falta al menos 2 grupos")
    if n_obs < n_groups:
        raise ValueError(f"hay {n_obs} observaciones para {n_groups} grupos: cada grupo necesita al menos una")
    size, extra = divmod(n_obs, n_groups)
    bounds: list[tuple[int, int]] = []
    start = 0
    for g in range(n_groups):
        end = start + size + (1 if g < extra else 0)
        bounds.append((start, end))
        start = end
    return tuple(bounds)


def cpcv_splits(
    n_obs: int,
    n_groups: int,
    k_test: int,
    *,
    spans: Sequence[Span] | None = None,
    embargo: timedelta = timedelta(0),
) -> tuple[CpcvSplit, ...]:
    """Todas las particiones CPCV, en orden lexicográfico de ``test_groups``.

    Sin ``spans`` cada observación es un instante distinto: no hay solapes y el embargo no puede aplicarse (pasar un
    embargo sin ``spans`` es un error). Lanza ``ValueError`` si alguna partición se queda sin entrenamiento.
    """
    _check_groups(n_groups, k_test)
    if embargo < timedelta(0):
        raise ValueError("el embargo no puede ser negativo")
    if spans is None and embargo > timedelta(0):
        raise ValueError("el embargo necesita los intervalos (spans) de las observaciones")
    if spans is not None:
        _check_spans(spans, n_obs)
    bounds = group_bounds(n_obs, n_groups)
    splits: list[CpcvSplit] = []
    for index, test_groups in enumerate(combinations(range(n_groups), k_test)):
        test_indices = tuple(i for g in test_groups for i in range(*bounds[g]))
        test_set = set(test_indices)
        blocks = _block_times(spans, _contiguous_blocks(test_groups, bounds)) if spans is not None else []
        train: list[int] = []
        purged = embargoed = 0
        for i in range(n_obs):
            if i in test_set:
                continue
            if spans is not None:
                status = _leak_status(spans, i, blocks, embargo)
                if status == "purge":
                    purged += 1
                    continue
                if status == "embargo":
                    embargoed += 1
                    continue
            train.append(i)
        if not train:
            raise ValueError(f"la partición {test_groups} se queda sin entrenamiento tras purga y embargo")
        splits.append(CpcvSplit(index, test_groups, tuple(train), test_indices, purged, embargoed))
    return tuple(splits)


def path_assignment(n_groups: int, k_test: int) -> tuple[tuple[int, ...], ...]:
    """Qué partición aporta cada grupo a cada camino: ``resultado[camino][grupo] = índice de partición``.

    Para cada grupo se listan, en orden, las particiones donde es prueba; el camino ``p`` toma la ``p``-ésima. Así
    cada camino cubre todos los grupos una vez y cada predicción fuera de muestra se usa en un solo camino.
    """
    _check_groups(n_groups, k_test)
    per_group: list[list[int]] = [[] for _ in range(n_groups)]
    for index, test_groups in enumerate(combinations(range(n_groups), k_test)):
        for g in test_groups:
            per_group[g].append(index)
    phi = n_paths(n_groups, k_test)
    assert all(len(s) == phi for s in per_group)  # propiedad combinatoria: cada grupo sale C(N−1, k−1) veces
    return tuple(tuple(per_group[g][p] for g in range(n_groups)) for p in range(phi))


@dataclass(frozen=True, slots=True)
class CpcvResult:
    """Caminos fuera de muestra y su Sharpe (por periodo, sin anualizar salvo que se pida)."""

    n_groups: int
    k_test: int
    paths: tuple[tuple[float, ...], ...]  # retornos fuera de muestra de cada camino, en orden temporal
    path_sharpes: tuple[float, ...]
    mean_sharpe: float
    median_sharpe: float
    min_sharpe: float
    fraction_positive: float  # caminos con Sharpe > 0 / caminos

    @property
    def n_paths(self) -> int:
        return len(self.paths)


def run_cpcv(
    n_obs: int,
    n_groups: int,
    k_test: int,
    evaluate: Callable[[CpcvSplit], Sequence[float]],
    *,
    spans: Sequence[Span] | None = None,
    embargo: timedelta = timedelta(0),
    periods_per_year: float = 1.0,
) -> CpcvResult:
    """Ejecuta CPCV sobre una estrategia y monta los ``φ`` caminos.

    ``evaluate(split)`` entrena (o ajusta) **solo** con ``split.train_indices`` y devuelve un retorno neto de costes
    por cada índice de ``split.test_indices``, en el mismo orden. Un Sharpe indefinido (menos de 2 datos o varianza 0)
    cuenta como no positivo en ``fraction_positive`` y se excluye de media, mediana y mínimo.
    """
    splits = cpcv_splits(n_obs, n_groups, k_test, spans=spans, embargo=embargo)
    bounds = group_bounds(n_obs, n_groups)
    by_split: list[dict[int, float]] = []
    for split in splits:
        returns = list(evaluate(split))
        if len(returns) != len(split.test_indices):
            raise ValueError(
                f"evaluate devolvió {len(returns)} retornos para {len(split.test_indices)} observaciones de prueba"
            )
        if not all(math.isfinite(r) for r in returns):
            raise ValueError(f"evaluate devolvió retornos no finitos en la partición {split.test_groups}")
        by_split.append(dict(zip(split.test_indices, returns, strict=True)))
    paths: list[tuple[float, ...]] = []
    for assignment in path_assignment(n_groups, k_test):
        path: list[float] = []
        for g, split_index in enumerate(assignment):
            path.extend(by_split[split_index][i] for i in range(*bounds[g]))
        paths.append(tuple(path))
    sharpes = tuple(sharpe_ratio(p, periods_per_year) for p in paths)
    finite = [s for s in sharpes if math.isfinite(s)]
    return CpcvResult(
        n_groups=n_groups,
        k_test=k_test,
        paths=tuple(paths),
        path_sharpes=sharpes,
        mean_sharpe=fmean(finite) if finite else math.nan,
        median_sharpe=median(finite) if finite else math.nan,
        min_sharpe=min(finite) if finite else math.nan,
        fraction_positive=sum(1 for s in finite if s > 0) / len(sharpes),
    )


@dataclass(frozen=True, slots=True)
class PboResult:
    """Probabilidad de sobreajuste del proceso de selección (elegir la mejor de ``n_trials`` pruebas)."""

    pbo: float  # fracción de particiones con logit <= 0
    logits: tuple[float, ...]  # λ de cada partición
    n_trials: int
    n_splits: int
    prob_oos_loss: float  # fracción de particiones donde la elegida tiene Sharpe <= 0 fuera de muestra
    mean_is_sharpe: float  # Sharpe medio dentro de muestra de la elegida
    mean_oos_sharpe: float  # Sharpe medio fuera de muestra de la elegida (si cae mucho → sobreajuste)


def probability_of_backtest_overfitting(
    trial_returns: Sequence[Sequence[float]],
    n_groups: int = 16,
    k_test: int | None = None,
    *,
    spans: Sequence[Span] | None = None,
    embargo: timedelta = timedelta(0),
) -> PboResult:
    """PBO por CSCV/CPCV a partir de los retornos por periodo de cada prueba, alineados en las mismas fechas.

    ``trial_returns[s][t]`` = retorno de la prueba ``s`` en la observación ``t``. ``k_test`` por defecto ``N/2``
    (``N`` debe ser par entonces). El Sharpe usado para elegir y ordenar es el de ``validation.metrics`` por periodo;
    uno indefinido (varianza 0 o pocos datos) se trata como el peor posible. Empates: rango medio. La elección dentro
    de muestra con empate se queda con la primera prueba (determinista).
    """
    n_trials = len(trial_returns)
    if n_trials < 2:
        raise ValueError("la PBO compara pruebas entre sí: hacen falta al menos 2")
    n_obs = len(trial_returns[0])
    if any(len(r) != n_obs for r in trial_returns):
        raise ValueError("todas las pruebas deben tener los retornos de las mismas observaciones")
    for s, series in enumerate(trial_returns):
        if not all(math.isfinite(x) for x in series):
            raise ValueError(f"la prueba {s} tiene retornos no finitos")
    if k_test is None:
        if n_groups % 2:
            raise ValueError("con k_test por defecto (N/2) el número de grupos debe ser par")
        k_test = n_groups // 2
    splits = cpcv_splits(n_obs, n_groups, k_test, spans=spans, embargo=embargo)
    logits: list[float] = []
    is_sharpes: list[float] = []
    oos_sharpes: list[float] = []
    losses = 0
    for split in splits:
        is_perf = [_rankable_sharpe([r[i] for i in split.train_indices]) for r in trial_returns]
        oos_perf = [_rankable_sharpe([r[i] for i in split.test_indices]) for r in trial_returns]
        best = max(range(n_trials), key=lambda s: (is_perf[s], -s))
        rank = _average_rank(oos_perf, best)
        omega = rank / (n_trials + 1)
        logits.append(math.log(omega / (1.0 - omega)))
        is_sharpes.append(is_perf[best])
        oos_sharpes.append(oos_perf[best])
        if not oos_perf[best] > 0:
            losses += 1
    finite_is = [x for x in is_sharpes if math.isfinite(x)]
    finite_oos = [x for x in oos_sharpes if math.isfinite(x)]
    return PboResult(
        pbo=sum(1 for lam in logits if lam <= 0) / len(logits),
        logits=tuple(logits),
        n_trials=n_trials,
        n_splits=len(splits),
        prob_oos_loss=losses / len(splits),
        mean_is_sharpe=fmean(finite_is) if finite_is else math.nan,
        mean_oos_sharpe=fmean(finite_oos) if finite_oos else math.nan,
    )


def _rankable_sharpe(returns: Sequence[float]) -> float:
    value = sharpe_ratio(returns, 1.0)
    return value if math.isfinite(value) else -math.inf


def _average_rank(values: Sequence[float], target: int) -> float:
    """Rango ascendente (1 = peor) de ``values[target]``; con empates, el rango medio del grupo empatado."""
    v = values[target]
    below = sum(1 for x in values if x < v)
    equal = sum(1 for x in values if x == v)  # incluye al propio target
    return below + (equal + 1) / 2


def _check_groups(n_groups: int, k_test: int) -> None:
    if n_groups < 2:
        raise ValueError("hacen falta al menos 2 grupos")
    if not 1 <= k_test < n_groups:
        raise ValueError(f"k_test debe estar entre 1 y {n_groups - 1}, recibido {k_test}")


def _check_spans(spans: Sequence[Span], n_obs: int) -> None:
    if len(spans) != n_obs:
        raise ValueError(f"hay {len(spans)} intervalos para {n_obs} observaciones")
    previous: datetime | None = None
    for i, (start, end) in enumerate(spans):
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError(f"el intervalo {i} debe llevar zona horaria")
        if end < start:
            raise ValueError(f"el intervalo {i} acaba antes de empezar")
        if previous is not None and start < previous:
            raise ValueError("las observaciones deben venir ordenadas por inicio")
        previous = start


def _contiguous_blocks(test_groups: Sequence[int], bounds: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Une grupos de prueba consecutivos en bloques ``[inicio, fin)`` de índices."""
    blocks: list[tuple[int, int]] = []
    for g in test_groups:
        start, end = bounds[g]
        if blocks and blocks[-1][1] == start:
            blocks[-1] = (blocks[-1][0], end)
        else:
            blocks.append((start, end))
    return blocks


def _block_times(spans: Sequence[Span], blocks: Sequence[tuple[int, int]]) -> list[Span]:
    """Inicio y fin en el tiempo de cada bloque de prueba: del primer inicio al último fin de sus etiquetas."""
    # En UTC: ``block_end + embargo`` con una zona con horario de verano sumaría hora de reloj, no tiempo real.
    return [(spans[lo][0], max(spans[j][1] for j in range(lo, hi)).astimezone(UTC)) for lo, hi in blocks]


def _leak_status(spans: Sequence[Span], i: int, blocks: Sequence[Span], embargo: timedelta) -> str:
    """``"purge"`` si el intervalo de ``i`` se solapa con un bloque de prueba, ``"embargo"`` si empieza dentro del
    embargo de uno, ``""`` si puede entrenar."""
    start_i, end_i = spans[i]
    status = ""
    for block_start, block_end in blocks:
        if start_i <= block_end and end_i >= block_start:
            return "purge"
        if embargo > timedelta(0) and block_end < start_i <= block_end + embargo:
            status = "embargo"
    return status
