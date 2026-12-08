"""Panel remoto: ``python -m product_api --silencioso`` arranca sin apuntar cada petición (la app pregunta cada 5 s)."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest

from product_api import __main__ as entry

ROOT = Path(__file__).resolve().parents[1]


def _run(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> dict[str, Any]:
    calls: dict[str, Any] = {}

    def fake_run(app: object, **kwargs: Any) -> None:
        calls.update(kwargs)

    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=fake_run))
    monkeypatch.setattr(sys, "argv", ["product_api", *argv])
    assert entry.main() == 0
    return calls


def test_silencioso_quita_el_registro_de_peticiones(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _run(monkeypatch, ["--silencioso"])["access_log"] is False


def test_por_defecto_apunta_las_peticiones(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _run(monkeypatch, [])
    assert calls["access_log"] is True
    assert calls["host"] == "127.0.0.1"


@pytest.mark.parametrize("name", ["panel.bat", "Preparar_panel_remoto.bat", "preparar_panel.ps1"])
def test_scripts_de_windows_con_finales_crlf(name: str) -> None:
    """cmd.exe y PowerShell 5 necesitan CRLF; el .ps1 además BOM para que salgan bien las tildes."""
    data = (ROOT / "servidor" / "windows" / name).read_bytes()
    assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")
    if name.endswith(".ps1"):
        assert data.startswith(b"\xef\xbb\xbf")


def test_panel_escucha_solo_en_tailscale_y_en_silencio() -> None:
    text = (ROOT / "servidor" / "windows" / "panel.bat").read_text(encoding="ascii")
    assert "-m product_api --host !IP! --silencioso" in text
    assert "tailscale.exe" in text
