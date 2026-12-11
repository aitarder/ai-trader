"""Lo profesional conectado al motor en vivo (bloque S36): noticias de C29, calendario e informes.

Piezas (todas opcionales y APAGADAS por defecto: ``live_pro`` en ``config/live.yaml``; apagadas el motor es el de S34):

- ``StoreNewsSource``: adaptador entre las noticias importantes de C29 (``events.live.important``, leen el
  ``NewsStore``) y el ``ImportantNewsSource`` de S34 (``engine.live_analysis``), cuyas firmas no coinciden. Si se le da
  un ``refresh``, consulta al proveedor (Finnhub) y clasifica cada ``refresh_every``, y nunca lanza.
  Una noticia de todo el mercado (sin tickers) solo dispara los activos de ``market_wide`` (por defecto ninguno, para
  no pedir cien decisiones a la vez).
- ``EventCalendar`` de C29 (macro a mano + resultados de Finnhub si hay clave): lo usa el motor (``Engine(calendar=)``)
  para no abrir cerca de un evento y bajar el riesgo ese día. No toca las salidas.
- ``BriefingRunner``: informe antes de la apertura y tras el cierre (``events.live.briefing``). Con clave de Claude lo
  explica Claude; sin clave, o si falla, texto plano. Solo explica. Se guarda en ``<estado>/informes/`` (un ``.txt``
  por día y tipo, ``ultimo_apertura.txt`` / ``ultimo_cierre.txt`` y ``informes.json`` con lo ya enviado) y se apunta en
  el diario, que es lo que lee la app.

Sin cripto (decisión #34): los activos cripto no entran en el mapa de símbolos.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.contracts import AssetClass, Instrument
from engine.journal import EngineJournal, Note
from engine.live_analysis import ImportantNews
from events.live.briefing import BriefingData, build_briefing, due_report, generate_briefing
from events.live.calendar import EventCalendar, FinnhubEarningsCalendar, ScheduledEvent, macro_events
from events.live.important import important_news
from events.live.rules import FallbackClassifier, RuleClassifier
from events.live.settings import LiveSettings, load_live_settings
from events.news.classifier import HaikuClassifier, LLMClient, NewsClassifier, classify_pending, make_anthropic_llm
from events.news.client import NewsClient, record_news
from events.news.store import NewsStore


@dataclass(frozen=True, slots=True)
class LiveProConfig:
    """Sección ``live_pro`` de ``config/live.example.yaml``."""

    calendar: bool = False
    news: bool = False  # solo tiene efecto con ``live_analysis.enabled: true``
    briefings: bool = False
    market_wide_symbols: tuple[str, ...] = ()  # activos que dispara una noticia de todo el mercado (p. ej. SPY)

    @property
    def any(self) -> bool:
        return self.calendar or self.news or self.briefings

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> LiveProConfig:
        if not data:
            return cls()
        flags: dict[str, bool] = {}
        for name in ("calendar", "news", "briefings"):
            value = data.get(name, False)
            if not isinstance(value, bool):
                raise ValueError(f"live_pro: {name} debe ser true o false, recibido {value!r}")
            flags[name] = value
        wide = data.get("market_wide_symbols") or []
        if not isinstance(wide, list):
            raise ValueError("live_pro: market_wide_symbols debe ser una lista de símbolos")
        return cls(market_wide_symbols=tuple(str(s) for s in wide), **flags)


def instrument_map(universe: Sequence[Instrument]) -> dict[str, Instrument]:
    """Símbolo → activo, sin cripto (decisión #34)."""
    return {i.symbol: i for i in universe if i.asset_class is not AssetClass.CRYPTO}


# ---------------------------------------------------------------------------------------------------- noticias


class StoreNewsSource:
    """Cumple ``engine.live_analysis.ImportantNewsSource`` leyendo las noticias importantes de C29."""

    def __init__(
        self,
        store: NewsStore,
        instruments: Mapping[str, Instrument],
        *,
        min_importance: float,
        max_age: timedelta,
        market_wide: Sequence[Instrument] = (),
        refresh: Callable[[datetime], object] | None = None,
        refresh_every: timedelta = timedelta(minutes=5),
    ) -> None:
        self._store = store
        self._instruments = dict(instruments)
        self._min = min_importance
        self._max_age = max_age
        self._wide = tuple(market_wide)
        self._refresh = refresh
        self._every = refresh_every
        self._last_refresh: datetime | None = None
        self.errors: list[str] = []

    def important_news(self, *, as_of: datetime) -> list[ImportantNews]:
        self._maybe_refresh(as_of)
        out: list[ImportantNews] = []
        for item in important_news(
            self._store, self._instruments, as_of=as_of, min_importance=self._min, max_age=self._max_age
        ):
            targets = tuple(a.instrument for a in item.assets) or self._wide
            if not targets:
                continue
            out.append(
                ImportantNews(
                    news_id=item.event_id,
                    detected_at=item.detected_at,
                    instruments=targets,
                    importance=item.importance,
                    summary=f"[{item.category}] {item.headline}",
                )
            )
        return out

    def _maybe_refresh(self, now: datetime) -> None:
        if self._refresh is None:
            return
        if self._last_refresh is not None and now - self._last_refresh < self._every:
            return
        self._last_refresh = now
        try:
            self._refresh(now)
        except Exception as exc:  # noqa: BLE001 - un proveedor caído no debe tumbar el análisis en directo
            self.errors.append(f"{type(exc).__name__}: {exc}")
            del self.errors[:-20]


def news_refresher(
    store: NewsStore, clients: Sequence[NewsClient], classifier: NewsClassifier
) -> Callable[[datetime], int]:
    """Pasada de consulta: graba lo nuevo de cada proveedor (los que fallan se saltan) y clasifica lo pendiente."""

    def refresh(now: datetime) -> int:
        for client in clients:
            try:
                record_news(client, store, now=now)
            except Exception:  # noqa: BLE001 - se sigue con los demás proveedores
                continue
        return classify_pending(store, classifier, clock=lambda: now)

    return refresh


# ---------------------------------------------------------------------------------------------------- informes


@dataclass(slots=True)
class BriefingRunner:
    """Lanza el informe de apertura y el de cierre desde el bucle en vivo (una vez por día y tipo)."""

    settings: LiveSettings
    calendar: EventCalendar
    universe: Sequence[Instrument]
    out_dir: Path
    journal: EngineJournal
    mode: str
    store: NewsStore | None = None
    llm: LLMClient | None = None
    last_sent: dict[str, datetime] = field(default_factory=dict)

    def __post_init__(self) -> None:
        index = self.out_dir / "informes.json"
        if index.exists():
            try:
                raw = json.loads(index.read_text(encoding="utf-8"))
                self.last_sent = {str(k): datetime.fromisoformat(str(v)) for k, v in raw.get("last_sent", {}).items()}
            except (ValueError, OSError):
                self.last_sent = {}  # índice ilegible: como mucho se repite un informe

    def tick(self, now: datetime) -> str | None:
        """Si toca informe, lo genera, lo guarda y lo apunta en el diario. Devuelve su tipo, o ``None``. Nunca lanza."""
        try:
            kind = due_report(now, self.last_sent, self.settings.briefing)
            if kind is None:
                return None
            text = generate_briefing(self._data(kind, now), self.llm, self.settings.briefing)
            self._save(kind, now, text)
            return kind
        except Exception as exc:  # noqa: BLE001 - un informe nunca debe parar el motor
            self.journal.record_note(Note(now, f"informe: error {type(exc).__name__}: {exc}"), self.mode)
            return None

    def _data(self, kind: str, now: datetime) -> BriefingData:
        s = self.settings
        news = (
            important_news(
                self.store,
                instrument_map(self.universe),
                as_of=now,
                min_importance=s.important_min_importance,
                max_age=timedelta(hours=24),
            )
            if self.store is not None
            else []
        )
        upcoming: list[ScheduledEvent] = self.calendar.upcoming(now, timedelta(days=1))
        multiplier = min((self.calendar.risk_multiplier(i, now) for i in self.universe), default=1.0)
        blocked = any(self.calendar.entry_check(i, now).blocked for i in self.universe)
        return build_briefing(
            kind, now, news, upcoming, risk_multiplier=multiplier, blocked_now=blocked, settings=s.briefing
        )

    def _save(self, kind: str, now: datetime, text: str) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        day = now.astimezone(UTC).date().isoformat()
        for name in (f"{day}_{kind}.txt", f"ultimo_{kind}.txt"):
            _atomic_write(self.out_dir / name, text + "\n")
        self.last_sent[kind] = now
        _atomic_write(
            self.out_dir / "informes.json",
            json.dumps({"last_sent": {k: v.isoformat() for k, v in self.last_sent.items()}}, indent=2),
        )
        self.journal.record_note(
            Note(now, f"informe de {kind} guardado en {self.out_dir / f'{day}_{kind}.txt'}"), self.mode
        )


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------------------------------------------- montaje


@dataclass(slots=True)
class ProParts:
    calendar: EventCalendar | None = None
    news: StoreNewsSource | None = None
    briefing: BriefingRunner | None = None


def build_pro(
    config: LiveProConfig,
    *,
    universe: Sequence[Instrument],
    journal: EngineJournal,
    mode: str,
    state_dir: Path | None,
    analysis_enabled: bool,
    settings: LiveSettings | None = None,
    store: NewsStore | None = None,
    news_clients: Sequence[NewsClient] | None = None,
    classifier: NewsClassifier | None = None,
    earnings: Callable[..., Sequence[ScheduledEvent]] | None = None,
    llm: LLMClient | None = None,
) -> ProParts:
    """Monta las piezas pedidas en ``config``. Los parámetros opcionales son para tests (objetos falsos, sin red)."""
    parts = ProParts()
    if not config.any:
        return parts
    settings = settings or load_live_settings()
    instruments = instrument_map(universe)
    if config.calendar or config.briefings:
        parts.calendar = EventCalendar(
            macro_events(settings.calendar.macro_events),
            settings.calendar,
            earnings=earnings if earnings is not None else _finnhub_earnings(universe),
        )
    wants_news = config.news and analysis_enabled
    if wants_news or config.briefings:
        store = store if store is not None else _open_store()
    if wants_news and store is not None:
        refresh = None
        clients = news_clients if news_clients is not None else _finnhub_clients(instruments)
        if clients:
            refresh = news_refresher(store, clients, classifier or _classifier(settings, llm))
        parts.news = StoreNewsSource(
            store,
            instruments,
            min_importance=settings.important_min_importance,
            max_age=settings.important_max_age,
            market_wide=[instruments[s] for s in config.market_wide_symbols if s in instruments],
            refresh=refresh,
            refresh_every=settings.poll,
        )
    if config.briefings and parts.calendar is not None and state_dir is not None:
        parts.briefing = BriefingRunner(
            settings,
            parts.calendar,
            tuple(universe),
            state_dir / "informes",
            journal,
            mode,
            store=store,
            llm=llm if llm is not None else make_anthropic_llm(),
        )
    return parts


def _open_store() -> NewsStore:  # pragma: no cover - ruta real del archivo
    from events.news.settings import load_news_settings

    return NewsStore(load_news_settings().store_path)


def _finnhub_clients(instruments: Mapping[str, Instrument]) -> list[NewsClient]:  # pragma: no cover - red real
    from events.news.client import FinnhubNewsClient

    symbols = [s for s, i in instruments.items() if i.asset_class is AssetClass.STOCK]
    return [FinnhubNewsClient(symbols)] if symbols and os.environ.get("FINNHUB_API_KEY") else []


def _finnhub_earnings(universe: Sequence[Instrument]) -> Callable[..., Sequence[ScheduledEvent]] | None:
    """Resultados de empresas con clave de Finnhub (``FINNHUB_API_KEY``); sin clave, solo el calendario macro."""
    if not os.environ.get("FINNHUB_API_KEY", "").strip():
        return None
    from events.earnings import FinnhubClient  # pragma: no cover - red real

    symbols = [i.symbol for i in universe if i.asset_class is AssetClass.STOCK]  # pragma: no cover
    return FinnhubEarningsCalendar(FinnhubClient.from_env(), symbols) if symbols else None  # pragma: no cover


def _classifier(settings: LiveSettings, llm: LLMClient | None) -> NewsClassifier:
    rules = RuleClassifier(confidence=settings.rules_confidence)
    client = llm if llm is not None else make_anthropic_llm()
    if client is None:
        return rules
    return FallbackClassifier(HaikuClassifier(client, model_id=settings.briefing.model_id), rules)
