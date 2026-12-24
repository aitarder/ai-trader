"""Análisis en directo entre velas (bloque S34): disparadores que piden una decisión extra.

Además de la decisión de cada vela de 1 h (S24), con ``live_analysis.enabled: true`` el motor mira los precios en
directo (``source``: Yahoo gratis, ``execution.yahoo_quotes``, o IBKR, ``execution.live_quotes``) y, si pasa
algo, pide una decisión EXTRA sobre ese activo
(``Engine.decide_extra``: mismo director, mismo ``risk/``). Tres disparadores:

- **salto**: el precio se mueve ``jump_pct`` o más en ``jump_window_minutes``.
- **volumen**: el ritmo de volumen de los últimos ``volume_window_minutes`` es ``volume_factor`` veces el de la hora
  anterior (se compara el feed consigo mismo: no depende de la unidad del volumen).
- **noticia**: una noticia importante de C29 (``ImportantNewsSource``, definido aquí; ``events/`` lo implementará).

Cada activo tiene un enfriamiento (``cooldown_minutes``) para no repetir. Apagado (por defecto) no cambia nada.
Todo disparo y su motivo quedan en el diario como aviso (lo ve la app) y la decisión lleva "disparador: ..." en notas.
"""

from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from core.contracts import Bar, Instrument
from execution.live_quotes import LiveQuote, QuoteFeed

JUMP = "salto"
VOLUME = "volumen"
NEWS = "noticia"
QUOTE_SOURCES = ("yahoo", "ibkr")
QUOTE_MAX_AGE = timedelta(minutes=5)  # con Yahoo caído el feed repite su último precio: más viejo ya no es «en directo»


@dataclass(frozen=True, slots=True)
class ImportantNews:
    """Noticia importante ya clasificada (la produce C29). ``importance`` 0..1."""

    news_id: str
    detected_at: datetime
    instruments: tuple[Instrument, ...]
    importance: float
    summary: str


class ImportantNewsSource(Protocol):
    """events/ (C29) — noticias importantes conocidas hasta ``as_of`` (sin mirar el futuro)."""

    def important_news(self, *, as_of: datetime) -> Sequence[ImportantNews]: ...


@dataclass(frozen=True, slots=True)
class Trigger:
    kind: str
    instrument: Instrument
    at: datetime
    reason: str


@dataclass(frozen=True, slots=True)
class LiveAnalysisConfig:
    """Sección ``live_analysis`` de ``config/live.example.yaml``."""

    enabled: bool = False
    source: str = "yahoo"  # «yahoo» (gratis, sin suscripción) o «ibkr» (ticks de IBKR: exige suscripción de datos)
    poll_seconds: float = 30.0
    max_lines: int = 100
    jump_pct: float = 0.01
    jump_window_minutes: float = 10.0
    volume_factor: float = 3.0
    volume_window_minutes: float = 5.0
    volume_baseline_minutes: float = 60.0
    news_min_importance: float = 0.7
    news_max_age_minutes: float = 30.0
    cooldown_minutes: float = 30.0

    def __post_init__(self) -> None:
        for name in (
            "poll_seconds",
            "jump_pct",
            "jump_window_minutes",
            "volume_factor",
            "volume_window_minutes",
            "volume_baseline_minutes",
            "news_max_age_minutes",
        ):
            value = getattr(self, name)
            if not (math.isfinite(value) and value > 0):
                raise ValueError(f"live_analysis: {name} debe ser positivo")
        if not 0 <= self.news_min_importance <= 1:
            raise ValueError("live_analysis: news_min_importance debe estar entre 0 y 1")
        if self.cooldown_minutes < 0:
            raise ValueError("live_analysis: cooldown_minutes no puede ser negativo")
        if self.source not in QUOTE_SOURCES:
            raise ValueError(f"live_analysis: source debe ser {' o '.join(QUOTE_SOURCES)}, recibido {self.source!r}")
        if not 1 <= self.max_lines <= 100:
            raise ValueError("live_analysis: max_lines debe estar entre 1 y 100 (tope gratis de IBKR)")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> LiveAnalysisConfig:
        if not data:
            return cls()
        enabled = data.get("enabled", False)
        if not isinstance(enabled, bool):
            raise ValueError(f"live_analysis: enabled debe ser true o false, recibido {enabled!r}")
        defaults = cls()
        values: dict[str, Any] = {}
        for name in (
            "poll_seconds",
            "jump_pct",
            "jump_window_minutes",
            "volume_factor",
            "volume_window_minutes",
            "volume_baseline_minutes",
            "news_min_importance",
            "news_max_age_minutes",
            "cooldown_minutes",
        ):
            values[name] = float(data.get(name, getattr(defaults, name)))
        source = str(data.get("source", defaults.source)).strip().lower()
        return cls(enabled=enabled, source=source, max_lines=int(data.get("max_lines", defaults.max_lines)), **values)


