"""Precios gratis de Yahoo para el análisis entre velas (sin suscripción de datos de IBKR)."""

from __future__ import annotations

import sys
import types
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta

import pytest

from core.contracts import AssetClass, Instrument
from data.models import DataSourceUnavailableError
from engine.live_analysis import LiveAnalysis, LiveAnalysisConfig
from execution.yahoo_quotes import YahooQuoteFeed
from tests.helpers_yahoo import Tables, minute_bars

AAPL = Instrument("AAPL", AssetClass.STOCK)
BAC = Instrument("BAC", AssetClass.STOCK)
BTC = Instrument("BTC/USD", AssetClass.CRYPTO, "USD")
T0 = datetime(2026, 12, 22, 15, 0, tzinfo=UTC)


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class FakeYahoo:
    """Contesta con la vela del minuto en curso (aún sin cerrar)."""

    def __init__(self, rows: dict[str, tuple[float, float]]) -> None:
        self.rows = rows
        self.calls: list[list[str]] = []
        self.fail = False

    def __call__(self, symbols: Sequence[str]) -> Mapping[str, tuple[float, float, datetime]]:
        self.calls.append(list(symbols))
        if self.fail:
            raise OSError("sin red")
        return {symbol: (*row, T0 + timedelta(hours=1)) for symbol, row in self.rows.items()}


def test_una_descarga_para_todos_sin_cripto() -> None:
    fake = FakeYahoo({"AAPL": (190.0, 1_000.0), "BAC": (35.0, 500.0)})
    feed = YahooQuoteFeed([AAPL, BAC, BTC], fetcher=fake, monotonic=Clock())
    quotes = feed.quotes(T0)
    assert fake.calls == [["AAPL", "BAC"]]
    assert feed.skipped == (BTC,)
    assert quotes[AAPL].price == 190.0 and quotes[AAPL].day_volume == 1_000.0 and quotes[AAPL].source == "yahoo"


def test_como_mucho_una_descarga_por_minuto_y_guarda_la_hora_real() -> None:
    fake = FakeYahoo({"AAPL": (190.0, 1_000.0)})
    clock = Clock()
    feed = YahooQuoteFeed([AAPL], fetcher=fake, monotonic=clock)
    feed.quotes(T0)
    clock.t = 30.0
    again = feed.quotes(T0 + timedelta(seconds=30))
    assert len(fake.calls) == 1
    assert again[AAPL].at == T0  # sin inventar un precio nuevo
    clock.t = 61.0
    fake.rows = {"AAPL": (192.0, 1_500.0)}
    later = feed.quotes(T0 + timedelta(seconds=61))
    assert len(fake.calls) == 2 and later[AAPL].price == 192.0


def test_fallo_de_yahoo_no_lanza_y_descarta_precios_malos() -> None:
    fake = FakeYahoo({"AAPL": (190.0, 1_000.0), "BAC": (float("nan"), 1.0)})
    clock = Clock()
    feed = YahooQuoteFeed([AAPL, BAC], fetcher=fake, monotonic=clock)
    assert set(feed.quotes(T0)) == {AAPL}
    fake.fail = True
    clock.t = 120.0
    assert set(feed.quotes(T0 + timedelta(minutes=2))) == {AAPL}


def test_salto_con_precios_de_yahoo() -> None:
    fake = FakeYahoo({"AAPL": (100.0, 1_000.0)})
    clock = Clock()
    an = LiveAnalysis(LiveAnalysisConfig(enabled=True), YahooQuoteFeed([AAPL], fetcher=fake, monotonic=clock))
    assert an.poll(T0) == []
    clock.t = 120.0
    fake.rows = {"AAPL": (102.0, 1_200.0)}
    triggers = an.poll(T0 + timedelta(minutes=2))
    assert [t.kind for t in triggers] == ["salto"]


