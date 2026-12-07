"""Ajuste de riesgo por eventos (bloque S11, reglas R1–R6 de I5). Determinista: sin IA ni azar.

Cada regla activa da un multiplicador entre 0 y 1 para ENTRADAS nuevas (0 = no entrar). Se toma el MÍNIMO de los
activos (no se multiplican: VIX, put/call y noticias negativas miden casi el mismo miedo). Nunca pasa de 1, nunca
abre ni cierra nada y nunca toca un FLAT (cerrar siempre se permite). El director lo aplica a ``base_risk``.

Cada regla (sección ``event_overlay`` de ``config/portfolio.example.yaml``) dice a qué eventos se aplica:
- ``category`` y, opcional, ``id_prefix`` (prefijo de ``event_id``) para distinguir fuentes de la misma categoría.
- ``asset_classes``: clases de activo a las que afecta. Así el VIX no frena cripto ni el miedo cripto las acciones.
- ``scope``: ``market`` = vale un evento sin instrumentos o que nombra el activo; ``instrument`` = solo si el evento
  nombra el activo (resultados, noticia de empresa).
- ``min_impact``: impacto mínimo del evento (p. ej. noticia grave = severidad >= 0,7).
- ``multiplier`` fijo, o ``impact_reduction`` k → multiplicador = 1 − k × impact (R1: VIX 40 → 0,5).
- ``active_days`` (opcional): el evento cuenta durante esos días desde ``detected_at``; si falta, cuenta mientras la
  fuente lo entregue.

Los eventos con ``detected_at`` posterior a ``now`` lanzan ``LookAheadError``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from core.config import load_config
from core.contracts import AssetClass, Instrument, LookAheadError, MarketEvent

_SCOPES = ("market", "instrument")


@dataclass(frozen=True, slots=True)
class OverlayRule:
    """Una regla R1–R6."""

    name: str
    category: str
    asset_classes: frozenset[AssetClass]
    scope: str = "market"
    id_prefix: str = ""
    min_impact: float = 0.0
    multiplier: float | None = None
    impact_reduction: float | None = None
    active_days: float | None = None

    def __post_init__(self) -> None:
        if self.scope not in _SCOPES:
            raise ValueError(f"event_overlay.{self.name}: scope debe ser market o instrument")
        if (self.multiplier is None) == (self.impact_reduction is None):
            raise ValueError(f"event_overlay.{self.name}: pon multiplier O impact_reduction (uno de los dos)")
        if self.multiplier is not None and not 0 <= self.multiplier <= 1:
            raise ValueError(f"event_overlay.{self.name}: multiplier debe estar entre 0 y 1")
        if self.impact_reduction is not None and not 0 <= self.impact_reduction <= 1:
            raise ValueError(f"event_overlay.{self.name}: impact_reduction debe estar entre 0 y 1")
        if not 0 <= self.min_impact <= 1 or (self.active_days is not None and self.active_days <= 0):
            raise ValueError(f"event_overlay.{self.name}: min_impact en [0, 1] y active_days > 0")
        if not self.asset_classes:
            raise ValueError(f"event_overlay.{self.name}: asset_classes no puede estar vacío")

    def applies(self, event: MarketEvent, instrument: Instrument, now: datetime) -> bool:
        if event.category != self.category or not event.event_id.startswith(self.id_prefix):
            return False
        if instrument.asset_class not in self.asset_classes or event.impact < self.min_impact:
            return False
        if self.scope == "instrument" and instrument not in event.instruments:
            return False
        if self.scope == "market" and event.instruments and instrument not in event.instruments:
            return False
        return self.active_days is None or now - event.detected_at <= timedelta(days=self.active_days)

    def value(self, event: MarketEvent) -> float:
        if self.multiplier is not None:
            return self.multiplier
        return max(0.0, min(1.0, 1 - (self.impact_reduction or 0.0) * event.impact))


@dataclass(frozen=True, slots=True)
class OverlayResult:
    """Multiplicador final (0..1) y motivos de cada regla que ha actuado."""

    multiplier: float
    reasons: tuple[str, ...]


class EventOverlay:
    """``(eventos, activo, now) → (multiplicador 0..1, motivos)``."""

    def __init__(self, rules: Sequence[OverlayRule], *, enabled: bool = True) -> None:
        self.rules = tuple(rules)
        self.enabled = enabled

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> EventOverlay:
        if not data:
            return cls((), enabled=False)
        enabled = data.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("event_overlay.enabled debe ser true o false")
        rules: list[OverlayRule] = []
        for raw in data.get("rules") or []:
            if not isinstance(raw, dict) or "name" not in raw or "category" not in raw:
                raise ValueError("event_overlay.rules: cada regla necesita name y category")
            classes = raw.get("asset_classes") or []
            rules.append(
                OverlayRule(
                    name=str(raw["name"]),
                    category=str(raw["category"]),
                    asset_classes=frozenset(AssetClass(c) for c in classes),
                    scope=str(raw.get("scope", "market")),
                    id_prefix=str(raw.get("id_prefix", "")),
                    min_impact=float(raw.get("min_impact", 0.0)),
                    multiplier=None if raw.get("multiplier") is None else float(raw["multiplier"]),
                    impact_reduction=None if raw.get("impact_reduction") is None else float(raw["impact_reduction"]),
                    active_days=None if raw.get("active_days") is None else float(raw["active_days"]),
                )
            )
        names = [r.name for r in rules]
        if len(names) != len(set(names)):
            raise ValueError("event_overlay.rules: nombres repetidos")
        return cls(rules, enabled=enabled)

    def evaluate(self, events: Sequence[MarketEvent], instrument: Instrument, now: datetime) -> OverlayResult:
        if not self.enabled:
            return OverlayResult(1.0, ())
        result = 1.0
        reasons: list[str] = []
        for event in sorted(events, key=lambda e: (e.detected_at, e.event_id)):
            if event.detected_at > now:
                raise LookAheadError(f"evento {event.event_id} fechado en el futuro ({event.detected_at.isoformat()})")
            for rule in self.rules:
                if rule.applies(event, instrument, now):
                    value = rule.value(event)
                    result = min(result, value)
                    reasons.append(f"{rule.name}: ×{value:.2f} ({event.event_id})")
        return OverlayResult(result, tuple(reasons))


def load_event_overlay() -> EventOverlay:
    return EventOverlay.from_dict(load_config("portfolio").get("event_overlay"))
