"""El escáner (C25) se engancha al motor en tiempo real (S29) con ``scanner.build_live_source``."""

from __future__ import annotations

from dataclasses import replace

import pytest

import scanner
from scanner.daily import DailyScanner
from scanner.model import ScannerConfig


def test_apagado_devuelve_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scanner, "load_scanner_config", lambda: replace(ScannerConfig(), enabled=False))
    assert scanner.build_live_source(object()) is None


def test_encendido_devuelve_escaner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scanner, "load_scanner_config", lambda: replace(ScannerConfig(), enabled=True))
    assert isinstance(scanner.build_live_source(object()), DailyScanner)


def test_ubicacion_del_escaner_de_ibkr_segun_tipo() -> None:
    from scanner.providers import scan_location

    assert scan_location("ETF.EQ.US", "STK.US.MAJOR") == "ETF.EQ.US.MAJOR"
    assert scan_location("STK", "STK.US.MAJOR") == "STK.US.MAJOR"
