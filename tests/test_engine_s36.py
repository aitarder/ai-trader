"""S36: lo profesional conectado al motor: libro de operaciones, calendario, presupuesto, noticias C29, informes."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.contracts import AssetClass, Direction, Fill, Instrument
from engine import live_pro
from engine.journal import MemoryJournal
from engine.live import LiveConfig, LiveSession
from engine.live_analysis import LiveAnalysis, LiveAnalysisConfig
from engine.live_pro import BriefingRunner, LiveProConfig, StoreNewsSource, build_pro, instrument_map, news_refresher
from engine.runner import EngineConfig
from engine.state import EngineState, load_state
from engine.trade_ledger import TradeLedger
from engine_ai.client import EngineSpendMeter
from events.live.calendar import EntryCheck, EventCalendar, ScheduledEvent, macro_events
from events.live.settings import MacroEventSpec, load_live_settings
from events.news.classifier import ClassificationUnavailableError
from events.news.store import NewsClassification, NewsItem, NewsStore
from portfolio.trade_budget import TradeOutcome
from product_api.notificaciones import messages_from_entries
from risk.trade_limit import DailyEntryLimit
from tests.helpers_engine import stock
from tests.test_engine_live_analysis import SPY, FakeFeed, make_session
from tests.test_engine_runner import AAA, World, avail, day

NOW = datetime(2026, 3, 2, 14, 0, tzinfo=UTC)  # lunes 09:00 en Nueva York


def fill(symbol: str, qty: float, price: float, costs: float = 0.0, at: datetime = NOW) -> Fill:
    return Fill(stock(symbol), at, qty, price, costs)


# ---------------------------------------------------------------------------------------------- libro de operaciones


def test_libro_resultado_neto_de_costes_y_riesgo() -> None:
    ledger = TradeLedger()
    assert ledger.on_fill(fill("AAA", 10, 100.0, 1.0), 0.05) == []
    done = ledger.on_fill(fill("AAA", -10, 110.0, 1.5, NOW + timedelta(days=1)), None)
    assert len(done) == 1
    assert done[0].net_pnl == pytest.approx(100.0 - 2.5)
    assert done[0].risked == pytest.approx(10 * 100.0 * 0.05)
    assert done[0].r_multiple == pytest.approx(97.5 / 50.0)
    assert ledger.closed == done


def test_libro_parciales_promedio_y_cruce_de_cero() -> None:
    ledger = TradeLedger(fallback_stop=0.10)
    ledger.on_fill(fill("AAA", 10, 100.0, 1.0), 0.05)
    ledger.on_fill(fill("AAA", 10, 110.0, 1.0), 0.05)  # precio medio 105
    assert ledger.on_fill(fill("AAA", -10, 115.0, 1.0), None) == []  # cierre parcial: aún abierta
    done = ledger.on_fill(fill("AAA", -15, 95.0, 1.5), None)  # cierra 10 y abre 5 cortos
    assert len(done) == 1
    # realizado: 10×(115−105) + 10×(95−105) = 0; costes: 1+1+1+1 (parte que cierra de 1,5 → 1,0)
    assert done[0].net_pnl == pytest.approx(0.0 - 4.0)
    short = ledger.on_fill(fill("AAA", 5, 90.0, 0.0), None)
    assert len(short) == 1 and short[0].net_pnl == pytest.approx(5 * (95.0 - 90.0) - 0.5)
    assert short[0].risked == pytest.approx(5 * 95.0 * 0.10)  # sin stop conocido: el de reserva


def test_libro_se_guarda_y_se_recupera() -> None:
    ledger = TradeLedger()
    ledger.on_fill(fill("AAA", 10, 100.0, 1.0), 0.05)
    ledger.on_fill(fill("BBB", 5, 50.0, 0.5), 0.05)
    ledger.on_fill(fill("BBB", -5, 55.0, 0.5, NOW + timedelta(hours=1)), None)
    other = TradeLedger()
    other.load_dict(ledger.to_dict())
    assert other.closed == ledger.closed
    done = other.on_fill(fill("AAA", -10, 90.0, 1.0, NOW + timedelta(days=1)), None)
    assert done[0].net_pnl == pytest.approx(-100.0 - 2.0)


# ---------------------------------------------------------------------------------------------- motor: presupuesto


class OutcomeDirector:
    """FakeDirector que además recibe las operaciones cerradas (como ``VotingDirector.update_outcomes``)."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.received: list[list[TradeOutcome]] = []

    def propose(self, *args: Any, **kwargs: Any) -> Any:
        return self.inner.propose(*args, **kwargs)

    def update_outcomes(self, outcomes: Sequence[TradeOutcome]) -> None:
        self.received.append(list(outcomes))


