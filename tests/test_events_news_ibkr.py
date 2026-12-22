"""Noticias gratis de IBKR: lector (``IbkrNewsClient``), grabador en sombra y montaje en ``build_pro``. Sin red."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Instrument
from engine.journal import MemoryJournal
from engine.live import _connect_for_news
from engine.live_pro import ClientNewsApi, LiveProConfig, NewsRecorder, build_pro, ibkr_news_client
from events.news.client import IbkrHeadline, IbkrNewsClient, record_news, split_ibkr_headline
from events.news.store import NewsStore
from execution.ibkr_client import ContractSpec
from execution.settings import IbkrSettings
from product_api.notificaciones import messages_from_entries

NOW = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)


class FakeApi:
    def __init__(self, providers: Sequence[str] = ("BRFUPDN", "BRFG", "DJNL", "BZ")) -> None:
        self._providers = list(providers)
        self.calls: list[tuple[str, tuple[str, ...], int]] = []
        self.provider_calls = 0
        self.fail: set[str] = set()
        self.rows: dict[str, list[IbkrHeadline]] = {}

    def providers(self) -> Sequence[str]:
        self.provider_calls += 1
        return self._providers

    def headlines(self, symbol: str, provider_codes: Sequence[str], count: int) -> Sequence[IbkrHeadline]:
        self.calls.append((symbol, tuple(provider_codes), count))
        if symbol in self.fail:
            raise TimeoutError("sin respuesta")
        return self.rows.get(symbol, [])


def h(minutes_ago: int, article: str, text: str, provider: str = "BRFUPDN") -> IbkrHeadline:
    return IbkrHeadline(NOW - timedelta(minutes=minutes_ago), provider, article, text)


def test_split_headline_separa_la_cabecera_de_ibkr() -> None:
    assert split_ibkr_headline("{A:800015:L:en:K:-0.97:C:0.97}Apple downgraded") == (
        "Apple downgraded",
        "A:800015:L:en:K:-0.97:C:0.97",
    )
    assert split_ibkr_headline("  Sin cabecera ") == ("Sin cabecera", "")


def test_solo_usa_los_proveedores_gratis_que_ve_la_cuenta() -> None:
    api = FakeApi(providers=("BRFG", "BZ"))
    client = IbkrNewsClient(api, ["AAPL"])
    client.fetch(since=NOW - timedelta(days=1))
    assert client.provider_codes == ("BRFG",)
    assert api.calls == [("AAPL", ("BRFG",), 10)]
    client.fetch(since=NOW - timedelta(days=1))
    assert api.provider_calls == 1  # se pregunta una vez


def test_sin_proveedores_no_pide_titulares_y_reintenta_despues() -> None:
    api = FakeApi(providers=())
    client = IbkrNewsClient(api, ["AAPL"])
    assert client.fetch(since=NOW) == []
    assert client.fetch(since=NOW) == []
    assert api.calls == [] and api.provider_calls == 2


def test_convierte_filtra_por_fecha_y_junta_simbolos_del_mismo_articulo() -> None:
    api = FakeApi()
    api.rows = {
        "AAPL": [h(10, "A1", "{K:-0.9}Apple downgraded to Hold"), h(60 * 30, "OLD", "viejo"), h(5, "", "sin id")],
        "MSFT": [h(10, "A1", "{K:-0.9}Apple downgraded to Hold"), h(3, "M1", "Microsoft upgraded", "BRFG")],
    }
    items = IbkrNewsClient(api, ["AAPL", "MSFT"]).fetch(since=NOW - timedelta(days=1))
    by_id = {i.news_id: i for i in items}
    assert set(by_id) == {"BRFUPDN:A1", "BRFG:M1"}
    a1 = by_id["BRFUPDN:A1"]
    assert a1.provider == "ibkr" and a1.symbols == ("AAPL", "MSFT")
    assert a1.headline == "Apple downgraded to Hold" and a1.summary == "[BRFUPDN] K:-0.9"
    assert a1.published_at == NOW - timedelta(minutes=10)
    assert by_id["BRFG:M1"].summary == "[BRFG]"


def test_por_turnos_unos_pocos_simbolos_por_pasada() -> None:
    api = FakeApi()
    client = IbkrNewsClient(api, ["A", "B", "C", "D", "E"], symbols_per_fetch=2, headlines_per_symbol=5)
    for _ in range(3):
        client.fetch(since=NOW)
    assert [c[0] for c in api.calls] == ["A", "B", "C", "D", "E", "A"]
    assert {c[2] for c in api.calls} == {5}


def test_un_simbolo_que_falla_no_tapa_a_los_demas_pero_si_fallan_todos_avisa() -> None:
    api = FakeApi()
    api.rows = {"B": [h(1, "B1", "noticia de B")]}
    api.fail = {"A"}
    assert [i.news_id for i in IbkrNewsClient(api, ["A", "B"]).fetch(since=NOW - timedelta(hours=1))] == ["BRFUPDN:B1"]
    api.fail = {"A", "B"}
    with pytest.raises(RuntimeError, match="ningún símbolo"):
        IbkrNewsClient(api, ["A", "B"]).fetch(since=NOW)


def test_parametros_invalidos() -> None:
    with pytest.raises(ValueError):
        IbkrNewsClient(FakeApi(), ["A"], symbols_per_fetch=0)
    with pytest.raises(ValueError):
        IbkrNewsClient(FakeApi(), ["A"], headlines_per_symbol=301)


def test_graba_point_in_time_con_received_at() -> None:
    api = FakeApi()
    api.rows = {"AAPL": [h(10, "A1", "Apple upgraded")]}
    store = NewsStore()
    assert record_news(IbkrNewsClient(api, ["AAPL"]), store, now=NOW) == 1
    assert record_news(IbkrNewsClient(api, ["AAPL"]), store, now=NOW + timedelta(minutes=5)) == 0  # ya estaba


# ---------------------------------------------------------------------------------------------------- motor

AAPL = Instrument("AAPL", AssetClass.STOCK, "USD")
BTC = Instrument("BTC/USD", AssetClass.CRYPTO, "USD")


class FakeIbkrClient:
    """Lo que da ``IbAsyncClient`` para noticias (misma conexión del motor)."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def news_providers(self) -> list[str]:
        return ["BRFUPDN", "BRFG"]

    def historical_news(
        self, contract: ContractSpec, provider_codes: Sequence[str], count: int
    ) -> list[tuple[datetime, str, str, str]]:
        self.asked.append(contract.symbol)
        return [(NOW - timedelta(minutes=2), "BRFUPDN", f"{contract.symbol}-1", f"{contract.symbol} upgraded")]


