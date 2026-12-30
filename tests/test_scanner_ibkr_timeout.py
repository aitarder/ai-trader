"""El escáner de IBKR no puede dejar el motor colgado si el IB Gateway no contesta (30-12-2026).

Al despertar el ordenador de una suspensión, el Gateway aceptaba la conexión del escáner, pero no contestaba a
``reqScannerData``. Con ``IB.RequestTimeout`` en 0 (el valor de fábrica de ib_async), la petición esperaba para siempre:
el motor no daba pasos ni escribía nada hasta que se relanzó a mano. Los clientes falsos imitan a ib_async: con una
espera máxima, la petición sin respuesta lanza ``TimeoutError``; sin ella, se quedaría colgada (aquí, ``Hung``).
"""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest

from data.models import DataSourceUnavailableError
from scanner.providers import REQUEST_TIMEOUT_S, IbkrScannerSymbols, IbkrSpreads
from tests.helpers_scanner import NOW, config, inst


class Hung(BaseException):  # noqa: N818 - BaseException: ningún ``except Exception`` del código la oculta
    """La petición se habría quedado esperando para siempre (sin ``RequestTimeout``)."""


class FakeIB:
    """``ib_async.IB`` falso. ``answer``: qué hace cada escaneo, «rows», «error» o «silence» (no contesta)."""

    instances: list[FakeIB] = []

    def __init__(self) -> None:
        self.RequestTimeout = 0.0  # como ib_async: 0 = esperar para siempre
        self.answers: list[str] = []
        self.scans = 0
        self.disconnected = False
        FakeIB.instances.append(self)

    def connect(self, host: str, port: int, clientId: int, timeout: float) -> None:  # noqa: N803 - firma de ib_async
        pass

    def disconnect(self) -> None:
        self.disconnected = True

    def _wait(self) -> None:
        if not self.RequestTimeout:
            raise Hung
        raise TimeoutError

    def reqScannerData(self, sub: Any) -> list[Any]:  # noqa: N802 - nombre de ib_async
        answer = self.answers[self.scans] if self.scans < len(self.answers) else "rows"
        self.scans += 1
        if answer == "silence":
            self._wait()
        if answer == "error":
            raise RuntimeError("Market Scanner is not configured")
        contract = types.SimpleNamespace(symbol=f"S{self.scans}", currency="USD", primaryExchange="NASDAQ")
        return [types.SimpleNamespace(contractDetails=types.SimpleNamespace(contract=contract))]

    def reqTickers(self, *contracts: Any) -> list[Any]:  # noqa: N802 - nombre de ib_async
        self._wait()
        return []


@pytest.fixture
def fake_ib_async(monkeypatch: pytest.MonkeyPatch) -> type[FakeIB]:
    module = types.ModuleType("ib_async")
    module.IB = FakeIB  # type: ignore[attr-defined]
    module.ScannerSubscription = lambda **kw: kw  # type: ignore[attr-defined]
    module.Stock = lambda symbol, exchange, currency: symbol  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "ib_async", module)
    FakeIB.instances = []
    return FakeIB


def _answers(fake: type[FakeIB], answers: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    original = fake.__init__

    def init(self: FakeIB) -> None:
        original(self)
        self.answers = answers

    monkeypatch.setattr(fake, "__init__", init)


def test_escaner_que_no_contesta_no_cuelga_el_motor(
    fake_ib_async: type[FakeIB], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _answers(fake_ib_async, ["silence"], monkeypatch)
    source = IbkrScannerSymbols(config(tmp_path), port=4002)

    with pytest.raises(DataSourceUnavailableError, match="no contesta"):
        source.symbols(NOW)  # sin RequestTimeout, saldría Hung (colgado)

    ib = fake_ib_async.instances[0]
    assert ib.RequestTimeout == REQUEST_TIMEOUT_S > 0
    assert ib.scans == 1  # no espera otros 30 s por cada uno de los demás escaneos
    assert ib.disconnected


def test_un_escaneo_con_error_sigue_con_los_demas(
    fake_ib_async: type[FakeIB], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _answers(fake_ib_async, ["error"], monkeypatch)
    source = IbkrScannerSymbols(config(tmp_path, ibkr={"scan_codes": ["A", "B"], "instruments": ["STK"]}), port=4002)

    found = source.symbols(NOW)

    assert [i.symbol for i in found] == ["S2"]  # el primero falló y el segundo contestó
    assert fake_ib_async.instances[0].disconnected


def test_spreads_que_no_contestan_dan_vacio_sin_colgarse(fake_ib_async: type[FakeIB]) -> None:
    assert IbkrSpreads(port=4002).spreads([inst("AAPL")]) == {}  # sin RequestTimeout, saldría Hung
    assert fake_ib_async.instances[0].RequestTimeout == REQUEST_TIMEOUT_S
    assert fake_ib_async.instances[0].disconnected