def world_with_round_trip(state_path: Path | None = None) -> World:
    # LONG con la vela 3 y votación en contra con la vela 6 (el falso cierra con FLAT)
    script = {day(i): Direction.LONG for i in range(3, 6)} | {day(i): Direction.SHORT for i in range(6, 9)}
    closes = [100.0] * 4 + [102.0, 104.0, 106.0, 106.0, 106.0, 106.0, 106.0]
    config = EngineConfig(lookback_bars=50, state_path=state_path) if state_path else None
    w = World({AAA: closes}, script, config=config)
    w.engine.director = OutcomeDirector(w.director)
    return w


def test_el_motor_pasa_al_director_las_operaciones_cerradas_netas_de_costes() -> None:
    w = world_with_round_trip()
    w.run()
    director: OutcomeDirector = w.engine.director  # type: ignore[assignment]
    assert w.broker.qty == {}  # se cerró
    assert director.received and len(director.received[-1]) == 1
    outcome = director.received[-1][0]
    buys = [f for f in w.journal.fills if f.quantity > 0]
    sells = [f for f in w.journal.fills if f.quantity < 0]
    net = sum(-f.quantity * f.price for f in w.journal.fills) - sum(f.costs for f in w.journal.fills)
    assert outcome.net_pnl == pytest.approx(net)
    assert outcome.risked == pytest.approx(buys[0].quantity * buys[0].price * 0.05)
    assert sells and outcome.closed_at == sells[-1].filled_at


