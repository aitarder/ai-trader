"""Yahoo se traga las peticiones en vez de rechazarlas: ``yfinance`` agota la espera de cada símbolo, uno tras otro."""

from __future__ import annotations

import sys
import types
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest

from core.contracts import AssetClass, Instrument
from data.models import DataSourceUnavailableError
from data.sources.yahoo import download_table
from scanner.model import ScannerConfig
from scanner.providers import YahooDailyCandidates
from tests.helpers_yahoo import Tables, minute_bars

NOW = datetime(2026, 12, 24, 5, 0, tzinfo=UTC)


class FakeYahoo(types.ModuleType):
    """``yfinance`` de mentira: cada símbolo cuesta ``seconds`` del reloj ``now``; mudo, no trae nada."""

    def __init__(self, seconds: float, *, mute: bool) -> None:
        super().__init__("yfinance")
        self.seconds, self.mute = seconds, mute
        self.now = 0.0
        self.asked: list[list[str]] = []

    def download(self, symbols: Sequence[str], **_: object) -> Tables:
        self.asked.append(list(symbols))
        self.now += self.seconds * len(symbols)
        return Tables() if self.mute else Tables({s: minute_bars([(NOW, 10.0, 100.0)]) for s in symbols})


def test_pregunta_por_uno_y_si_no_contesta_no_pide_los_demas(monkeypatch: pytest.MonkeyPatch) -> None:
    symbols = [f"S{i}" for i in range(90)]

    def download(yahoo: FakeYahoo, wanted: Sequence[str] = symbols) -> Tables:
        monkeypatch.setitem(sys.modules, "yfinance", yahoo)
        table = download_table(wanted, clock=lambda: yahoo.now, period="1d", interval="1m")
        assert isinstance(table, Tables)
        return table

    mute = FakeYahoo(20.8, mute=True)
    with pytest.raises(DataSourceUnavailableError, match="no contesta"):
        download(mute)
    assert mute.asked == [["S0"]] and mute.now < 60.0  # los 90 eran 31 minutos
    refused = FakeYahoo(0.1, mute=True)  # contesta que no hay nada (o que no): no es silencio
    assert download(refused).empty and refused.asked == [["S0"], symbols]
    slow = FakeYahoo(15.0, mute=False)
    assert set(download(slow)) == set(symbols)
    alone = FakeYahoo(0.1, mute=False)
    assert set(download(alone, ["S0"])) == {"S0"} and alone.asked == [["S0"]]


def test_la_lista_del_dia_no_se_queda_media_hora_esperando(monkeypatch: pytest.MonkeyPatch) -> None:
    yahoo = FakeYahoo(20.8, mute=True)
    monkeypatch.setitem(sys.modules, "yfinance", yahoo)
    monkeypatch.setattr("data.sources.yahoo.HUNG_S", 0.0)  # aquí el reloj es el de verdad
    stocks = [Instrument(f"S{i}", AssetClass.STOCK) for i in range(300)]
    with pytest.raises(DataSourceUnavailableError, match="no contesta"):
        YahooDailyCandidates().candidates(stocks, NOW + timedelta(hours=1), ScannerConfig())
    assert yahoo.asked == [["S0"]]
