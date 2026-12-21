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


def test_lista_de_respaldo_del_ejemplo_es_amplia_y_limpia() -> None:
    """El ejemplo trae ~450 acciones (antes ~100 para 90 puestos: el escáner apenas elegía), sin repetidos."""
    from pathlib import Path

    import yaml

    raw = yaml.safe_load((Path(__file__).parents[1] / "config" / "scanner.example.yaml").read_text(encoding="utf-8"))
    cfg = ScannerConfig.from_dict(raw)
    assert len(cfg.stocks) >= 400
    assert len(set(cfg.stocks)) == len(raw["fallback"]["stocks"])
    assert "ON" in cfg.stocks and "TRUE" not in cfg.stocks
    assert len(cfg.stocks) >= 4 * cfg.cap  # hay donde elegir


def test_ticker_leido_como_booleano_avisa() -> None:
    from scanner.model import ScannerError

    with pytest.raises(ScannerError, match="comillas"):
        ScannerConfig.from_dict({"fallback": {"stocks": ["AAPL", True]}})


def test_simbolos_repetidos_se_quitan() -> None:
    cfg = ScannerConfig.from_dict({"fallback": {"stocks": ["aapl", "MSFT", "AAPL "]}})
    assert cfg.stocks == ("AAPL", "MSFT")