def test_libro_y_techo_diario_sobreviven_a_un_reinicio(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    w = world_with_round_trip(path)
    w.risk.entry_limit = DailyEntryLimit(5)  # type: ignore[attr-defined]
    w.run()
    w.risk.entry_limit.register(avail(10))  # type: ignore[attr-defined]
    w.engine._save()  # noqa: SLF001
    saved = load_state(path)
    assert saved is not None and len(saved.ledger["closed"]) == 1
    assert saved.entry_limit["count"] == 1 and saved.entry_limit["max_entries"] == 5

    w2 = world_with_round_trip(path)
    w2.risk.entry_limit = DailyEntryLimit(7)  # type: ignore[attr-defined]  # el techo vigente es el de la config
    w2.engine._restore_entry_limit(saved.entry_limit)  # noqa: SLF001
    limit = w2.risk.entry_limit  # type: ignore[attr-defined]
    assert limit.count(avail(10)) == 1 and limit.max_entries == 7
    assert [o.net_pnl for o in w2.engine.ledger.closed] == [o.net_pnl for o in w.engine.ledger.closed]


def test_el_director_recibe_el_libro_al_arrancar(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    w = world_with_round_trip(path)
    w.run()
    director = OutcomeDirector(w.director)

    w2 = world_with_round_trip(path)
    w2.engine.director = director
    w2.engine._push_outcomes()  # noqa: SLF001
    assert len(director.received[-1]) == 1


def test_estado_antiguo_sin_libro_se_lee() -> None:
    old = EngineState(allocated_capital=1_000.0).to_dict()
    old.pop("ledger")
    old.pop("entry_limit")
    state = EngineState.from_dict(old)
    assert state.ledger == {} and state.entry_limit == {}


# ---------------------------------------------------------------------------------------------- motor: calendario


@dataclass
class FakeCalendar:
    blocked: bool = False
    multiplier: float = 1.0
    asked: int = 0

    def entry_check(self, instrument: Instrument, at: datetime) -> EntryCheck:
        self.asked += 1
        return EntryCheck(self.blocked, "FOMC a las 19:00 UTC" if self.blocked else "sin evento cercano")

    def risk_multiplier(self, instrument: Instrument, at: datetime) -> float:
        return self.multiplier


def long_world(calendar: FakeCalendar | None) -> World:
    w = World({AAA: [100.0] * 10}, {day(3): Direction.LONG})
    w.engine.calendar = calendar
    return w


def test_sin_calendario_todo_igual() -> None:
    w = long_world(None)
    w.run()
    assert w.journal.decisions[0].verdict.approved_quantity == 10


def test_calendario_bloquea_la_entrada_con_motivo_en_el_diario() -> None:
    cal = FakeCalendar(blocked=True)
    w = long_world(cal)
    w.run()
    assert w.journal.decisions == [] and w.journal.fills == []
    texts = [n.message for n in w.journal.notes]
    assert any("calendario: no se abre nada nuevo" in t and "FOMC" in t for t in texts)
    assert w.director.calls == []  # ni siquiera se gasta una propuesta (el presupuesto del director no se toca)


def test_calendario_baja_el_riesgo_de_la_entrada() -> None:
    w = long_world(FakeCalendar(multiplier=0.5))
    w.run()
    record = w.journal.decisions[0]
    assert record.verdict.approved_quantity == 5  # 10 × 0,5
    assert "calendario: riesgo x0.50" in record.verdict.proposal.reason
    assert record.verdict.proposal.proposed_fraction == pytest.approx(0.0025)


def test_calendario_no_toca_las_salidas() -> None:
    script = {day(3): Direction.LONG} | {day(i): Direction.SHORT for i in range(5, 10)}
    w = World({AAA: [100.0, 100.0, 100.0, 100.0, 101.0, 102.0, 103.0, 104.0, 104.0, 104.0]}, script)
    cal = FakeCalendar(blocked=False)
    w.engine.calendar = cal
    for now in [avail(i) for i in range(5)]:
        w.engine.step(now)
    assert w.broker.qty  # ya dentro
    cal.blocked, cal.multiplier = True, 0.1  # evento: no se abre nada, pero cerrar sí
    for now in [avail(i) for i in range(5, 10)]:
        w.engine.step(now)
    assert w.broker.qty == {}
    assert any(d.verdict.proposal.direction is Direction.FLAT for d in w.journal.decisions)


def test_calendario_real_de_c29_bloquea_antes_de_un_evento_macro() -> None:
    settings = load_live_settings()
    spec = MacroEventSpec("FOMC", avail(3) + timedelta(hours=1), 1.0)  # una hora después de la decisión
    calendar = EventCalendar(macro_events([spec]), settings.calendar)
    w = World({AAA: [100.0] * 10}, {day(3): Direction.LONG})
    w.engine.calendar = calendar
    w.run()
    assert w.journal.decisions == []
    assert any("no abrir: FOMC" in n.message for n in w.journal.notes)


# ---------------------------------------------------------------------------------------------- noticias C29 → S34


def news_store(*, severity: float = 0.9, tickers: tuple[str, ...] = ("SPY",), received: datetime = NOW) -> NewsStore:
    store = NewsStore()
    item = NewsItem("n1", "finnhub", received - timedelta(minutes=5), "SPY: fuerte caída tras anuncio", "", tickers)
    store.add(item, received)
    store.save_classification(
        NewsClassification(
            "n1",
            "finnhub",
            received + timedelta(minutes=1),
            "reglas",
            "v1",
            "t",
            "{}",
            True,
            tickers,
            "geopolitica",
            severity,
            "negativa",
            False,
            "nueva",
            0.6,
        )
    )
    return store


def test_adaptador_convierte_la_noticia_de_c29_a_la_de_s34() -> None:
    source = StoreNewsSource(news_store(), instrument_map([SPY]), min_importance=0.6, max_age=timedelta(hours=2))
    assert source.important_news(as_of=NOW) == []  # aún no detectada (futuro respecto a as_of)
    items = source.important_news(as_of=NOW + timedelta(minutes=10))
    assert len(items) == 1
    item = items[0]
    assert item.instruments == (SPY,) and item.importance == 0.9 and "caída" in item.summary
    assert item.news_id.startswith("noticia:finnhub:")


def test_noticia_de_todo_el_mercado_solo_dispara_los_simbolos_elegidos() -> None:
    store = news_store(tickers=())
    plain = StoreNewsSource(store, instrument_map([SPY]), min_importance=0.6, max_age=timedelta(hours=2))
    assert plain.important_news(as_of=NOW + timedelta(minutes=10)) == []
    wide = StoreNewsSource(
        store, instrument_map([SPY]), min_importance=0.6, max_age=timedelta(hours=2), market_wide=[SPY]
    )
    assert wide.important_news(as_of=NOW + timedelta(minutes=10))[0].instruments == (SPY,)


def test_el_refresco_consulta_cada_poll_y_un_fallo_no_tumba_nada() -> None:
    calls: list[datetime] = []

    def refresh(now: datetime) -> None:
        calls.append(now)
        raise ConnectionError("sin red")

    source = StoreNewsSource(
        NewsStore(),
        {},
        min_importance=0.6,
        max_age=timedelta(hours=1),
        refresh=refresh,
        refresh_every=timedelta(minutes=5),
    )
    assert source.important_news(as_of=NOW) == []
    source.important_news(as_of=NOW + timedelta(minutes=2))  # aún no toca
    source.important_news(as_of=NOW + timedelta(minutes=6))
    assert calls == [NOW, NOW + timedelta(minutes=6)] and source.errors


class FakeClient:
    provider = "falso"

    def fetch(self, *, since: datetime) -> list[NewsItem]:
        return [NewsItem("x1", "falso", NOW, "SPY cae un 8 % tras un hundimiento", "", ("SPY",))]


class FakeClassifier:
    model_id = "falso"
    prompt_version = "v0"

    def classify(self, item: NewsItem, *, classified_at: datetime) -> NewsClassification:
        return NewsClassification(
            item.news_id,
            item.provider,
            classified_at,
            "falso",
            "v0",
            "t",
            "{}",
            True,
            item.symbols,
            "mercado",
            0.95,
            "negativa",
            False,
            "nueva",
            0.7,
        )


class DownClassifier(FakeClassifier):
    def classify(self, item: NewsItem, *, classified_at: datetime) -> NewsClassification:
        raise ClassificationUnavailableError("sin Claude")


def test_refresco_grabando_y_clasificando_alimenta_el_disparador_noticia(tmp_path: Path) -> None:
    store = NewsStore()
    refresh = news_refresher(store, [FakeClient()], FakeClassifier())
    source = StoreNewsSource(
        store, instrument_map([SPY]), min_importance=0.6, max_age=timedelta(hours=2), refresh=refresh
    )
    journal = MemoryJournal()
    session, _, bars = make_session(tmp_path, FakeFeed(), journal)
    feed = FakeFeed()
    session.analysis = LiveAnalysis(LiveAnalysisConfig(enabled=True, news_min_importance=0.7), feed, source)
    now = bars[-1].available_at + timedelta(minutes=10)
    feed.set(SPY, bars[-1].close, 100)
    triggers = session.analyze(now)
    assert [t.kind for t in triggers] == ["noticia"] and triggers[0].instrument == SPY
    assert any(n.message.startswith("disparador noticia:") for n in journal.notes)


def test_si_claude_no_responde_la_noticia_queda_sin_clasificar() -> None:
    store = NewsStore()
    news_refresher(store, [FakeClient()], DownClassifier())(NOW)
    assert store.count() == 1 and len(store.unclassified()) == 1


def test_un_proveedor_de_noticias_caido_se_apunta_una_vez_por_racha(tmp_path: Path) -> None:
    """Con la clave de Finnhub caducada el bot se quedaba sin sus noticias y no lo decía en ningún sitio."""
    down, broken, journal = [True], [False], MemoryJournal()

    class Finnhub(FakeClient):
        provider = "finnhub"

        def fetch(self, *, since: datetime) -> list[NewsItem]:
            if down[0]:
                raise OSError("HTTP Error 401: Unauthorized")
            return []

    class Classifier(FakeClassifier):
        def classify(self, item: NewsItem, *, classified_at: datetime) -> NewsClassification:
            if broken[0]:
                raise KeyError("sentido")
            return super().classify(item, classified_at=classified_at)

    source = build_pro(
        LiveProConfig(news=True),
        universe=[SPY],
        journal=journal,
        mode="paper",
        state_dir=tmp_path,
        analysis_enabled=True,
        store=NewsStore(),
        news_clients=[Finnhub(), FakeClient()],
        classifier=Classifier(),
    ).news
    assert source is not None

    def after(minutes: int) -> list[str]:
        source.important_news(as_of=NOW + timedelta(minutes=minutes))
        return [n.message for n in journal.notes]

    first = "noticias: finnhub: OSError: HTTP Error 401: Unauthorized"
    broken[0] = True
    assert after(0) == [first, "noticias: clasificar: KeyError: 'sentido'"]
    assert len(after(5)) == len(after(10)) == 2, "la misma racha no se repite en cada pasada"
    broken[0] = False
    assert source.important_news(as_of=NOW + timedelta(minutes=15)), "la del otro proveedor sí se usa"
    down[0] = False
    assert len(after(20)) == 2
    down[0] = True
    assert after(25)[2:] == [first]
    assert messages_from_entries([{"tipo": "note", "at": NOW.isoformat(), "mensaje": first}]) == []  # solo al diario


def test_encender_las_noticias_no_clasifica_los_meses_grabados_en_sombra() -> None:
    """``ibkr_news`` graba miles de titulares sin clasificar. Al encender ``news``, ponerse al día de golpe tenía el
    motor parado (y a Claude cobrando) por noticias que ya no pueden disparar nada."""
    store = NewsStore()
    for hours in range(3, 500):
        old = NOW - timedelta(hours=hours)
        store.add(NewsItem(f"vieja{hours}", "ibkr", old, "SPY misses estimates", symbols=("SPY",)), old)
    recent = NOW - timedelta(minutes=30)
    store.add(NewsItem("reciente", "ibkr", recent, "SPY misses estimates", symbols=("SPY",)), recent)
    assert news_refresher(store, [], FakeClassifier())(NOW) == 1
    assert [n.item.news_id for n in store.classified()] == ["reciente"]
    many = NewsStore()
    for n in range(30):
        many.add(NewsItem(str(n), "ibkr", recent, "x"), recent)
    refresh = news_refresher(many, [], FakeClassifier(), limit=20)
    assert [refresh(NOW), refresh(NOW)] == [20, 10], "lo que no cabe en una pasada queda para la siguiente"


# ---------------------------------------------------------------------------------------------- informes


class FakeLLM:
    def __init__(self, answer: str = "Resumen tranquilo del día.", fail: bool = False) -> None:
        self.answer, self.fail, self.calls = answer, fail, 0

    def complete(self, *, model_id: str, system: str, user: str, max_tokens: int) -> str:
        self.calls += 1
        if self.fail:
            raise ClassificationUnavailableError("caído")
        return self.answer


def runner(
    tmp_path: Path, llm: FakeLLM | None, journal: MemoryJournal, store: NewsStore | None = None
) -> BriefingRunner:
    settings = load_live_settings()
    calendar = EventCalendar([], settings.calendar)
    return BriefingRunner(settings, calendar, (SPY,), tmp_path / "informes", journal, "paper", store=store, llm=llm)


OPEN_AT = datetime(2026, 3, 2, 14, 10, tzinfo=UTC)  # 09:10 en Nueva York (30 min antes de abrir: desde las 09:00)
CLOSE_AT = datetime(2026, 3, 2, 21, 20, tzinfo=UTC)  # 16:20 en Nueva York


def test_informe_de_apertura_en_texto_plano_sin_clave(tmp_path: Path) -> None:
    journal = MemoryJournal()
    r = runner(tmp_path, None, journal, news_store())
    assert r.tick(datetime(2026, 3, 2, 12, 0, tzinfo=UTC)) is None  # demasiado pronto
    assert r.tick(OPEN_AT + timedelta(minutes=10)) == "apertura"
    text = (tmp_path / "informes" / "ultimo_apertura.txt").read_text(encoding="utf-8")
    assert "Informe de apertura" in text and "solo informativo" in text
    assert (tmp_path / "informes" / "2026-03-02_apertura.txt").exists()
    assert any("informe de apertura guardado" in n.message for n in journal.notes)
    assert r.tick(OPEN_AT + timedelta(minutes=15)) is None  # una vez por día y tipo


def test_informe_con_claude_y_sin_lenguaje_de_ordenes(tmp_path: Path) -> None:
    llm = FakeLLM()
    r = runner(tmp_path, llm, MemoryJournal())
    assert r.tick(CLOSE_AT) == "cierre" and llm.calls == 1
    text = (tmp_path / "informes" / "ultimo_cierre.txt").read_text(encoding="utf-8")
    assert text.startswith("Resumen tranquilo del día.") and "Informe de cierre" in text


def test_si_claude_falla_o_da_ordenes_se_guarda_texto_plano(tmp_path: Path) -> None:
    for llm in (FakeLLM(fail=True), FakeLLM("Te recomiendo comprar SPY ya")):
        r = runner(tmp_path / str(id(llm)), llm, MemoryJournal())
        assert r.tick(OPEN_AT) == "apertura"
        text = (tmp_path / str(id(llm)) / "informes" / "ultimo_apertura.txt").read_text(encoding="utf-8")
        assert "comprar" not in text and text.startswith("Informe de apertura")


def test_lo_enviado_sobrevive_a_un_reinicio_y_un_fallo_no_lanza(tmp_path: Path) -> None:
    journal = MemoryJournal()
    runner(tmp_path, None, journal).tick(OPEN_AT)
    again = runner(tmp_path, None, journal)
    assert "apertura" in again.last_sent and again.tick(OPEN_AT + timedelta(minutes=5)) is None

    class Boom(EventCalendar):
        def upcoming(self, as_of: datetime, horizon: timedelta) -> list[ScheduledEvent]:
            raise RuntimeError("calendario roto")

    broken = runner(tmp_path / "otro", None, journal)
    broken.calendar = Boom([], load_live_settings().calendar)
    assert broken.tick(CLOSE_AT) is None
    assert any("informe: error RuntimeError" in n.message for n in journal.notes)


def test_un_informe_que_falla_se_apunta_una_vez_y_se_sigue_intentando(tmp_path: Path) -> None:
    """Cada nota de error es un aviso al móvil: con un fallo fijo salía uno cada 5 minutos durante 3 horas."""

    class Flaky(EventCalendar):
        broken = True

        def upcoming(self, as_of: datetime, horizon: timedelta) -> list[ScheduledEvent]:
            if self.broken:
                raise RuntimeError("calendario roto")
            return []

    journal = MemoryJournal()
    r = runner(tmp_path, None, journal)
    calendar = r.calendar = Flaky([], load_live_settings().calendar)

    def errors() -> int:
        return sum("informe: error" in n.message for n in journal.notes)

    for minutes in range(0, 60, 5):
        assert r.tick(CLOSE_AT + timedelta(minutes=minutes)) is None
    assert errors() == 1
    calendar.broken = False
    assert r.tick(CLOSE_AT + timedelta(hours=1)) == "cierre", "en cuanto se puede, el informe sale"
    calendar.broken = True
    assert r.tick(CLOSE_AT + timedelta(days=1)) is None and errors() == 2, "otro día se vuelve a apuntar"


def test_la_sesion_lanza_el_informe_desde_el_bucle(tmp_path: Path) -> None:
    journal = MemoryJournal()
    session, _, _ = make_session(tmp_path, None, journal)
    assert session.report(OPEN_AT) is None  # sin informes montados
    session.briefing = runner(tmp_path, None, journal)
    assert session.report(OPEN_AT) == "apertura"
    assert isinstance(session, LiveSession)


# ---------------------------------------------------------------------------------------------- montaje y config


def test_live_pro_apagado_por_defecto_y_validacion() -> None:
    assert (
        not LiveProConfig().any
        and not LiveConfig.from_dict({"universe": [{"symbol": "SPY", "asset_class": "etf"}]}).pro.any
    )
    cfg = LiveProConfig.from_dict({"calendar": True, "market_wide_symbols": ["SPY"]})
    assert cfg.calendar and not cfg.news and cfg.market_wide_symbols == ("SPY",)
    with pytest.raises(ValueError):
        LiveProConfig.from_dict({"calendar": "si"})
    with pytest.raises(ValueError):
        LiveProConfig.from_dict({"market_wide_symbols": "SPY"})


def test_el_mapa_de_simbolos_no_incluye_cripto() -> None:
    btc = Instrument("BTC/USD", AssetClass.CRYPTO, "USD")
    assert instrument_map([SPY, btc]) == {"SPY": SPY}


def test_con_clave_de_claude_pero_sin_su_paquete_el_motor_arranca(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Claude solo explica: que falte el paquete ``anthropic`` no puede impedir que el motor opere."""

    def missing(**_: object) -> None:
        raise ClassificationUnavailableError("falta el paquete 'anthropic'")

    monkeypatch.setattr("engine.live_pro.make_anthropic_llm", missing)
    parts = build_pro(
        LiveProConfig(news=True, briefings=True),
        universe=[SPY],
        journal=MemoryJournal(),
        mode="paper",
        state_dir=tmp_path,
        analysis_enabled=True,
        store=NewsStore(),
        news_clients=[FakeClient()],
    )
    assert parts.news is not None and parts.briefing is not None and parts.briefing.llm is None
    assert "falta el paquete 'anthropic'" in capsys.readouterr().err
    parts.news.important_news(as_of=NOW)
    assert parts.news.errors == [], "las noticias se clasifican con reglas"


def test_el_motor_pide_a_claude_con_el_limite_mensual(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[object] = []
    monkeypatch.setattr("engine.live_pro.make_anthropic_llm", lambda meter: seen.append(meter))
    live_pro._claude()
    assert isinstance(seen[0], EngineSpendMeter)
    monkeypatch.setattr("engine_ai.client.load_config", lambda _: {"monthly_budget_usd": "mucho"})
    assert live_pro._claude() is None and len(seen) == 1  # sin saber el límite no se gasta, y el motor sigue
    assert capsys.readouterr().err


def test_build_pro_monta_lo_pedido_con_objetos_falsos(tmp_path: Path) -> None:
    journal = MemoryJournal()
    nothing = build_pro(
        LiveProConfig(), universe=[SPY], journal=journal, mode="paper", state_dir=tmp_path, analysis_enabled=True
    )
    assert nothing.calendar is None and nothing.news is None and nothing.briefing is None
    parts = build_pro(
        LiveProConfig(calendar=True, news=True, briefings=True, market_wide_symbols=("SPY",)),
        universe=[SPY, Instrument("BTC/USD", AssetClass.CRYPTO, "USD")],
        journal=journal,
        mode="paper",
        state_dir=tmp_path,
        analysis_enabled=True,
        store=NewsStore(),
        news_clients=[FakeClient()],
        classifier=FakeClassifier(),
        earnings=lambda start, end: [],
        llm=FakeLLM(),
    )
    assert parts.calendar is not None and parts.news is not None and parts.briefing is not None
    assert parts.briefing.out_dir == tmp_path / "informes"
    # sin análisis en directo las noticias no se montan (solo tienen sentido como disparador de S34)
    off = build_pro(
        LiveProConfig(news=True),
        universe=[SPY],
        journal=journal,
        mode="paper",
        state_dir=None,
        analysis_enabled=False,
        store=NewsStore(),
    )
    assert off.news is None


def test_el_bucle_lanza_los_informes_aunque_los_mercados_esten_cerrados(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import engine.live as live
    from tests.test_engine_live import live_config

    @dataclass
    class StubBroker:
        def disconnect(self) -> None:
            pass

    @dataclass
    class StubSession:
        broker: StubBroker
        reports: list[datetime]

        def has_commands(self) -> bool:
            return False

        def run_once(self, now: datetime) -> object:
            raise RuntimeError("sin IBKR en el test")

        def report(self, now: datetime) -> str | None:
            self.reports.append(now)
            return "apertura"

    stub = StubSession(StubBroker(), [])
    clock_now = [datetime(2024, 3, 4, 12, 0, tzinfo=UTC)]  # cerrado: el informe de apertura sale antes de abrir

    def sleep(seconds: float) -> None:
        clock_now[0] += timedelta(seconds=seconds)

    monkeypatch.setattr(live, "build_session", lambda **kw: stub)
    monkeypatch.setattr(live, "_load_actions", lambda *a: None)
    monkeypatch.setattr(live, "auto_retrain", lambda *a: None)
    monkeypatch.setattr(
        EngineConfig, "from_config", classmethod(lambda cls: EngineConfig(journal_path=tmp_path / "j.jsonl"))
    )
    monkeypatch.setattr(live.LiveConfig, "from_config", classmethod(lambda cls: live_config(tmp_path)))
    assert live.main(["--bucle", "--pasos", "2"], clock=lambda: clock_now[0], sleep=sleep, client_factory=object) == 0
    assert stub.reports and stub.reports[0] == datetime(2024, 3, 4, 12, 0, tzinfo=UTC)
