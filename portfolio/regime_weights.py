"""Pesos por tipo de mercado APRENDIDOS de cómo rinde cada estrategia en cada tipo (tendencia, lateral, pánico).

S36 ya permitía ponderar por tipo de mercado con un reparto fijo escrito a mano (``market_type.strategies``: las de
tendencia pesan 1,5 en tendencia y 0,5 en lateral...). Aquí el reparto sale de los datos: para cada estrategia y
cada tipo de mercado se miden sus votos pasados con su resultado NETO de costes y se convierte esa ventaja en un
multiplicador:

    t = media / (desviación / sqrt(n))          (estadístico t de los resultados netos de sus votos en ese tipo)
    multiplicador = clip(1 + gain · tanh(t / 2), weight_min, weight_max)

- ``relative`` (por defecto): antes del t se resta a cada resultado la media de TODOS los votos de ese tipo de
  mercado. El director normaliza los pesos (``portfolio/voting.py``: Σ peso·voto / Σ peso), así que bajar a todas por
  igual no cambia nada: lo que cuenta es qué estrategia lo hace mejor o peor que las demás EN ESE TIPO.
- Con pocos votos (``n < min_samples``) el multiplicador es 1 (no se sabe nada; no se toca el voto).
- El estadístico t ya encoge solo: una media buena con pocos datos o mucho ruido da un t pequeño → multiplicador ≈ 1.
- Una estrategia que pierde en un tipo (t negativo) pesa menos ahí; una que gana, más. Nunca se apaga del todo
  (``weight_min`` > 0) ni manda sola (``weight_max``): el director sigue sumando todos los votos, con su correlación.

Todo es determinista (sin azar) y solo usa resultados ya conocidos: quien llama (``tools/estudio_regimen.py``) decide el
periodo de entrenamiento y valida fuera de muestra. El resultado es una tabla ``tipo → estrategia → multiplicador``
que va en ``config/portfolio`` (``market_type.weights``), revisable a mano.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from statistics import fmean, stdev


@dataclass(frozen=True, slots=True)
class RegimeOutcome:
    """Un voto pasado: en qué tipo de mercado se dio, de qué estrategia y su resultado neto (fracción, con signo del
    voto: +0,01 = el precio fue un 1 % a favor del voto, ya descontados los costes de ida y vuelta)."""

    label: str
    strategy_id: str
    net_return: float
    at: datetime


@dataclass(frozen=True, slots=True)
class RegimeStat:
    """Resumen de una estrategia en un tipo de mercado."""

    label: str
    strategy_id: str
    n: int
    mean: float
    hit_rate: float
    t_stat: float
    multiplier: float


@dataclass(frozen=True, slots=True)
class LearnSettings:
    """Cómo se pasa de la ventaja medida al multiplicador."""

    min_samples: int = 30
    gain: float = 0.5
    weight_min: float = 0.5
    weight_max: float = 1.5
    relative: bool = True

    def __post_init__(self) -> None:
        if self.min_samples < 2:
            raise ValueError("min_samples debe ser al menos 2")
        if not (math.isfinite(self.gain) and self.gain >= 0):
            raise ValueError("gain debe ser >= 0")
        if not 0 < self.weight_min <= 1 <= self.weight_max <= 10:
            raise ValueError("hace falta 0 < weight_min <= 1 <= weight_max <= 10")


def t_statistic(values: list[float]) -> float:
    """t de la media frente a cero (0 si no hay dispersión o hay menos de 2 valores)."""
    if len(values) < 2:
        return 0.0
    sd = stdev(values)
    if sd <= 0 or not math.isfinite(sd):
        return 0.0
    return fmean(values) / (sd / math.sqrt(len(values)))


def multiplier_from_t(t: float, n: int, settings: LearnSettings) -> float:
    """Multiplicador para un estadístico ``t`` con ``n`` votos (1 si hay pocos votos)."""
    if n < settings.min_samples:
        return 1.0
    raw = 1.0 + settings.gain * math.tanh(t / 2.0)
    return round(min(settings.weight_max, max(settings.weight_min, raw)), 3)


def regime_stats(outcomes: Iterable[RegimeOutcome], settings: LearnSettings | None = None) -> list[RegimeStat]:
    """Estadísticas por (tipo de mercado, estrategia), ordenadas por tipo y estrategia."""
    settings = settings or LearnSettings()
    groups: dict[tuple[str, str], list[float]] = defaultdict(list)
    by_label: dict[str, list[float]] = defaultdict(list)
    for o in outcomes:
        if math.isfinite(o.net_return):
            groups[(o.label, o.strategy_id)].append(o.net_return)
            by_label[o.label].append(o.net_return)
    centre = {label: fmean(values) if settings.relative else 0.0 for label, values in by_label.items()}
    out: list[RegimeStat] = []
    for (label, sid), values in sorted(groups.items()):
        t = t_statistic([v - centre[label] for v in values])
        out.append(
            RegimeStat(
                label=label,
                strategy_id=sid,
                n=len(values),
                mean=fmean(values),
                hit_rate=sum(1 for v in values if v > 0) / len(values),
                t_stat=t,
                multiplier=multiplier_from_t(t, len(values), settings),
            )
        )
    return out


def learn_weights(
    outcomes: Iterable[RegimeOutcome], settings: LearnSettings | None = None
) -> dict[str, dict[str, float]]:
    """Tabla ``tipo de mercado → estrategia → multiplicador`` (formato de ``market_type.weights``)."""
    table: dict[str, dict[str, float]] = {}
    for stat in regime_stats(outcomes, settings):
        table.setdefault(stat.label, {})[stat.strategy_id] = stat.multiplier
    return table


def weights_yaml(table: Mapping[str, Mapping[str, float]], indent: int = 4) -> str:
    """La tabla como bloque YAML para pegar bajo ``market_type.weights`` de ``config/portfolio``."""
    pad = " " * indent
    lines: list[str] = []
    for label in sorted(table):
        items = ", ".join(f"{sid}: {mult:g}" for sid, mult in sorted(table[label].items()))
        lines.append(f"{pad}{label}: {{{items}}}")
    return "\n".join(lines)
