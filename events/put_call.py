"""Ratio put/call de Cboe como confirmación de miedo (bloque C14).

``PutCallEventSource`` cumple ``core.interfaces.EventSource``: devuelve un ``MarketEvent`` de categoría ``"miedo"``
cuando la media de ``smoothing_days`` días del ratio put/call está en su zona alta (por encima de su percentil
``high_percentile`` de la última ventana). Es solo una CONFIRMACIÓN con peso bajo: no hay un estudio sólido que
muestre que el ratio agregado, por sí solo, reduzca el drawdown (``docs/investigacion/I5_noticias_sentimiento.md``,
sección 4). Por eso ``impact`` y ``confidence`` tienen un tope bajo en la config.

Reglas (``config/events.example.yaml``, sección ``put_call_v1``, PROVISIONALES):

- **Percentil móvil sin mirar al futuro.** La media suavizada de hoy se compara solo con las ``percentile_window``
  medias anteriores (sin incluir la de hoy) que ya se conocían en ``as_of``. ``rank`` = fracción de esas medias
  estrictamente menores que la de hoy; hay evento si ``rank >= high_percentile``. Hacen falta al menos
  ``min_history`` medias previas; si no, sin evento.
- **Dato del día disponible tras el cierre.** El ratio de la sesión D se da por conocido desde las 00:00 UTC del día
  siguiente (conservador: Cboe lo publica tras el cierre). Nunca se usa un dato con ``known_at > as_of``.
- **impact** = ``max_impact`` × (0,5 + 0,5 × x), con x = (rank − high_percentile) / (1 − high_percentile) recortado a
  0..1. **urgency** = x. **confidence** = valor fijo bajo. ``expected_direction`` = ``FLAT``.
- **instruments** = ``()``: afecta a acciones, ETF e índices, pero hoy un evento sin instrumentos llega también a
  cripto (limitación señalada en I5: el ajuste por clase de activo debe hacerlo quien consuma el evento).
- ``event_id`` = ``"miedo:put_call:<fecha de la última sesión>"``.
- Sin datos, último dato con más de ``max_staleness_days`` días, ratios no positivos o no finitos → sin evento.

``CboeCsvClient`` lee los CSV públicos de Cboe. ATENCIÓN: (a) los ficheros históricos gratis llegan solo a octubre de
2019; para hoy hace falta la página de estadísticas diarias, que NO está implementada; (b) el formato de columnas
(``DATE``, ``CALL``, ``PUT``, ``TOTAL``, ``P/C Ratio``) no se pudo comprobar contra el fichero real en este entorno
(sin red); (c) revisar las condiciones de uso de Cboe antes de automatizar la descarga.
"""

from __future__ import annotations

import csv
import io
import math
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Protocol

from core.config import load_config
from core.contracts import Direction, MarketEvent
from events._cache import ChunkCache

SOURCE_ID = "put_call_v1"
CATEGORY = "miedo"
CBOE_EQUITY_URL = "https://cdn.cboe.com/resources/options/volume_and_call_put_ratios/equitypc.csv"
CBOE_TOTAL_URL = "https://cdn.cboe.com/resources/options/volume_and_call_put_ratios/totalpc.csv"


class PutCallUnavailable(Exception):  # noqa: N818 - nombre de la API pública del bloque
    """La serie put/call no se pudo leer (sin red, formato ilegible...)."""


@dataclass(frozen=True, slots=True)
class PutCallPoint:
    """Ratio put/call (puts / calls) de la sesión ``day``."""

    day: date
    ratio: float


class PutCallClient(Protocol):
    """Lo mínimo que se pide a un cliente: puntos entre ``start`` y ``end``. Sin red → ``PutCallUnavailable``."""

    def put_call(self, start: date, end: date) -> Sequence[PutCallPoint]: ...


