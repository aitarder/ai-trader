"""S34: precios en directo, disparadores entre velas y decisión extra (sin IBKR real: objetos falsos)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.config import load_config
from core.contracts import AssetClass, Bar, Direction, Instrument, TradeProposal
from data.config import load_data_config
from data.store import BarStore, MemoryBackend
from engine.journal import MemoryJournal
from engine.live import LiveAsset, LiveConfig, LiveSession, _build_analysis, build_session
from engine.live_analysis import (
    ImportantNews,
    LiveAnalysis,
    LiveAnalysisConfig,
)
from engine.realtime import RealtimeConfig
from engine.runner import EngineConfig
from execution.ibkr_client import ContractSpec
from execution.live_quotes import IbkrQuoteFeed, LiveQuote, RawTick, streamable
from tests.helpers_execution import FakeIbkrClient, make_settings
from tests.test_engine_live_intradia import hourly_bars

SPY = Instrument("SPY", AssetClass.ETF)
QQQ = Instrument("QQQ", AssetClass.ETF)
BTC = Instrument("BTC/USD", AssetClass.CRYPTO, "USD")
T0 = datetime(2024, 3, 5, 15, 0, tzinfo=UTC)


class FakeFeed:
    def __init__(self) -> None:
        self.data: dict[Instrument, tuple[float, float]] = {}
        self.now = T0

    def set(self, instrument: Instrument, price: float, volume: float) -> None:
        self.data[instrument] = (price, volume)

    def quotes(self, now: datetime) -> Mapping[Instrument, LiveQuote]:
        return {i: LiveQuote(i, p, v, now) for i, (p, v) in self.data.items()}


class FakeNews:
    def __init__(self, items: list[ImportantNews]) -> None:
        self.items = items

    def important_news(self, *, as_of: datetime) -> list[ImportantNews]:
        return [n for n in self.items if n.detected_at <= as_of]


class FakeQuoteClient:
    def __init__(self) -> None:
        self.subscribed: list[str] = []

    def subscribe_quote(self, contract: ContractSpec) -> None:
        self.subscribed.append(contract.symbol)

    def unsubscribe_quote(self, contract: ContractSpec) -> None:
        self.subscribed.remove(contract.symbol)

    def read_tick(self, contract: ContractSpec) -> RawTick | None:
        return RawTick(100.0, 5.0, "ibkr_vivo")


def test_feed_sin_cripto_y_con_tope_de_100_lineas() -> None:
    many = [Instrument(f"S{i}", AssetClass.STOCK) for i in range(130)]
    assert len(streamable([BTC, *many], base_currency="USD", max_lines=100)) == 100
    assert BTC not in streamable([BTC, SPY], base_currency="USD", max_lines=100)
    client = FakeQuoteClient()
    feed = IbkrQuoteFeed(client, [BTC, SPY, QQQ], max_lines=100)
    quotes = feed.quotes(T0)
    assert set(quotes) == {SPY, QQQ} and BTC in feed.skipped
    assert client.subscribed == ["SPY", "QQQ"]
    feed.close()
    assert client.subscribed == []


def test_configuracion_apagada_por_defecto() -> None:
    assert not LiveAnalysisConfig().enabled
    assert not LiveConfig.from_dict(load_config("live")).analysis.enabled
    with pytest.raises(ValueError, match="max_lines"):
        LiveAnalysisConfig(max_lines=101)


def test_salto_de_precio_y_enfriamiento() -> None:
    feed = FakeFeed()
    an = LiveAnalysis(LiveAnalysisConfig(enabled=True, cooldown_minutes=30), feed)
    feed.set(SPY, 100.0, 1000)
    assert an.poll(T0) == []
    feed.set(SPY, 100.3, 1100)
    assert an.poll(T0 + timedelta(minutes=2)) == []
    feed.set(SPY, 101.5, 1200)
    (t,) = an.poll(T0 + timedelta(minutes=4))
    assert t.kind == "salto" and "+1.50%" in t.reason
    feed.set(SPY, 103.0, 1300)  # sigue moviéndose: enfriamiento, no repite
    assert an.poll(T0 + timedelta(minutes=6)) == []
    feed.set(SPY, 103.0, 1350)
    an.poll(T0 + timedelta(minutes=38))
    feed.set(SPY, 105.0, 1400)
    assert an.poll(T0 + timedelta(minutes=40))  # pasado el enfriamiento vuelve a poder


def test_volumen_anormal() -> None:
    feed = FakeFeed()
    an = LiveAnalysis(LiveAnalysisConfig(enabled=True, jump_pct=0.5), feed)
    vol = 0.0
    fired = []
    for minute in range(0, 70):  # ritmo normal: 10 por minuto
        vol += 10
        feed.set(SPY, 100.0, vol)
        fired += an.poll(T0 + timedelta(minutes=minute))
    assert fired == []
    for minute in range(70, 76):  # ritmo x5
        vol += 50
        feed.set(SPY, 100.0, vol)
        fired += an.poll(T0 + timedelta(minutes=minute))
    assert [t.kind for t in fired] == ["volumen"]


def test_noticia_importante_no_se_repite_y_filtra() -> None:
    feed = FakeFeed()
    feed.set(SPY, 100.0, 1)
    news = FakeNews(
        [
            ImportantNews("n1", T0, (SPY,), 0.9, "Powell sorprende"),
            ImportantNews("n2", T0, (QQQ,), 0.3, "poco importante"),
            ImportantNews("n3", T0 - timedelta(hours=3), (SPY,), 0.95, "vieja"),
        ]
    )
    an = LiveAnalysis(LiveAnalysisConfig(enabled=True, cooldown_minutes=0), feed, news)
    (t,) = an.poll(T0 + timedelta(minutes=1))
    assert t.kind == "noticia" and "Powell" in t.reason
    assert an.poll(T0 + timedelta(minutes=2)) == []


def test_la_noticia_espera_a_que_haya_un_precio_reciente() -> None:
    """Con Yahoo caído (o en el primer minuto de la sesión) la noticia se daba por vista sin decidir nada; y si el feed
    repetía su último precio, se decidía con uno de hacía una hora."""

    class OldFeed(FakeFeed):
        def quotes(self, now: datetime) -> Mapping[Instrument, LiveQuote]:
            return {i: LiveQuote(i, p, v, self.now) for i, (p, v) in self.data.items()}

    feed = OldFeed()
    news = FakeNews([ImportantNews("n1", T0 + timedelta(minutes=60), (SPY,), 0.9, "Powell sorprende")])
    an = LiveAnalysis(LiveAnalysisConfig(enabled=True), feed, news)
    assert an.poll(T0 + timedelta(minutes=61)) == []  # sin precio
    feed.set(SPY, 100.0, 1)
    assert an.poll(T0 + timedelta(minutes=62)) == [] and not an.last_quotes  # el precio es de hace una hora
    feed.now = T0 + timedelta(minutes=63)
    assert [t.kind for t in an.poll(T0 + timedelta(minutes=64))] == ["noticia"]
    assert an.poll(T0 + timedelta(minutes=80)) == []
    late = LiveAnalysis(LiveAnalysisConfig(enabled=True), feed, news)
    feed.now = T0 + timedelta(minutes=95)
    assert late.poll(T0 + timedelta(minutes=95)) == []  # media hora después ya no es noticia


def test_al_rotar_la_lista_del_dia_el_analisis_sigue_donde_estaba() -> None:
    """La rotación monta otra sesión: su análisis empezaba de cero, repetía la última noticia, olvidaba el
    enfriamiento y no podía ver un volumen anormal en media hora."""
    feed = FakeFeed()
    news = FakeNews([ImportantNews("n1", T0 + timedelta(minutes=55), (SPY,), 0.9, "Powell sorprende")])
    config = LiveAnalysisConfig(enabled=True, cooldown_minutes=10)
    before = LiveAnalysis(config, feed, news)
    volume = 0.0
    fired = []
    for minute in range(60):
        volume += 10
        for instrument in (SPY, QQQ):
            feed.set(instrument, 100.0, volume)
        fired += before.poll(T0 + timedelta(minutes=minute))
    assert [(t.kind, t.instrument) for t in fired] == [("noticia", SPY)]

    after = LiveAnalysis(config, feed, news)
    after.continue_from(before)
    fired = []
    for minute in range(60, 66):  # el volumen se multiplica por 5 en los dos; SPY está en enfriamiento hasta el 65
        volume += 50
        for instrument in (SPY, QQQ):
            feed.set(instrument, 100.0, volume)
        fired += after.poll(T0 + timedelta(minutes=minute))
    assert [(t.kind, t.instrument) for t in fired] == [("volumen", QQQ), ("volumen", SPY)]
    assert fired[0].at < fired[1].at == T0 + timedelta(minutes=65)


def make_session(
    tmp_path: Path, feed: FakeFeed | None, journal: MemoryJournal
) -> tuple[LiveSession, FakeIbkrClient, list[Bar]]:
    bars = hourly_bars(SPY, 420)
    store = BarStore(MemoryBackend())
    store.write(bars)
    client = FakeIbkrClient()
    client.prices["STK:SPY:USD:SMART"] = bars[-1].close
    session = build_session(
        client=client,
        config=LiveConfig(assets=(LiveAsset(SPY, "yahoo:1h"),), refresh_data=False, lock_path=tmp_path / "l.lock"),
        store=store,
        data_config=load_data_config(),
        journal=journal,
        settings=make_settings(tmp_path),
        engine_config=EngineConfig(lookback_bars=300, state_path=tmp_path / "state.json"),
        capital=10_000.0,
    )
    if feed is not None:
        session.analysis = LiveAnalysis(LiveAnalysisConfig(enabled=True, cooldown_minutes=30), feed)
    return session, client, bars


def test_los_valores_con_velas_de_1_dia_no_tienen_decisiones_extra(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)

    def build(*assets: LiveAsset) -> tuple[LiveAnalysis | None, MemoryJournal]:
        journal = MemoryJournal()
        config = LiveConfig(assets=assets, analysis=LiveAnalysisConfig(enabled=True, source="ibkr"))
        return _build_analysis(FakeQuoteClient(), config, settings, journal, T0), journal

    analysis, _ = build(LiveAsset(SPY, "yahoo:1h"), LiveAsset(QQQ, "yahoo:1d"))
    assert analysis is not None and isinstance(analysis.feed, IbkrQuoteFeed)
    assert list(analysis.feed.instruments) == [SPY]
    analysis, journal = build(LiveAsset(QQQ, "yahoo:1d"))
    assert analysis is None and "tras el cierre" in journal.notes[-1].message


def test_sin_analisis_no_hace_nada(tmp_path: Path) -> None:
    journal = MemoryJournal()
    session, _, bars = make_session(tmp_path, None, journal)
    assert session.analyze(bars[-1].available_at + timedelta(minutes=10)) == []
    assert journal.notes == [] and journal.decisions == []


def test_disparador_pide_decision_extra_con_motivo(tmp_path: Path) -> None:
    feed = FakeFeed()
    journal = MemoryJournal()
    session, client, bars = make_session(tmp_path, feed, journal)
    now = bars[-1].available_at + timedelta(minutes=10)
    session.run_once(now)  # decisión normal de la vela
    decisions_before = len(journal.decisions)
    base = bars[-1].close
    feed.set(SPY, base, 100)
    assert session.analyze(now + timedelta(minutes=1)) == []
    feed.set(SPY, base * 1.03, 200)
    triggers = session.analyze(now + timedelta(minutes=3))
    assert [t.kind for t in triggers] == ["salto"]
    texts = [n.message for n in journal.notes]
    assert any(m.startswith("disparador salto:") for m in texts)
    new = journal.decisions[decisions_before:]
    assert all(d.notes.startswith("disparador: salto:") for d in new)  # con su motivo
    # enfriamiento: otro salto enseguida no repite
    feed.set(SPY, base * 1.06, 300)
    assert session.analyze(now + timedelta(minutes=5)) == []
    assert len(client.placed) <= 1  # risk/ manda: lo que apruebe sale por el mismo broker


def test_kill_switch_bloquea_la_decision_extra(tmp_path: Path) -> None:
    feed = FakeFeed()
    journal = MemoryJournal()
    session, client, bars = make_session(tmp_path, feed, journal)
    now = bars[-1].available_at + timedelta(minutes=10)
    session.run_once(now)
    session.engine.activate_kill_switch("prueba", now)
    placed = len(client.placed)
    base = bars[-1].close
    feed.set(SPY, base, 1)
    session.analyze(now + timedelta(minutes=1))
    feed.set(SPY, base * 1.05, 2)
    session.analyze(now + timedelta(minutes=3))
    assert len(client.placed) == placed
    assert any("nada que hacer" in n.message for n in journal.notes)


def test_con_la_bolsa_cerrada_no_se_piden_precios(tmp_path: Path) -> None:
    """Nochebuena cierra a las 13:00 y Navidad no abre: el análisis seguía pidiendo precios y decisiones extra."""
    asked: list[datetime] = []

    class Feed(FakeFeed):
        def quotes(self, now: datetime) -> Mapping[Instrument, LiveQuote]:
            asked.append(now)
            return {}

    session, _, _ = make_session(tmp_path, Feed(), MemoryJournal())
    session.config = replace(session.config, realtime=RealtimeConfig(enabled=True))
    trading = datetime(2026, 12, 24, 17, 0, tzinfo=UTC)
    for now in (trading, trading.replace(hour=19, minute=5), trading.replace(day=25)):
        assert session.analyze(now) == []
    assert asked == [trading]


def test_tras_una_reconexion_se_vuelven_a_abrir_las_lineas() -> None:
    class Reconnected(FakeQuoteClient):
        def read_tick(self, contract: ContractSpec) -> RawTick | None:
            return super().read_tick(contract) if contract.symbol in self.subscribed else None

    client = Reconnected()
    feed = IbkrQuoteFeed(client, [SPY, QQQ], max_lines=100)
    assert set(feed.quotes(T0)) == {SPY, QQQ}
    client.subscribed.clear()  # la conexión nueva no conoce las líneas de la anterior
    assert feed.quotes(T0) == {}
    assert set(feed.quotes(T0)) == {SPY, QQQ}


def test_la_decision_extra_respeta_la_pausa_tras_un_stop(tmp_path: Path) -> None:
    """Un salto de precio justo después de un stop no vuelve a abrir en el mismo sentido (decisión #50)."""
    journal = MemoryJournal()
    session, client, bars = make_session(tmp_path, FakeFeed(), journal)
    engine = session.engine
    now = bars[-1].available_at + timedelta(minutes=10)
    session.run_once(now)
    client.placed.clear()
    released: list[Instrument] = []

    class Director:
        def propose(self, instrument: Instrument, *_: object) -> TradeProposal:
            return TradeProposal(instrument, now, Direction.LONG, 0.6, 0.005, 0.05, (), "prueba")

        def release_entry(self, instrument: Instrument, _now: object) -> None:
            released.append(instrument)

    engine.config = replace(engine.config, reentry_cooldown_hours=72.0)
    engine.director = Director()
    engine._state.stopped_out[SPY] = (now - timedelta(minutes=5), Direction.LONG)
    assert engine.decide_extra(SPY, now, bars[-1].close, "salto: prueba") is None
    assert client.placed == [] and released == [SPY]
    assert any("pausa tras el stop" in n.message for n in journal.notes)
    engine._state.stopped_out.clear()
    assert engine.decide_extra(SPY, now, bars[-1].close, "salto: prueba") is not None  # sin stop previo, sí decide
