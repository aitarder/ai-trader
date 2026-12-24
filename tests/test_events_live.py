"""Tests del bloque C29 (events/live): reglas, noticia importante, consulta, calendario e informes. Sin red."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

import pytest

from core.contracts import AssetClass, Direction, Instrument
from core.interfaces import EventSource
from events.earnings import CalendarUnavailable
from events.live import (
    CLOSE,
    OPEN,
    BriefingData,
    CalendarEventSource,
    EventCalendar,
    FallbackClassifier,
    FinnhubEarningsCalendar,
    ImportantNewsSource,
    RuleClassifier,
    build_briefing,
    due_report,
    generate_briefing,
    important_news,
    load_live_settings,
    macro_events,
    poll_once,
    render_plain,
    run_polling,
)
from events.live.calendar import NY
from events.news import (
    ClassificationUnavailableError,
    FinnhubNewsClient,
    NewsClassification,
    NewsItem,
    NewsStore,
    classify_pending,
)

T0 = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)  # lunes
AAPL = Instrument("AAPL", AssetClass.STOCK, exchange="NASDAQ")
BTC = Instrument("BTC-USD", AssetClass.CRYPTO)
UNIVERSE = {"AAPL": AAPL, "BTC-USD": BTC}
SETTINGS = load_live_settings()


def news(news_id: str, headline: str, symbols: tuple[str, ...] = ("AAPL",), published: datetime = T0) -> NewsItem:
    return NewsItem(news_id, "fake", published, headline, "", symbols)


class FakeClient:
    def __init__(self, items: Sequence[NewsItem]) -> None:
        self.items = list(items)

    def fetch(self, *, since: datetime) -> list[NewsItem]:
        return list(self.items)


class BrokenClient:
    def fetch(self, *, since: datetime) -> list[NewsItem]:
        raise OSError("sin red")


def classified_store(items: Sequence[NewsItem], received: datetime = T0) -> NewsStore:
    store = NewsStore()
    for it in items:
        store.add(it, received)
    classify_pending(store, RuleClassifier(), clock=lambda: received)
    return store


# --- reglas -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("headline", "direction", "minimum"),
    [
        ("Apple beats estimates and raises full-year guidance", "positiva", 0.7),
        ("Apple misses estimates, cuts guidance", "negativa", 0.7),
        ("Apple faces antitrust lawsuit", "negativa", 0.6),
        ("Apple files for bankruptcy protection", "negativa", 0.9),
    ],
)
def test_reglas_sentido_e_importancia(headline: str, direction: str, minimum: float) -> None:
    c = RuleClassifier().classify(news("1", headline), classified_at=T0)
    assert c.direction == direction and c.severity >= minimum and c.valid and c.tickers == ("AAPL",)


def test_reglas_sin_coincidencia_es_neutral_y_determinista() -> None:
    item = news("1", "Apple opens a new cafeteria")
    a, b = RuleClassifier().classify(item, classified_at=T0), RuleClassifier().classify(item, classified_at=T0)
    assert a == b and a.severity == 0.0 and a.direction == "neutra" and a.confidence == 0.0


def test_fallback_usa_reglas_si_claude_no_responde() -> None:
    class Down:
        model_id, prompt_version = "haiku", "x"

        def classify(self, item: NewsItem, *, classified_at: datetime):  # type: ignore[no-untyped-def]
            raise ClassificationUnavailableError("sin saldo")

    c = FallbackClassifier(Down(), RuleClassifier()).classify(news("1", "Apple misses estimates"), classified_at=T0)
    assert c.model_id == "reglas" and c.direction == "negativa"


# --- noticia importante -----------------------------------------------------------------------------------------


class HangingClaude:
    """Clasificador que agota el tiempo en cada noticia (cuenta las esperas)."""

    model_id, prompt_version = "claude", "v"

    def __init__(self) -> None:
        self.waits = 0

    def classify(self, item: NewsItem, *, classified_at: datetime) -> NewsClassification:
        self.waits += 1
        raise ClassificationUnavailableError("tiempo agotado")


def test_con_claude_caido_solo_se_espera_una_vez_por_pasada() -> None:
    """Antes se agotaba el tiempo en cada noticia de la pasada, con el motor esperando."""
    claude = HangingClaude()
    classifier = FallbackClassifier(claude, RuleClassifier())
    for minute in (0, 4, 5):
        for n in range(20):
            got = classifier.classify(news(f"{minute}-{n}", "x"), classified_at=T0 + timedelta(minutes=minute))
            assert got.model_id == RuleClassifier.model_id
    assert claude.waits == 2, "la primera y, pasados 5 minutos, otra por si ya ha vuelto"


def test_noticia_importante_por_activo_y_umbral() -> None:
    store = classified_store(
        [
            news("1", "Apple misses estimates"),
            news("2", "Apple opens a cafeteria"),
            news("3", "Fed raises rate hike fears"),
        ]
    )
    found = important_news(store, UNIVERSE, as_of=T0 + timedelta(minutes=1), min_importance=0.6)
    assert [n.news_id for n in found] == ["1", "3"]  # la 2 no llega al umbral
    assert found[0].assets[0].direction is Direction.SHORT and not found[0].market_wide


def test_noticia_macro_sin_tickers_afecta_a_todo() -> None:
    store = classified_store([news("3", "Fed raises rates after hot CPI", symbols=())])
    (n,) = important_news(store, UNIVERSE, as_of=T0, min_importance=0.6)
    assert n.market_wide and n.assets == ()


def test_no_mira_el_futuro_ni_repite_con_cursor() -> None:
    store = classified_store([news("1", "Apple misses estimates")], received=T0 + timedelta(minutes=10))
    assert important_news(store, UNIVERSE, as_of=T0 + timedelta(minutes=9)) == []
    (n,) = important_news(store, UNIVERSE, as_of=T0 + timedelta(minutes=10))
    assert important_news(store, UNIVERSE, as_of=T0 + timedelta(minutes=11), since=n.detected_at) == []


def test_noticia_caduca_y_activo_desconocido_se_ignora() -> None:
    store = classified_store([news("1", "Apple misses estimates"), news("2", "Zeta misses estimates", ("ZZZ",))])
    assert [n.news_id for n in important_news(store, UNIVERSE, as_of=T0)] == ["1"]
    assert important_news(store, UNIVERSE, as_of=T0 + timedelta(hours=3)) == []


def test_fuente_de_eventos_cumple_el_protocolo() -> None:
    store = classified_store([news("1", "Apple misses estimates")])
    source = ImportantNewsSource(store, UNIVERSE)
    typed: EventSource = source
    (event,) = typed.events(as_of=T0)
    assert event.impact == event.urgency > 0.6 and event.instruments == (AAPL,) and "[IMPORTANTE]" in event.summary


# --- consulta ---------------------------------------------------------------------------------------------------


def test_poll_once_graba_clasifica_y_tolera_un_proveedor_caido() -> None:
    store, errors = NewsStore(), []  # type: ignore[var-annotated]
    got = poll_once(
        [BrokenClient(), FakeClient([news("1", "Apple misses estimates")])],
        store,
        RuleClassifier(),
        UNIVERSE,
        now=T0,
        clock=lambda: T0,
        errors=errors,
    )
    assert [n.news_id for n in got] == ["1"] and errors == ["BrokenClient: OSError"]
    again = poll_once(
        [FakeClient([news("1", "Apple misses estimates")])],
        store,
        RuleClassifier(),
        UNIVERSE,
        now=T0,
        clock=lambda: T0,
        since=got[0].detected_at,
    )
    assert again == [] and store.count() == 1


def test_finnhub_sin_clave_no_llama_a_la_red(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)

    def boom(url: str) -> str:
        raise AssertionError("no debe haber red")

    assert FinnhubNewsClient(["AAPL"], http_get=boom).fetch(since=T0) == []


def test_run_polling_para_cuando_se_pide() -> None:
    calls: list[int] = []
    stop = {"n": 0}

    def should_stop() -> bool:
        stop["n"] += 1
        return len(calls) >= 3

    assert (
        run_polling(
            lambda: calls.append(1), interval=timedelta(minutes=5), sleep=lambda s: None, should_stop=should_stop
        )
        == 3
    )


# --- calendario -------------------------------------------------------------------------------------------------

CPI = datetime(2026, 12, 15, 13, 30, tzinfo=UTC)


def calendar(earnings=None) -> EventCalendar:  # type: ignore[no-untyped-def]
    from events.live.settings import MacroEventSpec

    return EventCalendar(macro_events([MacroEventSpec("IPC EE. UU.", CPI, 0.8)]), SETTINGS.calendar, earnings=earnings)


def test_no_abrir_antes_del_evento_y_si_despues_de_la_ventana() -> None:
    cal = calendar()
    assert cal.entry_check(AAPL, CPI - timedelta(hours=2, minutes=1)).blocked is False
    check = cal.entry_check(AAPL, CPI - timedelta(hours=1))
    assert check.blocked and "IPC" in check.reason
    assert cal.entry_check(AAPL, CPI + timedelta(minutes=29)).blocked
    assert cal.entry_check(AAPL, CPI + timedelta(minutes=30)).blocked is False


def test_dia_del_evento_baja_el_riesgo_y_otro_dia_no() -> None:
    cal = calendar()
    assert cal.risk_multiplier(AAPL, CPI + timedelta(hours=5)) == SETTINGS.calendar.risk_multiplier_event_day
    assert cal.risk_multiplier(AAPL, CPI - timedelta(days=2)) == 1.0
    assert cal.risk_multiplier(AAPL, CPI + timedelta(days=1, hours=1)) == 1.0


def test_las_fechas_macro_de_2027_estan_todas_y_a_su_hora() -> None:
    """Faltaban el empleo de marzo y junio, el IPC de junio y todo desde agosto: esos días el bot operaba como si nada.
    Fuentes: bls.gov/schedule/2027/home.htm y federalreserve.gov (calendario revisado del 12-11-2026)."""
    moments: dict[str, list[datetime]] = {"Empleo": [], "IPC": [], "Reserva": []}
    for event in SETTINGS.calendar.macro_events:
        assert event.importance >= SETTINGS.calendar.min_importance
        moments[event.name.split()[0]].append(event.at.astimezone(NY))
    for kind in ("Empleo", "IPC"):
        dates = moments[kind]
        assert [d.month for d in dates if d.year == 2027] == list(range(1, 13)), kind
        assert {d.strftime("%H:%M") for d in dates} == {"08:30"} and all(d.weekday() < 5 for d in dates)
    fomc = [d for d in moments["Reserva"] if d.year == 2027]
    assert [f"{d:%d-%m}" for d in fomc] == ["27-01", "17-03", "28-04", "09-06", "28-07", "15-09", "17-11"]
    assert {d.strftime("%H:%M") for d in fomc} == {"14:00"}


def test_macro_no_aplica_a_cripto_por_defecto() -> None:
    cal = calendar()
    assert cal.entry_check(BTC, CPI - timedelta(hours=1)).blocked is False
    assert cal.risk_multiplier(BTC, CPI) == 1.0


class FakeEarnings:
    def earnings_calendar(self, symbol: str, start: date, end: date):  # type: ignore[no-untyped-def]
        if symbol == "BAD":
            raise CalendarUnavailable("HTTP 429")
        return [{"symbol": symbol, "date": "2026-12-16", "hour": "amc"}]


def test_resultados_solo_afectan_a_su_empresa_y_un_fallo_no_inventa_fechas() -> None:
    provider = FinnhubEarningsCalendar(FakeEarnings(), ["AAPL", "BAD"])
    cal = calendar(provider)
    at = datetime(2026, 12, 16, 21, 5, tzinfo=UTC)  # 16:05 NY (invierno)
    assert cal.entry_check(AAPL, at - timedelta(hours=1)).blocked
    assert cal.entry_check(Instrument("MSFT", AssetClass.STOCK), at - timedelta(hours=1)).blocked is False
    assert provider.errors and "BAD" in provider.errors[0]


class CountingEarnings(FakeEarnings):
    def __init__(self) -> None:
        self.calls: list[str] = []

    def earnings_calendar(self, symbol: str, start: date, end: date):  # type: ignore[no-untyped-def]
        self.calls.append(symbol)
        return super().earnings_calendar(symbol, start, end)


def test_resultados_se_guardan_y_no_se_piden_en_cada_candidata() -> None:
    client = CountingEarnings()
    clock = [0.0]
    provider = FinnhubEarningsCalendar(client, ["AAPL", "BAD"], monotonic=lambda: clock[0])
    day = date(2026, 12, 15)
    provider(day, day + timedelta(days=2))
    provider(day, day + timedelta(days=3))  # dentro de la ventana guardada (14 días): sin llamadas
    assert client.calls == ["AAPL", "BAD"]
    clock[0] = 3600.0 + 1  # el fallo se reintenta tras 1 h; el bueno, tras 6 h
    provider(day, day + timedelta(days=2))
    assert client.calls == ["AAPL", "BAD", "BAD"]
    clock[0] = 6 * 3600.0 + 2
    assert [e.symbol for e in provider(day, day + timedelta(days=2))] == ["AAPL"]
    assert client.calls[-2:] == ["AAPL", "BAD"]


def test_fuente_calendario_es_event_source() -> None:
    cal = calendar()
    source = CalendarEventSource(cal, UNIVERSE, settings=SETTINGS.calendar)
    typed: EventSource = source
    (event,) = typed.events(as_of=CPI - timedelta(hours=1))
    assert event.urgency == 1.0 and event.category == "calendario" and event.instruments == ()
    (early,) = source.events(as_of=CPI - timedelta(hours=10))
    assert early.urgency == 0.3
    assert source.events(as_of=CPI + timedelta(days=3)) == []


# --- informes ---------------------------------------------------------------------------------------------------


def data() -> BriefingData:
    store = classified_store([news("1", "Apple misses estimates")])
    found = important_news(store, UNIVERSE, as_of=T0)
    cal = calendar()
    return build_briefing(
        OPEN,
        T0,
        found,
        cal.upcoming(T0, timedelta(days=1)),
        risk_multiplier=0.5,
        blocked_now=True,
        settings=SETTINGS.briefing,
    )


def test_informe_en_texto_plano_sin_clave() -> None:
    text = generate_briefing(data(), None, SETTINGS.briefing)
    assert "Apple misses" in text and "IPC" in text and "no es una recomendación" in text and "x0.50" in text


class FakeLLM:
    def __init__(self, answer: str | Exception) -> None:
        self.answer, self.seen = answer, ""

    def complete(self, *, model_id: str, system: str, user: str, max_tokens: int) -> str:
        self.seen = system
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_informe_con_claude_y_sus_salvaguardas() -> None:
    d = data()
    llm = FakeLLM("Apple decepcionó en resultados; mañana sale el IPC.")
    out = generate_briefing(d, llm, SETTINGS.briefing)
    assert out.startswith("Apple decepcionó") and "NUNCA des órdenes" in llm.seen
    plain = render_plain(d)
    assert generate_briefing(d, FakeLLM("Te recomiendo vender Apple"), SETTINGS.briefing) == plain
    assert generate_briefing(d, FakeLLM(ClassificationUnavailableError("sin saldo")), SETTINGS.briefing) == plain


def test_informe_no_incluye_noticias_futuras() -> None:
    store = classified_store([news("1", "Apple misses estimates")], received=T0 + timedelta(hours=1))
    future = important_news(store, UNIVERSE, as_of=T0 + timedelta(hours=1))
    d = build_briefing(OPEN, T0, future, [], settings=SETTINGS.briefing)
    assert d.news == ()


def test_due_report_apertura_cierre_y_fin_de_semana() -> None:
    s = SETTINGS.briefing

    def ny(h: int, m: int, day: int = 14) -> datetime:  # NY = UTC-5 en diciembre
        return datetime(2026, 12, day, h + 5, m, tzinfo=UTC)

    assert due_report(ny(9, 0), {}, s) == OPEN
    assert due_report(ny(9, 0), {OPEN: ny(9, 1)}, s) is None  # ya enviado hoy
    assert due_report(ny(8, 0), {}, s) is None
    assert due_report(ny(16, 20), {}, s) == CLOSE
    assert due_report(ny(9, 0, day=13), {}, s) is None  # domingo


def test_due_report_festivos_y_cierre_a_las_13() -> None:
    """En Navidad salían los dos informes, con la bolsa cerrada, y en Nochebuena el de cierre, tres horas tarde."""
    s = SETTINGS.briefing

    def ny(day: int, h: int, m: int = 0) -> datetime:
        return datetime(2026, 12, day, h + 5, m, tzinfo=UTC)

    assert due_report(ny(24, 9), {}, s) == OPEN
    assert due_report(ny(24, 13, 5), {}, s) is None  # aún no toca: close_report_minutes_after_close
    assert due_report(ny(24, 13, 20), {}, s) == CLOSE
    assert due_report(ny(24, 16, 20), {CLOSE: ny(24, 13, 20)}, s) is None  # uno por día
    assert due_report(ny(25, 9), {}, s) is None and due_report(ny(25, 16, 20), {}, s) is None
    assert due_report(ny(28, 9), {CLOSE: ny(24, 13, 20)}, s) == OPEN


# --- configuración ----------------------------------------------------------------------------------------------


def test_config_estricta() -> None:
    from core.config import load_config

    raw = load_config("events")["live_v1"]
    assert load_live_settings(raw).poll == timedelta(minutes=5)
    with pytest.raises(ValueError, match="claves incorrectas"):
        load_live_settings({**raw, "extra": 1})
    bad = {
        **raw,
        "calendar": {
            **raw["calendar"],
            "macro_events": [{"name": "x", "at": "2027-01-01T00:00:00", "importance": 0.5}],
        },
    }
    with pytest.raises(ValueError, match="zona horaria"):
        load_live_settings(bad)
    bad = {**raw, "calendar": {**raw["calendar"], "risk_multiplier_event_day": 0}}
    with pytest.raises(ValueError, match="fuera de rango"):
        load_live_settings(bad)