class BrokenClient(FakeIbkrClient):
    def news_providers(self) -> list[str]:
        raise ConnectionError("IBKR caído")


def test_client_news_api_y_sin_soporte_no_monta_nada() -> None:
    client = FakeIbkrClient()
    api = ClientNewsApi(client, {"AAPL": AAPL})
    assert api.providers() == ["BRFUPDN", "BRFG"]
    assert api.headlines("AAPL", ["BRFUPDN"], 3)[0].article_id == "AAPL-1"
    assert ibkr_news_client(object(), {"AAPL": AAPL}) is None
    assert ibkr_news_client(None, {"AAPL": AAPL}) is None
    assert ibkr_news_client(client, {}) is None


def test_recorder_graba_cada_poll_y_nunca_lanza() -> None:
    store = NewsStore()
    journal = MemoryJournal()
    lector = ibkr_news_client(FakeIbkrClient(), {"AAPL": AAPL})
    assert lector is not None
    recorder = NewsRecorder(store, [lector], every=timedelta(minutes=5), journal=journal, mode="paper")
    assert recorder.tick(NOW) == 1
    assert recorder.tick(NOW + timedelta(minutes=1)) is None  # aún no toca
    assert recorder.tick(NOW + timedelta(minutes=5)) == 0
    broken = ibkr_news_client(BrokenClient(), {"AAPL": AAPL})
    assert broken is not None
    bad = NewsRecorder(store, [broken], journal=journal, mode="paper")
    assert bad.tick(NOW) == 0
    assert bad.tick(NOW + timedelta(minutes=5)) == 0
    assert len(bad.errors) == 2
    notes = [n for n in journal.notes if "noticias" in n.message]  # mismo error seguido: una nota
    assert len(notes) == 1 and "IBKR caído" in notes[0].message


def test_config_y_build_pro_montan_el_grabador_en_sombra(tmp_path: Path) -> None:
    assert LiveProConfig.from_dict({"ibkr_news": True}).any
    with pytest.raises(ValueError):
        LiveProConfig.from_dict({"ibkr_news": "si"})
    client = FakeIbkrClient()
    parts = build_pro(
        LiveProConfig(ibkr_news=True),
        universe=[AAPL, BTC],
        journal=MemoryJournal(),
        mode="paper",
        state_dir=tmp_path,
        analysis_enabled=False,
        store=NewsStore(),
        ibkr_client=client,
    )
    assert parts.recorder is not None and parts.news is None and parts.calendar is None
    assert parts.recorder.tick(NOW) == 1 and client.asked == ["AAPL"]  # sin cripto
    off = build_pro(
        LiveProConfig(ibkr_news=False, briefings=False, calendar=False, news=False),
        universe=[AAPL],
        journal=MemoryJournal(),
        mode="paper",
        state_dir=None,
        analysis_enabled=False,
        ibkr_client=client,
    )
    assert off.recorder is None


