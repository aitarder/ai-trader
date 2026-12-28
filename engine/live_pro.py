"""Lo profesional conectado al motor en vivo (bloque S36): noticias de C29, calendario e informes.

Piezas (todas opcionales y APAGADAS por defecto: ``live_pro`` en ``config/live.yaml``; apagadas el motor es el de S34):

- ``StoreNewsSource``: adaptador entre las noticias importantes de C29 (``events.live.important``, leen el
  ``NewsStore``) y el ``ImportantNewsSource`` de S34 (``engine.live_analysis``), cuyas firmas no coinciden. Si se le da
  un ``refresh``, consulta al proveedor (Finnhub) y clasifica cada ``refresh_every``, y nunca lanza.
  Una noticia de todo el mercado (sin tickers) solo dispara los activos de ``market_wide`` (por defecto ninguno, para
  no pedir cien decisiones a la vez).
- ``EventCalendar`` de C29 (macro a mano + resultados de Finnhub si hay clave): lo usa el motor (``Engine(calendar=)``)
  para no abrir cerca de un evento y bajar el riesgo ese día. No toca las salidas.
- ``NewsRecorder`` (``ibkr_news``): graba en el ``NewsStore`` los titulares GRATIS de IBKR (BRFUPDN, BRFG, DJNL) por
  la conexión que ya tiene el motor, cada ``every`` y unos pocos símbolos por pasada. Modo sombra: solo graba, no
  clasifica ni decide nada; sirve para tener 4-8 semanas de datos y validar si las noticias anticipan algo
  (``docs/propuestas/noticias_ibkr.md``). Con ``news: true`` y el análisis en directo, IBKR es además un proveedor
  más junto a Finnhub. Nunca lanza.
- ``BriefingRunner``: informe antes de la apertura y tras el cierre (``events.live.briefing``). Con clave de Claude lo
  explica Claude; sin clave, o si falla, texto plano. Solo explica. Se guarda en ``<estado>/informes/`` (un ``.txt``
  por día y tipo, ``ultimo_apertura.txt`` / ``ultimo_cierre.txt`` y ``informes.json`` con lo ya enviado) y se apunta en
  el diario, que es lo que lee la app.

Sin cripto (decisión #34): los activos cripto no entran en el mapa de símbolos.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from core.contracts import AssetClass, Instrument
from core.files import write_text
from engine.journal import EngineJournal, Note
from engine.live_analysis import ImportantNews
from engine_ai.client import EngineSpendMeter, LabConfig
from events.live.briefing import BriefingData, build_briefing, due_report, generate_briefing
from events.live.calendar import EventCalendar, FinnhubEarningsCalendar, ScheduledEvent, macro_events
from events.live.important import important_news
from events.live.rules import FallbackClassifier, RuleClassifier
from events.live.settings import LiveSettings, load_live_settings
from events.news.classifier import (
    ClassificationUnavailableError,
    HaikuClassifier,
    LLMClient,
    NewsClassifier,
    classify_pending,
    make_anthropic_llm,
)
from events.news.client import IbkrHeadline, IbkrNewsClient, NewsClient, record_news
from events.news.store import NewsStore
from execution.ibkr_client import instrument_to_contract

CLASSIFY_PER_PASS = 100  # noticias que se clasifican como mucho en cada consulta (con Claude, 1-2 s cada una)


@dataclass(frozen=True, slots=True)
class LiveProConfig:
    """Sección ``live_pro`` de ``config/live.example.yaml``."""

    calendar: bool = False
    news: bool = False  # solo tiene efecto con ``live_analysis.enabled: true``
    briefings: bool = False
    ibkr_news: bool = False  # grabar titulares gratis de IBKR (sombra: no deciden nada)
    market_wide_symbols: tuple[str, ...] = ()  # activos que dispara una noticia de todo el mercado (p. ej. SPY)

    @property
    def any(self) -> bool:
        return self.calendar or self.news or self.briefings or self.ibkr_news

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> LiveProConfig:
        if not data:
            return cls()
        flags: dict[str, bool] = {}
        for name in ("calendar", "news", "briefings", "ibkr_news"):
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
    store: NewsStore,
    clients: Sequence[NewsClient],
    classifier: NewsClassifier,
    *,
    max_age: timedelta = timedelta(hours=2),
    limit: int = CLASSIFY_PER_PASS,
    journal: EngineJournal | None = None,
    mode: str = "",
) -> Callable[[datetime], int]:
    """Pasada de consulta: graba lo nuevo de cada proveedor y clasifica lo pendiente.

    Lo que falla (un proveedor, la clasificación) no lanza y se apunta en ``journal``, una nota por racha: con una clave
    caducada el bot se quedaba sin sus noticias y no lo decía en ningún sitio.
    Solo se clasifica lo llegado en los últimos ``max_age`` (lo anterior ya no puede disparar nada) y como mucho
    ``limit`` por pasada: tras semanas grabando en sombra hay miles de titulares sin clasificar, y ponerse al día con
    Claude de golpe tenía el motor parado y gastaba el saldo."""

    recorder = NewsRecorder(store, clients, every=timedelta(0), journal=journal, mode=mode)  # el ritmo, quien llama

    def refresh(now: datetime) -> int:
        recorder.tick(now)
        try:
            done = classify_pending(store, classifier, clock=lambda: now, limit=limit, since=now - max_age)
        except Exception as exc:  # noqa: BLE001 - sin noticias nuevas, pero el análisis en directo sigue
            recorder.failed(now, "clasificar", exc)
            return 0
        recorder.worked("clasificar")
        return done

    return refresh


class NewsRecorder:
    """Graba noticias en el almacén cada ``every`` (sin clasificar). ``tick`` nunca lanza; los fallos se apuntan."""

    def __init__(
        self,
        store: NewsStore,
        clients: Sequence[NewsClient],
        *,
        every: timedelta = timedelta(minutes=5),
        journal: EngineJournal | None = None,
        mode: str = "",
    ) -> None:
        self._store = store
        self._clients = tuple(clients)
        self._every = every
        self._journal = journal
        self._mode = mode
        self._last: datetime | None = None
        self._failing: set[str] = set()  # lo que falló en su última pasada (ya apuntado en el diario)
        self.recorded = 0
        self.errors: list[str] = []

    def tick(self, now: datetime) -> int | None:
        """Si toca, pide a cada proveedor y graba lo nuevo. Devuelve cuántas eran nuevas, o ``None`` si no tocaba."""
        if self._last is not None and now - self._last < self._every:
            return None
        self._last = now
        new = 0
        for client in self._clients:
            provider = str(getattr(client, "provider", type(client).__name__))
            try:
                new += record_news(client, self._store, now=now)
            except Exception as exc:  # noqa: BLE001 - un proveedor caído no para el motor
                self.failed(now, provider, exc)
            else:
                self.worked(provider)
        self.recorded += new
        return new

    def worked(self, what: str) -> None:
        self._failing.discard(what)

    def failed(self, now: datetime, what: str, exc: Exception) -> None:
        # Una nota por racha de fallos, no por texto: el error de IBKR nombra los símbolos de cada pasada y, con el
        # Gateway caído, cada 5 min salía una nota distinta (y un aviso «error» al móvil).
        first = what not in self._failing
        self._failing.add(what)
        text = f"{what}: {type(exc).__name__}: {exc}"
        self.errors.append(text)
        del self.errors[:-20]
        if first and self._journal is not None:
            self._journal.record_note(Note(now, f"noticias: {text}"), self._mode)


class ClientNewsApi:
    """``events.news.client.IbkrNewsApi`` sobre el cliente IBKR del motor (``news_providers``, ``historical_news``)."""

    def __init__(self, client: Any, instruments: Mapping[str, Instrument]) -> None:
        self._client = client
        self._instruments = dict(instruments)

    @staticmethod
    def supported(client: Any) -> bool:
        return all(hasattr(client, name) for name in ("news_providers", "historical_news"))

    def ready(self) -> bool:
        """¿Hay conexión? El motor solo conecta al dar un paso: tras el reinicio del Gateway no hay hasta la sesión."""
        connected = getattr(self._client, "is_connected", None)
        return bool(connected()) if callable(connected) else True

    def providers(self) -> Sequence[str]:
        return [str(code) for code in self._client.news_providers()]

    def headlines(self, symbol: str, provider_codes: Sequence[str], count: int) -> Sequence[IbkrHeadline]:
        instrument = self._instruments[symbol]  # solo acciones: la divisa del contrato es la del activo
        contract = instrument_to_contract(instrument, base_currency=instrument.currency.upper(), crypto_exchange="")
        rows = self._client.historical_news(contract, provider_codes, count)
        return [IbkrHeadline(time, provider, article_id, text) for time, provider, article_id, text in rows]


def ibkr_news_client(
    client: Any, instruments: Mapping[str, Instrument], connect: Callable[[], None] | None = None
) -> IbkrNewsClient | None:
    """Lector de noticias de IBKR sobre la conexión del motor; ``None`` si el cliente no sabe pedir noticias."""
    if client is None or not ClientNewsApi.supported(client):
        return None
    symbols = [s for s, i in instruments.items() if i.asset_class is AssetClass.STOCK]
    if not symbols:
        return None
    return IbkrNewsClient(ClientNewsApi(client, instruments), symbols, connect=connect)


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
    _noted: set[str] = field(default_factory=set, init=False)  # informes que fallaron hoy y ya están en el diario

    def __post_init__(self) -> None:
        index = self.out_dir / "informes.json"
        if index.exists():
            try:
                raw = json.loads(index.read_text(encoding="utf-8"))
                self.last_sent = {str(k): datetime.fromisoformat(str(v)) for k, v in raw.get("last_sent", {}).items()}
            except (ValueError, OSError, AttributeError):
                self.last_sent = {}  # índice ilegible: como mucho se repite un informe

    def tick(self, now: datetime) -> str | None:
        """Si toca informe, lo genera, lo guarda y lo apunta en el diario. Devuelve su tipo, o ``None``. Nunca lanza.

        Si falla se reintenta en cada vuelta mientras toque (hasta 3 h), pero solo se apunta la primera vez del día:
        cada nota es un aviso de error al móvil."""
        kind: str | None = None
        try:
            kind = due_report(now, self.last_sent, self.settings.briefing)
            if kind is None:
                return None
            text = generate_briefing(self._data(kind, now), self.llm, self.settings.briefing)
            self._save(kind, now, text)
            return kind
        except Exception as exc:  # noqa: BLE001 - un informe nunca debe parar el motor
            key = f"{now.astimezone(UTC).date()} {kind}"
            if key not in self._noted:
                self._noted = {key}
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
            write_text(self.out_dir / name, text + "\n")
        self.last_sent[kind] = now
        write_text(
            self.out_dir / "informes.json",
            json.dumps({"last_sent": {k: v.isoformat() for k, v in self.last_sent.items()}}, indent=2),
        )
        self.journal.record_note(
            Note(now, f"informe de {kind} guardado en {self.out_dir / f'{day}_{kind}.txt'}"), self.mode
        )


# ---------------------------------------------------------------------------------------------------- montaje


@dataclass(slots=True)
class ProParts:
    calendar: EventCalendar | None = None
    news: StoreNewsSource | None = None
    briefing: BriefingRunner | None = None
    recorder: NewsRecorder | None = None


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
    ibkr_client: Any | None = None,
    ibkr_connect: Callable[[], None] | None = None,
) -> ProParts:
    """Monta las piezas pedidas en ``config``. Los parámetros opcionales son para tests (objetos falsos, sin red).

    ``ibkr_client``: el cliente IBKR del motor; con ``ibkr_news`` se leen sus noticias por esa misma conexión.
    ``ibkr_connect``: la abre si no la hay (con los mercados cerrados el motor no da pasos y nadie conecta)."""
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
    ibkr = ibkr_news_client(ibkr_client, instruments, ibkr_connect) if config.ibkr_news else None
    if wants_news or config.briefings or ibkr is not None:
        store = store if store is not None else _open_store()
    if ibkr is not None and store is not None and not wants_news:
        parts.recorder = NewsRecorder(store, [ibkr], every=settings.poll, journal=journal, mode=mode)
    if wants_news and store is not None:
        refresh = None
        clients = list(news_clients if news_clients is not None else _finnhub_clients(instruments))
        if ibkr is not None:
            clients.append(ibkr)
        if clients:
            refresh = news_refresher(
                store,
                clients,
                classifier or _classifier(settings, llm),
                max_age=settings.important_max_age,
                journal=journal,
                mode=mode,
            )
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
            llm=llm if llm is not None else _claude(),
        )
    return parts


def _claude() -> LLMClient | None:
    """Cliente de Claude, o ``None`` sin clave o si falta el paquete: se sigue con reglas y texto plano, no se para.

    Lo que gasta cuenta en el límite mensual de ``config/engine_ai``, junto con lo de la app. Si esa config no vale, no
    se sabe cuál es el límite: no se gasta."""
    try:
        return make_anthropic_llm(meter=EngineSpendMeter(LabConfig.from_config()))
    except (ClassificationUnavailableError, ValueError, TypeError, OSError) as exc:
        print(f"Claude no está disponible ({exc}): noticias con reglas e informes en texto plano.", file=sys.stderr)
        return None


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
    client = llm if llm is not None else _claude()
    if client is None:
        return rules
    return FallbackClassifier(HaikuClassifier(client, model_id=settings.briefing.model_id), rules)