def test_si_yahoo_no_contesta_no_se_le_pregunta_cada_minuto() -> None:
    """Cada intento detiene el bucle del motor casi un minuto: preguntando cada minuto, los pasos iban al triple."""
    calls: list[float] = []
    clock = Clock()

    def mute(symbols: Sequence[str]) -> Mapping[str, tuple[float, float, datetime]]:
        calls.append(clock.t)
        if clock.t < 600.0:
            raise DataSourceUnavailableError("Yahoo no contesta")
        return {"AAPL": (190.0, 1_000.0, T0)}

    feed = YahooQuoteFeed([AAPL], fetcher=mute, monotonic=clock)
    for minute in range(13):
        clock.t = 60.0 * minute
        assert (AAPL in feed.quotes(T0)) == (minute >= 11)
    assert calls == [0.0, 660.0, 720.0]


def test_en_la_apertura_el_cierre_de_ayer_no_es_un_precio_de_ahora(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hasta la primera vela del día Yahoo devuelve la sesión de ayer. Tomada como precio de ahora, el hueco de
    apertura (aquí, +3 %) parecía un salto en un minuto: aviso, decisión extra y media hora de enfriamiento."""
    opens = datetime(2026, 12, 22, 14, 30, tzinfo=UTC)
    yesterday = [(opens - timedelta(hours=17, minutes=31 - m), 100.0, 5_000.0) for m in range(2)]
    tables = Tables(AAPL=minute_bars(yesterday), BAC=minute_bars([(opens, 35.0, 700.0)]))
    module = types.ModuleType("yfinance")
    module.__dict__["download"] = lambda symbols, **_: tables
    monkeypatch.setitem(sys.modules, "yfinance", module)
    clock = Clock()
    feed = YahooQuoteFeed([AAPL, BAC], monotonic=clock)
    an = LiveAnalysis(LiveAnalysisConfig(enabled=True), feed)
    assert an.poll(opens + timedelta(seconds=20)) == []
    assert {i.symbol: (q.price, q.day_volume) for i, q in an.last_quotes.items()} == {"BAC": (35.0, 700.0)}

    today = [(opens + timedelta(minutes=m), 103.0, 900.0) for m in range(2)]
    tables["AAPL"] = minute_bars([*today, (opens + timedelta(minutes=2), float("nan"), float("nan"))])
    clock.t = 120.0
    assert an.poll(opens + timedelta(seconds=140)) == []
    assert (an.last_quotes[AAPL].price, an.last_quotes[AAPL].day_volume) == (103.0, 1_800.0)


def test_con_las_velas_de_yahoo_paradas_no_se_usa_un_precio_viejo(monkeypatch: pytest.MonkeyPatch) -> None:
    """Yahoo contesta, pero sin velas nuevas. Ese precio se daba por el de ahora: se decidía con él y, al volver las
    velas, un cuarto de hora de movimiento parecía un salto de un minuto."""
    candles = [(T0 + timedelta(minutes=m), 100.0, 500.0) for m in range(-3, 0)]
    module = types.ModuleType("yfinance")
    module.__dict__["download"] = lambda symbols, **_: Tables(AAPL=minute_bars(candles))
    monkeypatch.setitem(sys.modules, "yfinance", module)
    clock = Clock()
    an = LiveAnalysis(LiveAnalysisConfig(enabled=True), YahooQuoteFeed([AAPL], monotonic=clock))

    def poll(minute: int) -> list[str]:
        clock.t = 60.0 * minute
        return [t.kind for t in an.poll(T0 + timedelta(minutes=minute))]

    assert poll(0) == [] and an.last_quotes[AAPL].at == T0
    for minute in range(1, 15):
        assert poll(minute) == [] and (AAPL in an.last_quotes) == (minute <= 5)
    candles += [(T0 + timedelta(minutes=m), 102.0, 500.0) for m in range(15)]
    assert poll(15) == [] and an.last_quotes[AAPL].price == 102.0


def test_config_fuente() -> None:
    assert LiveAnalysisConfig().source == "yahoo"
    assert LiveAnalysisConfig.from_dict({"source": "IBKR"}).source == "ibkr"
    with pytest.raises(ValueError, match="source"):
        LiveAnalysisConfig.from_dict({"source": "bloomberg"})