def parse_cboe_csv(text: str) -> list[PutCallPoint]:
    """Lee un CSV de Cboe: ignora las líneas previas a la cabecera y las filas ilegibles."""
    lines = text.splitlines()
    header = next(
        (
            i
            for i, line in enumerate(lines)
            if "DATE" in line.upper() and ("P/C" in line.upper() or "PUT" in line.upper())
        ),
        None,
    )
    if header is None:
        raise PutCallUnavailable("CSV de Cboe sin cabecera DATE / P/C Ratio")
    reader = csv.DictReader(io.StringIO("\n".join(lines[header:])))
    points: dict[date, PutCallPoint] = {}
    for raw in reader:
        row = {str(k).strip().upper(): (v or "").strip() for k, v in raw.items() if k}
        day = _parse_day(row.get("DATE", ""))
        ratio = _to_float(row.get("P/C RATIO", ""))
        if ratio is None:
            put, call = _to_float(row.get("PUT", "")), _to_float(row.get("CALL", ""))
            ratio = put / call if put is not None and call else None
        if day is not None and ratio is not None:
            points[day] = PutCallPoint(day, ratio)
    return sorted(points.values(), key=lambda p: p.day)


def _parse_day(text: str) -> date | None:
    for fmt in ("%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _to_float(text: str) -> float | None:
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


class CboeCsvClient:
    """Cliente real: descarga un CSV de Cboe (por defecto el de acciones) y devuelve los puntos del rango."""

    def __init__(self, url: str = CBOE_EQUITY_URL, *, timeout_seconds: float = 20.0) -> None:
        if not url.startswith("https://"):
            raise ValueError("url debe empezar por https://")
        self._url = url
        self._timeout = timeout_seconds

    def put_call(self, start: date, end: date) -> Sequence[PutCallPoint]:
        request = urllib.request.Request(self._url)  # noqa: S310 - https validado
        try:
            with urllib.request.urlopen(request, timeout=self._timeout) as response:  # noqa: S310
                text = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            raise PutCallUnavailable(f"Cboe respondió HTTP {exc.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise PutCallUnavailable(f"Cboe no disponible ({type(exc).__name__})") from None
        return [p for p in parse_cboe_csv(text) if start <= p.day <= end]


@dataclass(frozen=True, slots=True)
class PutCallParams:
    """Parámetros validados de ``put_call_v1`` (ver ``config/events.example.yaml``)."""

    smoothing_days: int
    high_percentile: float
    percentile_window: int
    min_history: int
    max_staleness_days: float
    max_impact: float
    confidence: float
    cache_chunk_days: int = 90
    cache_refresh_days: int = 7

    def __post_init__(self) -> None:
        for name in ("high_percentile", "max_staleness_days", "max_impact", "confidence"):
            if not math.isfinite(getattr(self, name)):
                raise ValueError(f"{name} debe ser un número finito")
        if self.smoothing_days < 1:
            raise ValueError("smoothing_days debe ser al menos 1")
        if not 0 < self.high_percentile < 1:
            raise ValueError("high_percentile debe estar entre 0 y 1 (sin incluirlos)")
        if self.percentile_window < 2:
            raise ValueError("percentile_window debe ser al menos 2")
        if not 1 <= self.min_history <= self.percentile_window:
            raise ValueError("min_history debe estar entre 1 y percentile_window")
        if self.max_staleness_days <= 0:
            raise ValueError("max_staleness_days debe ser positivo")
        for name in ("max_impact", "confidence"):
            if not 0 <= getattr(self, name) <= 1:
                raise ValueError(f"{name} debe estar entre 0 y 1")
        if self.cache_chunk_days < 1 or self.cache_refresh_days < 1:
            raise ValueError("cache_chunk_days y cache_refresh_days deben ser al menos 1")

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> PutCallParams:
        required = (
            "smoothing_days",
            "high_percentile",
            "percentile_window",
            "min_history",
            "max_staleness_days",
            "max_impact",
            "confidence",
        )
        missing = [k for k in required if k not in raw]
        if missing:
            raise ValueError(f"{SOURCE_ID}: faltan parámetros {', '.join(missing)}")
        return cls(
            smoothing_days=_integer(raw, "smoothing_days"),
            high_percentile=_number(raw, "high_percentile"),
            percentile_window=_integer(raw, "percentile_window"),
            min_history=_integer(raw, "min_history"),
            max_staleness_days=_number(raw, "max_staleness_days"),
            max_impact=_number(raw, "max_impact"),
            confidence=_number(raw, "confidence"),
            cache_chunk_days=_integer(raw, "cache_chunk_days") if "cache_chunk_days" in raw else 90,
            cache_refresh_days=_integer(raw, "cache_refresh_days") if "cache_refresh_days" in raw else 7,
        )


def _number(raw: Mapping[str, Any], key: str) -> float:
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{SOURCE_ID}.{key} debe ser un número finito, recibido {value!r}")
    return float(value)


def _integer(raw: Mapping[str, Any], key: str) -> int:
    value = raw[key]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{SOURCE_ID}.{key} debe ser un entero, recibido {value!r}")
    return value


def load_put_call_params() -> PutCallParams:
    """Lee la sección ``put_call_v1`` de ``config/events.yaml`` (o del ejemplo)."""
    section = load_config("events").get(SOURCE_ID)
    if not isinstance(section, Mapping):
        raise ValueError(f"config/events: falta la sección {SOURCE_ID}")
    return PutCallParams.from_mapping(section)


def known_at(day: date) -> datetime:
    """Momento desde el que el ratio de la sesión ``day`` se puede usar: 00:00 UTC del día siguiente."""
    return datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=UTC)


class PutCallEventSource:
    """Evento de miedo por put/call alto. Cumple ``EventSource``. ``params=None`` = leer la config de ejemplo."""

    def __init__(self, client: PutCallClient, params: PutCallParams | Mapping[str, Any] | None = None) -> None:
        if params is None:
            params = load_put_call_params()
        elif not isinstance(params, PutCallParams):
            params = PutCallParams.from_mapping(params)
        self.params = params
        self._cache: ChunkCache[PutCallPoint] = ChunkCache(
            client.put_call, chunk_days=params.cache_chunk_days, refresh_days=params.cache_refresh_days
        )

    @property
    def fetches(self) -> int:
        """Llamadas reales hechas al cliente hasta ahora."""
        return self._cache.fetches

    def events(self, *, as_of: datetime) -> Sequence[MarketEvent]:
        """Evento de put/call alto activo en ``as_of`` (lista con uno) o lista vacía."""
        if as_of.tzinfo is None or as_of.utcoffset() is None:
            raise ValueError("as_of debe llevar zona horaria (UTC)")
        p = self.params
        today = as_of.astimezone(UTC).date()
        # sesiones necesarias ≈ ventana + suavizado; en días naturales con margen para fines de semana y festivos
        needed = p.percentile_window + p.smoothing_days
        start = today - timedelta(days=needed * 7 // 5 + 14)
        try:
            raw = self._cache.get(start, today, as_of)
        except PutCallUnavailable:
            return []
        by_day = {
            pt.day: pt.ratio for pt in raw if known_at(pt.day) <= as_of and math.isfinite(pt.ratio) and pt.ratio > 0
        }
        days = sorted(by_day)[-needed:]
        if not days or as_of - datetime.combine(days[-1], time(0), tzinfo=UTC) > timedelta(days=p.max_staleness_days):
            return []
        ratios = [by_day[d] for d in days]
        k = p.smoothing_days
        smoothed = [sum(ratios[i - k + 1 : i + 1]) / k for i in range(k - 1, len(ratios))]
        if len(smoothed) < p.min_history + 1:
            return []
        current, window = smoothed[-1], smoothed[-1 - p.percentile_window : -1]
        rank = sum(1 for v in window if v < current) / len(window)
        if rank < p.high_percentile:
            return []
        x = min(1.0, max(0.0, (rank - p.high_percentile) / (1 - p.high_percentile)))
        last = days[-1].isoformat()
        summary = (
            f"Put/call alto: media de {k} días {current:.2f} (percentil {rank:.0%} de las últimas "
            f"{len(window)} medias; umbral {p.high_percentile:.0%}), dato de {last}. Confirmación de miedo con "
            "peso bajo, sin dirección."
        )
        return [
            MarketEvent(
                event_id=f"{CATEGORY}:put_call:{last}",
                detected_at=known_at(days[-1]),
                category=CATEGORY,
                instruments=(),
                impact=p.max_impact * (0.5 + 0.5 * x),
                expected_direction=Direction.FLAT,
                urgency=x,
                confidence=p.confidence,
                summary=summary,
            )
        ]
