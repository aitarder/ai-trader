"""Panel remoto: ``python -m product_api --silencioso`` arranca sin apuntar cada petición (la app pregunta cada 5 s)."""

from __future__ import annotations

import sys
import time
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


def test_web_de_la_app_instalada_va_dentro_del_servidor(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from product_api.app import find_web_dir

    home, bundle = tmp_path / "home", tmp_path / "bundle"
    assert find_web_dir(home, bundle) is None
    (bundle / "app" / "dist").mkdir(parents=True)
    (bundle / "app" / "dist" / "index.html").write_text("hola", encoding="utf-8")
    assert find_web_dir(home, bundle) == bundle / "app" / "dist"
    (home / "app" / "dist").mkdir(parents=True)
    (home / "app" / "dist" / "index.html").write_text("hola", encoding="utf-8")
    assert find_web_dir(home, bundle) == home / "app" / "dist"


def test_la_portada_no_se_queda_vieja_en_el_movil(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from product_api.app import ApiSettings, create_app

    web = tmp_path / "dist"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<title>AI Trader</title>", encoding="utf-8")
    (web / "assets" / "a.js").write_text("1", encoding="utf-8")
    c = TestClient(
        create_app(ApiSettings(state_dir=tmp_path, journal_path=tmp_path / "j.jsonl", token="t" * 20, web_dir=web))
    )
    assert c.get("/").headers["cache-control"] == "no-cache"
    assert "cache-control" not in c.get("/assets/a.js").headers
    assert c.get("/estado").status_code == 401  # la web se ve sin acceso; los datos, no


def test_el_panel_se_reintenta_y_sigue_al_interruptor(tmp_path: Path) -> None:
    """Tras reiniciar, la app arranca antes que Tailscale: el panel tiene que abrirse cuando Tailscale esté."""
    pytest.importorskip("fastapi")
    from product_api import tailscale_app
    from product_api.bot_local import BotLocalService
    from product_api.bot_local_routes import BotLocalHub
    from product_api.conexiones import ConexionesService
    from tests.helpers_bot_local import wait_until

    class FakeServer:
        def __init__(self, app: object, host: str, port: int) -> None:
            self.should_exit = False

        def run(self) -> None:
            while not self.should_exit:
                time.sleep(0.01)

    hub = BotLocalHub(
        tmp_path,
        ConexionesService(tmp_path, use_keyring=False, env={}),
        service=BotLocalService(tmp_path),
        listener=tailscale_app.TeamListener(FakeServer),
    )
    ips: list[str | None] = [None, None, "100.64.0.1"]

    def start() -> None:
        ip = ips.pop(0) if len(ips) > 1 else ips[0]
        hub.start_team_listener(object(), port=8765, ip=ip, allowed=True, why_not=None)

    hub.watch_team_listener(start, every=0.02)
    time.sleep(0.1)
    assert len(ips) == 3 and not hub.listener.listening  # apagado: ni se intenta
    hub.service.set_config({"panel_equipo": True})
    hub.apply_panel()
    assert wait_until(lambda: hub.listener.listening)
    hub.service.set_config({"panel_equipo": False})
    hub.apply_panel()
    assert wait_until(lambda: not hub.listener.listening)
    hub.shutdown()
