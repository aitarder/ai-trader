"""Votación de estrategias con descuento por correlación (pasos 1–3 de S2).

1. Voto de cada estrategia = signo × strength × confidence (LONG +1, SHORT −1, FLAT 0). FLAT vota 0 pero CUENTA en
   el denominador: 6 de 10 a favor no es lo mismo que 1 de 1.
2. Las estrategias de un mismo grupo correlacionado se promedian, y el grupo pesa ``n / (1 + (n − 1)·rho)``:
   con rho = 1 el grupo vale 1 voto; con rho = 0, n votos independientes. Una estrategia sin grupo pesa 1. Otra
   versión de una estrategia del grupo (``trend_v2`` si está ``trend_v1``) entra en él aunque la config no la nombre.
3. Puntuación = Σ peso·voto / Σ peso, en [−1, 1]. Probabilidad de votación = 0,5 + 0,5·|puntuación|.

Director v2 (S9), ambos opcionales:
- ``abstain_zero_confidence``: un FLAT con ``confidence`` 0 es una ABSTENCIÓN ("esto no es lo mío") y no cuenta en
  el denominador. DECISIÓN pendiente de Carlos y Sebastián (cambia la regla (1) de S2): por defecto desactivado.
- ``multipliers``: multiplicador por estrategia (régimen de mercado, ficha 12 de I4). El peso de un grupo se
  multiplica por la media de los multiplicadores de sus estrategias que han votado (sin multiplicador → 1).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from core.contracts import Direction, Signal
from portfolio.params import CorrelationGroup
from portfolio.stops import family

_SIGN = {Direction.LONG: 1.0, Direction.SHORT: -1.0, Direction.FLAT: 0.0}


@dataclass(frozen=True, slots=True)
class GroupVote:
    """Resultado de un grupo: estrategias que lo forman, voto medio y peso."""

    strategies: tuple[str, ...]
    vote: float
    weight: float


@dataclass(frozen=True, slots=True)
class VoteTally:
    """Resultado de la votación: puntuación en [−1, 1] y probabilidad en [0,5, 1]."""

    score: float
    probability: float
    groups: tuple[GroupVote, ...]

    @property
    def direction(self) -> Direction:
        """LONG si la puntuación es positiva, SHORT si es negativa, FLAT si es exactamente 0."""
        if self.score > 0:
            return Direction.LONG
        if self.score < 0:
            return Direction.SHORT
        return Direction.FLAT


def signal_vote(signal: Signal) -> float:
    """Voto de una señal: signo × strength × confidence, en [−1, 1]."""
    return _SIGN[signal.direction] * signal.strength * signal.confidence


def group_weight(n: int, rho: float) -> float:
    """Peso efectivo de ``n`` estrategias con correlación media ``rho``: ``n / (1 + (n − 1)·rho)``."""
    if n < 1:
        raise ValueError("un grupo necesita al menos una estrategia")
    return n / (1 + (n - 1) * rho)


def is_abstention(signal: Signal) -> bool:
    """FLAT con ``confidence`` 0: la estrategia no opina sobre este activo (solo cuenta así si se activa)."""
    return signal.direction is Direction.FLAT and signal.confidence == 0


def tally(
    signals: Sequence[Signal],
    groups: Sequence[CorrelationGroup],
    *,
    abstain_zero_confidence: bool = False,
    multipliers: Mapping[str, float] | None = None,
) -> VoteTally:
    """Combina las señales (una por estrategia) en una puntuación y una probabilidad.

    Solo cuentan las estrategias que han votado: un grupo del que no llega ninguna señal no pesa. ``n`` es el nº de
    estrategias del grupo que SÍ han votado (incluidas las FLAT). Sin señales → puntuación 0.
    """
    ids = [s.strategy_id for s in signals]
    if len(ids) != len(set(ids)):
        raise ValueError("hay más de una señal de la misma estrategia")
    by_id = {s.strategy_id: s for s in signals if not (abstain_zero_confidence and is_abstention(s))}
    mult = multipliers or {}
    assigned: set[str] = set()
    results: list[GroupVote] = []
    named = {sid for group in groups for sid in group.strategies}
    for group in groups:
        # Si la validación aprueba trend_v2, vota junto a trend_v1 sin que nadie toque la config: por separado, la misma
        # idea contaba como dos votos independientes.
        families = {family(sid) for sid in group.strategies}
        members = sorted(
            sid for sid in by_id if sid in group.strategies or (sid not in named | assigned and family(sid) in families)
        )
        if not members:
            continue
        assigned.update(members)
        vote = sum(signal_vote(by_id[sid]) for sid in members) / len(members)
        factor = sum(mult.get(sid, 1.0) for sid in members) / len(members)
        results.append(GroupVote(tuple(members), vote, group_weight(len(members), group.rho) * factor))
    for sid in sorted(set(by_id) - assigned):
        results.append(GroupVote((sid,), signal_vote(by_id[sid]), mult.get(sid, 1.0)))

    total_weight = sum(g.weight for g in results)
    if total_weight == 0:
        return VoteTally(0.0, 0.5, ())
    score = sum(g.weight * g.vote for g in results) / total_weight
    score = max(-1.0, min(1.0, score))  # protege de redondeos de coma flotante
    return VoteTally(score, 0.5 + 0.5 * abs(score), tuple(results))
