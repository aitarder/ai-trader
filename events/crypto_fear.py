"""Miedo extremo en cripto a partir del índice Fear & Greed de alternative.me (bloque C14).

``CryptoFearEventSource`` cumple ``core.interfaces.EventSource``: devuelve un ``MarketEvent`` de categoría
``"miedo"`` cuando el índice (0 = miedo extremo, 100 = codicia extrema) está en ``extreme_fear_level`` o por debajo.
Solo afecta a las criptomonedas que se le pasan (``AssetClass.CRYPTO``); a acciones no (regla R5 de
``docs/investigacion/I5_noticias_sentimiento.md``). ``expected_direction`` = ``FLAT``: sirve para AJUSTAR RIESGO.

ATRIBUCIÓN (condición de uso de alternative.me): los datos se pueden usar, también en comercial, con la fuente
visible junto al dato. Por eso ``ATTRIBUTION`` va en el ``summary`` de cada evento y la app debe mostrarla.

Reglas (``config/events.example.yaml``, sección ``crypto_fear_v1``, PROVISIONALES):

- **Point-in-time.** El valor con ``timestamp`` en el día D se da por conocido ``known_lag_hours`` horas después
  de ese ``timestamp`` (por defecto 24, conservador: no se sabe a qué hora del día se calcula ni si se revisan
  valores pasados). Nunca se usa un valor con ``known_at > as_of``. ``detected_at`` = ese momento.
- **impact** = 0,5 + 0,5 × (nivel − valor) / nivel: 0,5 justo en el umbral, 1 con el índice en 0.
  **urgency** = caída respecto al valor conocido anterior / ``full_drop`` puntos, recortada a 0..1 (sin valor previo:
  = impact). **confidence** fija.
- ``event_id`` = ``"miedo:alternative.me:<fecha del valor>"``.
- Sin datos, último valor con más de ``max_staleness_days`` días, valores fuera de 0..100 → sin evento.

La API gratis (``https://api.alternative.me/fng/?limit=0``) devuelve todo el histórico de una vez, así que la
caché es de la serie entera: se vuelve a pedir solo si el último valor guardado ya es viejo y han pasado
``cache_refresh_hours`` horas de ``as_of`` (en backtest, con el histórico entero guardado, no se vuelve a pedir).
Los fallos del cliente no se guardan.
"""

from __future__ import annotations

import json
import math
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from core.config import load_config
from core.contracts import AssetClass, Direction, Instrument, MarketEvent

SOURCE_ID = "crypto_fear_v1"
CATEGORY = "miedo"
ATTRIBUTION = "Fear & Greed Index: alternative.me"
API_URL = "https://api.alternative.me/fng/?limit=0&format=json"


class FearGreedUnavailable(Exception):  # noqa: N818 - nombre de la API pública del bloque
    """El índice no se pudo leer (sin red, respuesta ilegible...)."""


@dataclass(frozen=True, slots=True)
class FearGreedPoint:
    """Valor del índice (0..100) con el ``timestamp`` (UTC) que da alternative.me."""

    timestamp: datetime
    value: float


class FearGreedClient(Protocol):
    """Lo mínimo que se pide a un cliente: todo el histórico disponible. Sin red → ``FearGreedUnavailable``."""

    def history(self) -> Sequence[FearGreedPoint]: ...


def parse_fng_response(payload: Any) -> list[FearGreedPoint]:
    """Convierte el JSON de la API (``{"data": [{"value": "40", "timestamp": "..."}]}``); ignora filas ilegibles."""
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise FearGreedUnavailable("respuesta de alternative.me sin 'data'")
    points: dict[datetime, FearGreedPoint] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            when = datetime.fromtimestamp(int(row["timestamp"]), tz=UTC)
            value = float(row["value"])
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
        if math.isfinite(value):
            points[when] = FearGreedPoint(when, value)
    return sorted(points.values(), key=lambda p: p.timestamp)


