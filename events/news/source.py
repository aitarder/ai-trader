"""``NewsEventSource``: noticias clasificadas como ``MarketEvent`` (cumple ``core.interfaces.EventSource``).

Lee SOLO lo guardado en ``NewsStore``; nunca llama a Claude ni al proveedor.

- ``detected_at = max(received_at, classified_at)`` (una noticia clasificada con 3 h de retraso no existe para el motor
  hasta 3 h después). Si no hay ``received_at`` (histórico importado) se usa ``published_at + publish_margin``.
- ``events(as_of)`` devuelve las noticias con ``detected_at <= as_of`` y no más viejas que ``max_age``.
- **Modo sombra** (``shadow=True``, por defecto): los eventos se graban y se consultan, pero con ``impact = 0`` y
  ``urgency = 0``, así que no ajustan el riesgo. La severidad de Haiku se conserva en ``summary`` para validarla.
  Con ``shadow=False``: ``impact = urgency = severity`` (activar solo tras validar).
- ``expected_direction = FLAT`` siempre (la dirección de Haiku no abre operaciones; va en ``summary``).
- ``instruments``: los tickers de la clasificación que estén en ``instruments``. Si Haiku nombra tickers y NINGUNO se
  conoce, la noticia se ignora (con ``()`` afectaría a todo el mercado). Sin tickers (macro, geopolítica) → ``()``.
- Noticias con clasificación inválida (neutral) no generan evento.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta

from core.contracts import Direction, Instrument, MarketEvent
from events.news.store import NewsStore, StoredNews


class NewsEventSource:
    def __init__(
        self,
        store: NewsStore,
        instruments: Mapping[str, Instrument],
        *,
        shadow: bool = True,
        publish_margin: timedelta = timedelta(hours=2),
        max_age: timedelta = timedelta(hours=72),
    ) -> None:
        if publish_margin < timedelta(0) or max_age <= timedelta(0):
            raise ValueError("publish_margin >= 0 y max_age > 0")
        self._store = store
        self._instruments = dict(instruments)
        self.shadow = shadow
        self._margin = publish_margin
        self._max_age = max_age

    def detected_at(self, stored: StoredNews) -> datetime:
        assert stored.classification is not None
        arrival = stored.received_at if stored.received_at is not None else stored.item.published_at + self._margin
        return max(arrival, stored.classification.classified_at)

    def recent(self, as_of: datetime, max_age: timedelta) -> list[StoredNews]:
        """Lo clasificado que pudo detectarse en los ``max_age`` anteriores a ``as_of`` (de más: falta el filtro)."""
        return self._store.classified(since=as_of - max_age - self._margin)

    def events(self, *, as_of: datetime) -> list[MarketEvent]:
        out: list[MarketEvent] = []
        for stored in self.recent(as_of, self._max_age):
            cls = stored.classification
            if cls is None or not cls.valid:
                continue
            detected = self.detected_at(stored)
            if detected > as_of or as_of - detected > self._max_age:
                continue
            if cls.tickers:
                known = tuple(self._instruments[t] for t in dict.fromkeys(cls.tickers) if t in self._instruments)
                if not known:
                    continue
            else:
                known = ()
            level = 0.0 if self.shadow else cls.severity
            mode = "SOMBRA" if self.shadow else "ACTIVO"
            out.append(
                MarketEvent(
                    event_id=f"noticia:{stored.item.provider}:{stored.item.news_id}",
                    detected_at=detected,
                    category=cls.category,
                    instruments=known,
                    impact=level,
                    expected_direction=Direction.FLAT,
                    urgency=level,
                    confidence=cls.confidence,
                    summary=(
                        f"[{mode}] {stored.item.headline} (severidad {cls.severity:.2f}, {cls.direction}, "
                        f"{cls.model_id}/{cls.prompt_version})"
                    ),
                )
            )
        return sorted(out, key=lambda e: (e.detected_at, e.event_id))
