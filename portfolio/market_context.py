"""Contexto de mercado para el director (bloque S36): tipo de mercado y stop sugerido por niveles clave.

Dos opciones, AMBAS APAGADAS por defecto (sin ellas el director es exactamente el de S35):

- ``market_type`` (C30, ``events/regime.py``): un evento de categoría ``tipo_mercado`` (tendencia / lateral / pánico,
  etiqueta en su ``event_id`` = ``tipo_mercado:SPY:<etiqueta>:<fecha>``) hace que las estrategias que encajan en ese
  tipo pesen ``match_multiplier`` veces y las que encajan en OTRO tipo pesen ``mismatch_multiplier`` veces. Las que no
  figuran en ningún tipo (estacionalidad, resultados...) no cambian. El reparto de estrategias por tipo va en la
  config (``strategies``; es el mismo que ``events.regime.STRATEGIES_BY_MARKET_TYPE``, un test lo vigila) para que
  ``portfolio/`` no dependa de ``events/``. Sin evento reciente (``max_age_days``) no se pondera.
  Con ``weights`` (tabla ``tipo → estrategia → multiplicador`` APRENDIDA de cómo rinde cada estrategia en cada tipo,
  ``portfolio/regime_weights.py`` + ``tools/estudio_regimen.py``), en los tipos que figuran en la tabla manda ella:
  cada estrategia pesa lo que dice la tabla y las que no están, 1. Los tipos sin tabla siguen con el reparto fijo.
- ``suggested_stop`` (C30, ``strategies/key_levels.py``): ``key_levels_v1`` pone en su ``reason`` el «stop sugerido»
  (al otro lado del nivel clave). Si esa estrategia vota en el sentido de la entrada y el stop es válido (del lado
  correcto del precio y dentro de ``min_distance``..``max_distance``), el director lo usa en lugar del stop por ATR.
  ``Signal`` no tiene campo de stop: por eso se lee del texto.

Todo es determinista y solo mira el pasado (eventos ya detectados, señales de la propia decisión).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from core.contracts import Direction, LookAheadError, MarketEvent, Signal

KEY_LEVELS_ID = "key_levels_v1"
_STOP_RE = re.compile(r"stop sugerido\s+(-?\d+(?:\.\d+)?)")


@dataclass(frozen=True, slots=True)
class MarketTypeConfig:
    """Sección ``market_type`` de ``config/portfolio.example.yaml``."""

    enabled: bool = False
    category: str = "tipo_mercado"
    max_age_days: float = 5.0
    match_multiplier: float = 1.5
    mismatch_multiplier: float = 0.5
    strategies: Mapping[str, tuple[str, ...]] = field(default_factory=dict)  # etiqueta → estrategias que encajan
    weights: Mapping[str, Mapping[str, float]] = field(default_factory=dict)  # etiqueta → estrategia → mult. aprendido

    def __post_init__(self) -> None:
        if self.max_age_days <= 0:
            raise ValueError("market_type.max_age_days debe ser positivo")
        for name in ("match_multiplier", "mismatch_multiplier"):
            value = getattr(self, name)
            if not (math.isfinite(value) and 0 <= value <= 10):
                raise ValueError(f"market_type.{name} debe estar entre 0 y 10")
        for label, table in self.weights.items():
            for strategy, value in table.items():
                if not (math.isfinite(value) and 0 <= value <= 10):
                    raise ValueError(f"market_type.weights.{label}.{strategy} debe estar entre 0 y 10")
        if self.enabled and not self.strategies and not self.weights:
            raise ValueError("market_type: activado pero sin 'strategies' ni 'weights'")

    @property
    def labels(self) -> frozenset[str]:
        """Tipos de mercado que la config sabe ponderar (con reparto fijo o con tabla aprendida)."""
        return frozenset(self.strategies) | frozenset(self.weights)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> MarketTypeConfig:
        if not data:
            return cls()
        enabled = data.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ValueError("market_type.enabled debe ser true o false")
        default = cls()
        raw = data.get("strategies") or {}
        if not isinstance(raw, Mapping) or any(not isinstance(v, list | tuple) for v in raw.values()):
            raise ValueError("market_type.strategies debe ser un mapa etiqueta → lista de estrategias")
        raw_weights = data.get("weights") or {}
        if not isinstance(raw_weights, Mapping) or any(not isinstance(v, Mapping) for v in raw_weights.values()):
            raise ValueError("market_type.weights debe ser un mapa etiqueta → {estrategia: multiplicador}")
        weights: dict[str, dict[str, float]] = {}
        for label, table in raw_weights.items():
            for strategy, value in table.items():
                if isinstance(value, bool) or not isinstance(value, int | float):
                    raise ValueError(f"market_type.weights.{label}.{strategy} debe ser un número")
            weights[str(label)] = {str(k): float(v) for k, v in table.items()}

        def num(key: str, fallback: float) -> float:
            value = data.get(key, fallback)
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise ValueError(f"market_type.{key} debe ser un número")
            return float(value)

        return cls(
            enabled=enabled,
            category=str(data.get("category", default.category)),
            max_age_days=num("max_age_days", default.max_age_days),
            match_multiplier=num("match_multiplier", default.match_multiplier),
            mismatch_multiplier=num("mismatch_multiplier", default.mismatch_multiplier),
            strategies={str(k): tuple(str(s) for s in v) for k, v in raw.items()},
            weights=weights,
        )


@dataclass(frozen=True, slots=True)
class SuggestedStopConfig:
    """Sección ``suggested_stop`` de ``config/portfolio.example.yaml``."""

    enabled: bool = False
    strategy_id: str = KEY_LEVELS_ID

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> SuggestedStopConfig:
        if not data:
            return cls()
        enabled = data.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ValueError("suggested_stop.enabled debe ser true o false")
        return cls(enabled=enabled, strategy_id=str(data.get("strategy_id", KEY_LEVELS_ID)))


def market_type_label(events: Sequence[MarketEvent], now: datetime, config: MarketTypeConfig) -> str | None:
    """Etiqueta del tipo de mercado vigente (el evento más reciente conocido y no viejo), o ``None``."""
    latest: MarketEvent | None = None
    for event in events:
        if event.category != config.category:
            continue
        if event.detected_at > now:
            raise LookAheadError(f"evento de tipo de mercado fechado en el futuro ({event.detected_at.isoformat()})")
        if latest is None or (event.detected_at, event.event_id) > (latest.detected_at, latest.event_id):
            latest = event
    if latest is None or now - latest.detected_at > timedelta(days=config.max_age_days):
        return None
    parts = latest.event_id.split(":")
    label = parts[2] if len(parts) >= 4 else ""
    return label if label in config.labels else None


def market_type_multipliers(label: str | None, config: MarketTypeConfig) -> dict[str, float]:
    """Multiplicador de peso por estrategia para el tipo ``label`` (vacío si no hay tipo o está apagado)."""
    if not config.enabled or label is None:
        return {}
    if label in config.weights:  # tabla aprendida: manda sobre el reparto fijo en este tipo de mercado
        return dict(config.weights[label])
    if label not in config.strategies:
        return {}
    fits = set(config.strategies[label])
    out: dict[str, float] = {}
    for strategies in config.strategies.values():
        for strategy in strategies:
            if strategy in fits:
                out[strategy] = config.match_multiplier
            elif strategy not in out:
                out[strategy] = config.mismatch_multiplier
    for strategy in fits:  # una estrategia que encaja manda sobre las que la dejan fuera en otro tipo
        out[strategy] = config.match_multiplier
    return out


def suggested_stop_distance(
    signals: Sequence[Signal],
    direction: Direction,
    price: float,
    config: SuggestedStopConfig,
    *,
    minimum: float,
    maximum: float,
) -> tuple[float, str] | None:
    """(distancia, motivo) del stop sugerido por ``key_levels_v1`` para una entrada en ``direction``, o ``None``."""
    if not config.enabled or direction is Direction.FLAT or not (math.isfinite(price) and price > 0):
        return None
    for signal in signals:
        if signal.strategy_id != config.strategy_id or signal.direction is not direction:
            continue
        if signal.suggested_stop is not None:  # S33: el campo manda; el texto queda para diarios antiguos
            level = signal.suggested_stop
        else:
            found = _STOP_RE.search(signal.reason)
            if found is None:
                continue
            level = float(found.group(1))
        distance = (price - level) / price if direction is Direction.LONG else (level - price) / price
        if minimum <= distance <= maximum:
            return distance, f"stop sugerido por {config.strategy_id} en {level:.2f} ({distance:.1%})"
    return None