class AlternativeMeClient:
    """Cliente real de la API gratis de alternative.me (sin clave)."""

    def __init__(self, url: str = API_URL, *, timeout_seconds: float = 10.0) -> None:
        if not url.startswith("https://"):
            raise ValueError("url debe empezar por https://")
        self._url = url
        self._timeout = timeout_seconds

    def history(self) -> Sequence[FearGreedPoint]:
        request = urllib.request.Request(self._url)  # noqa: S310 - https validado
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                payload = json.load(response)
        except urllib.error.HTTPError as exc:
            raise FearGreedUnavailable(f"alternative.me respondió HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            raise FearGreedUnavailable(f"alternative.me no disponible ({type(exc).__name__})") from None
        return parse_fng_response(payload)


@dataclass(frozen=True, slots=True)
class CryptoFearParams:
    """Parámetros validados de ``crypto_fear_v1`` (ver ``config/events.example.yaml``)."""

    extreme_fear_level: float
    full_drop: float
    known_lag_hours: float
    max_staleness_days: float
    confidence: float
    cache_refresh_hours: float
    attribution: str

    def __post_init__(self) -> None:
        for name in (
            "extreme_fear_level",
            "full_drop",
            "known_lag_hours",
            "max_staleness_days",
            "confidence",
            "cache_refresh_hours",
        ):
            if not math.isfinite(getattr(self, name)):
                raise ValueError(f"{name} debe ser un número finito")
        if not 0 < self.extreme_fear_level < 100:
            raise ValueError("extreme_fear_level debe estar entre 0 y 100 (sin incluirlos)")
        if self.full_drop <= 0:
            raise ValueError("full_drop debe ser positivo")
        if self.known_lag_hours < 0:
            raise ValueError("known_lag_hours no puede ser negativo")
        if self.max_staleness_days <= 0:
            raise ValueError("max_staleness_days debe ser positivo")
        if not 0 <= self.confidence <= 1:
            raise ValueError("confidence debe estar entre 0 y 1")
        if self.cache_refresh_hours <= 0:
            raise ValueError("cache_refresh_hours debe ser positivo")
        if not self.attribution.strip():
            raise ValueError("attribution no puede estar vacía (condición de uso de alternative.me)")

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> CryptoFearParams:
        required = (
            "extreme_fear_level",
            "full_drop",
            "known_lag_hours",
            "max_staleness_days",
            "confidence",
            "cache_refresh_hours",
            "attribution",
        )
        missing = [k for k in required if k not in raw]
        if missing:
            raise ValueError(f"{SOURCE_ID}: faltan parámetros {', '.join(missing)}")
        return cls(
            extreme_fear_level=_number(raw, "extreme_fear_level"),
            full_drop=_number(raw, "full_drop"),
            known_lag_hours=_number(raw, "known_lag_hours"),
            max_staleness_days=_number(raw, "max_staleness_days"),
            confidence=_number(raw, "confidence"),
            cache_refresh_hours=_number(raw, "cache_refresh_hours"),
            attribution=str(raw["attribution"]),
        )


def _number(raw: Mapping[str, Any], key: str) -> float:
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{SOURCE_ID}.{key} debe ser un número finito, recibido {value!r}")
    return float(value)


def load_crypto_fear_params() -> CryptoFearParams:
    """Lee la sección ``crypto_fear_v1`` de ``config/events.yaml`` (o del ejemplo)."""
    section = load_config("events").get(SOURCE_ID)
    if not isinstance(section, Mapping):
        raise ValueError(f"config/events: falta la sección {SOURCE_ID}")
    return CryptoFearParams.from_mapping(section)


class CryptoFearEventSource:
    """Evento de miedo cripto extremo. Cumple ``EventSource``. ``instruments`` = las criptos afectadas."""

    def __init__(
        self,
        client: FearGreedClient,
        instruments: Sequence[Instrument],
        params: CryptoFearParams | Mapping[str, Any] | None = None,
    ) -> None:
        if params is None:
            params = load_crypto_fear_params()
        elif not isinstance(params, CryptoFearParams):
            params = CryptoFearParams.from_mapping(params)
        self.params = params
        self._client = client
        self._instruments = tuple(i for i in instruments if i.asset_class is AssetClass.CRYPTO)
        self._cache: list[FearGreedPoint] = []
        self._fetched_at: datetime | None = None
        self.fetches = 0  # llamadas reales al cliente

    def known_at(self, point: FearGreedPoint) -> datetime:
        """Momento desde el que el valor se puede usar: su ``timestamp`` + ``known_lag_hours``."""
        return point.timestamp + timedelta(hours=self.params.known_lag_hours)

    def _history(self, as_of: datetime) -> list[FearGreedPoint]:
        """Serie guardada; se vuelve a pedir si no hay nada o si el último valor ya es viejo y toca refrescar."""
        p = self.params
        due = self._fetched_at is None or not timedelta(0) <= as_of - self._fetched_at < timedelta(
            hours=p.cache_refresh_hours
        )
        stale = not self._cache or as_of - self._cache[-1].timestamp > timedelta(days=1) + timedelta(
            hours=p.known_lag_hours
        )
        if self._fetched_at is None or (due and (stale or as_of < self._fetched_at)):
            self._cache = list(self._client.history())  # si falla, no se toca la caché ni _fetched_at
            self._fetched_at = as_of
            self.fetches += 1
        return self._cache

    def events(self, *, as_of: datetime) -> Sequence[MarketEvent]:
        """Evento de miedo cripto extremo activo en ``as_of`` (uno, con todas las criptos) o lista vacía."""
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of debe llevar zona horaria (UTC)")
        p = self.params
        if not self._instruments:
            return []
        try:
            history = self._history(as_of)
        except FearGreedUnavailable:
            return []
        known = [pt for pt in history if self.known_at(pt) <= as_of and 0 <= pt.value <= 100]
        if not known:
            return []
        last = known[-1]
        if as_of - last.timestamp > timedelta(days=p.max_staleness_days):
            return []
        level = p.extreme_fear_level
        if last.value > level:
            return []
        impact = min(1.0, 0.5 + 0.5 * (level - last.value) / level)
        drop = (known[-2].value - last.value) / p.full_drop if len(known) >= 2 else impact
        urgency = min(1.0, max(0.0, drop))
        day = last.timestamp.date().isoformat()
        summary = (
            f"Miedo extremo cripto: índice {last.value:.0f} (≤ {level:g}) del {day}. Reducir riesgo en cripto, "
            f"sin dirección. {p.attribution}"
        )
        return [
            MarketEvent(
                event_id=f"{CATEGORY}:alternative.me:{day}",
                detected_at=self.known_at(last),
                category=CATEGORY,
                instruments=self._instruments,
                impact=impact,
                expected_direction=Direction.FLAT,
                urgency=urgency,
                confidence=p.confidence,
                summary=summary,
            )
        ]