@dataclass(slots=True)
class LiveAnalysis:
    """Vigila los precios en directo y devuelve los disparadores de cada ciclo (``poll``)."""

    config: LiveAnalysisConfig
    feed: QuoteFeed
    news: ImportantNewsSource | None = None
    started_at: datetime | None = None
    _history: dict[Instrument, deque[LiveQuote]] = field(default_factory=dict)
    _last_fired: dict[Instrument, datetime] = field(default_factory=dict)
    _seen_news: set[tuple[str, Instrument]] = field(default_factory=set)
    last_quotes: Mapping[Instrument, LiveQuote] = field(default_factory=dict)

    def poll(self, now: datetime) -> list[Trigger]:
        if self.started_at is None:
            self.started_at = now
        quotes = {i: quote for i, quote in self.feed.quotes(now).items() if now - quote.at <= QUOTE_MAX_AGE}
        self.last_quotes = quotes
        keep = timedelta(minutes=max(self.config.volume_baseline_minutes, self.config.jump_window_minutes) * 1.5)
        for instrument, quote in quotes.items():
            history = self._history.setdefault(instrument, deque())
            history.append(quote)
            while history and now - history[0].at > keep:
                history.popleft()
        found: list[Trigger] = []
        for instrument in quotes:
            for trigger in (self._jump(instrument, now), self._volume(instrument, now)):
                if trigger is not None:
                    found.append(trigger)
        found += self._news(now)
        out: list[Trigger] = []
        cooldown = timedelta(minutes=self.config.cooldown_minutes)
        for trigger in found:  # uno por activo y enfriamiento: el primero (salto > volumen > noticia) manda
            last = self._last_fired.get(trigger.instrument)
            if last is not None and now - last < cooldown:
                continue
            self._last_fired[trigger.instrument] = now
            out.append(trigger)
        return out

    def continue_from(self, previous: LiveAnalysis) -> None:
        """Sigue donde lo dejó ``previous``: al rotar la lista del día se monta otra sesión con su propio análisis.

        Empezando de cero se repetían las noticias ya avisadas, se perdía el enfriamiento y los activos que siguen
        en la lista pasaban media hora sin poder detectar un volumen anormal."""
        self.started_at = previous.started_at
        self._history = previous._history
        self._last_fired = previous._last_fired
        self._seen_news = previous._seen_news

    def provisional_bar(self, instrument: Instrument, last_bar: Bar, now: datetime) -> Bar | None:
        """Vela parcial desde el cierre de ``last_bar`` hasta ahora con los precios vistos (None si no hay datos)."""
        points = [q for q in self._history.get(instrument, ()) if q.at > last_bar.timestamp]
        if not points or now <= last_bar.timestamp:
            return None
        prices = [last_bar.close] + [q.price for q in points]
        close = points[-1].price
        volume = max(0.0, points[-1].day_volume - points[0].day_volume)
        return Bar(instrument, now, now, last_bar.close, max(prices), min(prices), close, volume)

    # ------------------------------------------------------------------------------------------ disparadores

    def _jump(self, instrument: Instrument, now: datetime) -> Trigger | None:
        history = self._history[instrument]
        window = timedelta(minutes=self.config.jump_window_minutes)
        past = [q for q in history if now - q.at <= window]
        if len(past) < 2:
            return None
        reference, current = past[0], past[-1]
        move = current.price / reference.price - 1
        if abs(move) < self.config.jump_pct:
            return None
        return Trigger(
            JUMP,
            instrument,
            now,
            f"salto de precio {move:+.2%} en {(current.at - reference.at).total_seconds() / 60:.0f} min "
            f"({reference.price:g} → {current.price:g})",
        )

    def _volume(self, instrument: Instrument, now: datetime) -> Trigger | None:
        history = list(self._history[instrument])
        recent_from = now - timedelta(minutes=self.config.volume_window_minutes)
        base_from = recent_from - timedelta(minutes=self.config.volume_baseline_minutes)
        recent = [q for q in history if q.at >= recent_from]
        base = [q for q in history if base_from <= q.at <= recent[0].at] if recent else []
        if len(recent) < 2 or len(base) < 2:
            return None
        recent_rate = _rate(recent)
        base_rate = _rate(base)
        # El baseline necesita casi toda su ventana (si no, no se sabe qué es "normal").
        if (base[-1].at - base[0].at).total_seconds() < 0.5 * self.config.volume_baseline_minutes * 60:
            return None
        if base_rate <= 0 or recent_rate < self.config.volume_factor * base_rate:
            return None
        return Trigger(
            VOLUME,
            instrument,
            now,
            f"volumen anormal: ritmo {recent_rate / base_rate:.1f} veces el de la hora anterior",
        )

    def _news(self, now: datetime) -> list[Trigger]:
        if self.news is None:
            return []
        out: list[Trigger] = []
        max_age = timedelta(minutes=self.config.news_max_age_minutes)
        for item in self.news.important_news(as_of=now):
            if item.detected_at > now or now - item.detected_at > max_age:
                continue
            if item.importance < self.config.news_min_importance:
                continue
            for instrument in item.instruments:
                # Sin precio todavía (primer minuto de la sesión, Yahoo caído) la noticia espera: no se da por vista.
                if instrument not in self.last_quotes or (item.news_id, instrument) in self._seen_news:
                    continue
                self._seen_news.add((item.news_id, instrument))
                out.append(
                    Trigger(NEWS, instrument, now, f"noticia importante ({item.importance:.2f}): {item.summary}")
                )
        return out


def _rate(points: Sequence[LiveQuote]) -> float:
    """Volumen por segundo entre el primer y el último punto (el volumen del día solo sube)."""
    seconds = (points[-1].at - points[0].at).total_seconds()
    if seconds <= 0:
        return 0.0
    return max(0.0, points[-1].day_volume - points[0].day_volume) / seconds