class OfflineClient(FakeIbkrClient):
    """Cliente sin conexión: como el real, no da noticias hasta que alguien conecta."""

    def __init__(self, *, gateway_up: bool = True) -> None:
        super().__init__()
        self.gateway_up = gateway_up
        self.connected = False
        self.log: list[str] = []

    def is_connected(self) -> bool:
        return self.connected

    def connect(self, host: str, port: int, client_id: int, timeout: float) -> None:
        self.log.append(f"connect {host}:{port} id={client_id}")
        if not self.gateway_up:
            raise ConnectionError("Gateway cerrado")
        self.connected = True

    def news_providers(self) -> list[str]:
        if not self.connected:
            raise ConnectionError("Not connected")
        return super().news_providers()


class FakeBroker:
    def __init__(self, client: OfflineClient) -> None:
        self.client = client

    def disconnect(self) -> None:
        self.client.log.append("broker.disconnect")
        self.client.connected = False


def _offline_recorder(client: OfflineClient) -> NewsRecorder:
    settings = IbkrSettings(host="127.0.0.1", port=4002, client_id=7)
    parts = build_pro(
        LiveProConfig(ibkr_news=True),
        universe=[AAPL],
        journal=MemoryJournal(),
        mode="paper",
        state_dir=None,
        analysis_enabled=False,
        store=NewsStore(),
        ibkr_client=client,
        ibkr_connect=lambda: _connect_for_news(FakeBroker(client), client, settings),
    )
    assert parts.recorder is not None
    return parts.recorder


def test_sin_conexion_la_abre_antes_de_pedir_noticias() -> None:
    """Con los mercados cerrados el motor no da pasos: el grabador conecta solo (fallo visto el 21-12)."""
    client = OfflineClient()
    recorder = _offline_recorder(client)
    assert recorder.tick(NOW) == 1 and not recorder.errors
    # Primero se invalida el broker: así repite su comprobación completa en el siguiente paso.
    assert client.log == ["broker.disconnect", "connect 127.0.0.1:4002 id=7"]
    recorder.tick(NOW + timedelta(minutes=5))
    assert len(client.log) == 2  # ya conectado: no toca la conexión


def test_gateway_caido_un_solo_intento_por_pasada_y_no_lanza() -> None:
    client = OfflineClient(gateway_up=False)
    recorder = _offline_recorder(client)
    assert recorder.tick(NOW) == 0
    assert client.log.count("connect 127.0.0.1:4002 id=7") == 1 and client.asked == []
    assert "Gateway cerrado" in recorder.errors[0]


class FlakyClient(FakeIbkrClient):
    """Conexión del motor que se cae (reinicio diario del Gateway) y no vuelve hasta el primer paso de la sesión."""

    def __init__(self) -> None:
        super().__init__()
        self.connected = True
        self.error: Exception | None = None

    def is_connected(self) -> bool:
        return self.connected

    def historical_news(
        self, contract: ContractSpec, provider_codes: Sequence[str], count: int
    ) -> list[tuple[datetime, str, str, str]]:
        rows = super().historical_news(contract, provider_codes, count)
        if self.error is not None:
            raise self.error
        return rows


def _stocks(n: int) -> dict[str, Instrument]:
    return {f"S{i}": Instrument(f"S{i}", AssetClass.STOCK, "USD") for i in range(n)}


def test_sin_conexion_no_pide_ni_apunta_nada_y_sigue_al_volver() -> None:
    client, journal = FlakyClient(), MemoryJournal()
    lector = ibkr_news_client(client, _stocks(30))
    assert lector is not None
    recorder = NewsRecorder(NewsStore(), [lector], journal=journal, mode="paper")
    assert recorder.tick(NOW) == 10
    client.connected = False
    asked = len(client.asked)
    for i in range(1, 20):  # toda la mañana sin conexión
        assert recorder.tick(NOW + i * timedelta(minutes=5)) == 0
    assert len(client.asked) == asked and journal.notes == [] and recorder.errors == []
    client.connected = True
    assert recorder.tick(NOW + timedelta(hours=2)) == 10


def test_una_racha_de_fallos_es_una_sola_nota_aunque_cambien_los_simbolos() -> None:
    client, journal = FlakyClient(), MemoryJournal()
    lector = ibkr_news_client(client, _stocks(30))
    assert lector is not None
    recorder = NewsRecorder(NewsStore(), [lector], journal=journal, mode="paper")
    client.error = TimeoutError()
    for i in range(3):
        recorder.tick(NOW + i * timedelta(minutes=5))
    assert len(recorder.errors) == 3 and len(journal.notes) == 1
    assert len(client.asked) == 6  # IBKR no contesta: dos símbolos por pasada, no diez esperas de 10 s
    client.error = None
    assert recorder.tick(NOW + timedelta(minutes=15)) == 10
    client.error = ValueError("raro")
    recorder.tick(NOW + timedelta(minutes=20))
    assert len(journal.notes) == 2  # tras recuperarse, un fallo nuevo sí se apunta


def test_los_fallos_de_noticias_no_llegan_al_movil() -> None:
    note = {"tipo": "note", "at": NOW.isoformat(), "mensaje": "noticias: ibkr: ConnectionError: Not connected (error)"}
    assert messages_from_entries([note]) == []
