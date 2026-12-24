"""Panel remoto: ``python -m product_api --silencioso`` arranca sin apuntar cada petición (la app pregunta cada 5 s)."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

import pytest

from product_api import __main__ as entry
from product_api.notificaciones import Notifier

ROOT = Path(__file__).resolve().parents[1]


def _run(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> dict[str, Any]:
    calls: dict[str, Any] = {}

    def fake_run(app: object, **kwargs: Any) -> None:
        calls.update(kwargs)

    monkeypatch.setitem(sys.modules, "uvicorn", types.SimpleNamespace(run=fake_run))
    monkeypatch.setattr(sys, "argv", ["product_api", *argv])
    monkeypatch.setattr(Notifier, "start", lambda self: None)  # su hilo seguiría vivo, con el .env de este ordenador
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
        listener=tailscale_app.TeamListener(FakeServer, probe=lambda _host, _port: True),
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


class QuietServer:
    """Servidor falso: su hilo sigue vivo hasta que se le pide parar, conteste o no."""

    made: list[tuple[str, int]] = []

    def __init__(self, app: object, host: str, port: int) -> None:
        self.should_exit = False
        self.made.append((host, port))

    def run(self) -> None:
        while not self.should_exit:
            time.sleep(0.005)


def test_el_panel_se_vuelve_a_abrir_si_deja_de_contestar(tmp_path: Path) -> None:
    """Tras hibernar o cambiar de cuenta de Tailscale el hilo seguía vivo: la app decía «escuchando» y el móvil no
    entraba hasta cerrar y abrir la app."""
    pytest.importorskip("fastapi")
    from product_api import tailscale_app
    from product_api.bot_local import BotLocalService
    from product_api.bot_local_routes import BotLocalHub
    from product_api.conexiones import ConexionesService
    from tests.helpers_bot_local import wait_until

    ip = ["100.64.0.1"]
    probes: list[str] = []

    def probe(host: str, _port: int) -> bool:
        probes.append(host)
        return host == ip[0]

    QuietServer.made = []
    hub = BotLocalHub(
        tmp_path,
        ConexionesService(tmp_path, use_keyring=False, env={}),
        service=BotLocalService(tmp_path),
        listener=tailscale_app.TeamListener(QuietServer, probe=probe),
    )
    hub.service.set_config({"panel_equipo": True})

    def start() -> None:
        hub.start_team_listener(object(), port=8765, ip=ip[0], allowed=True, why_not=None)

    hub.watch_team_listener(start, every=0.01)
    assert wait_until(lambda: len(probes) > 3)
    assert QuietServer.made == [("100.64.0.1", 8765)]  # mientras contesta, no se toca
    ip[0] = "100.64.0.9"
    assert wait_until(lambda: hub.listener.address == "http://100.64.0.9:8765")
    assert QuietServer.made == [("100.64.0.1", 8765), ("100.64.0.9", 8765)] and hub.listener.listening
    hub.shutdown()


def test_un_fallo_suelto_de_la_comprobacion_no_cierra_el_panel() -> None:
    from product_api import tailscale_app

    answers = [False, True, False, False]
    listener = tailscale_app.TeamListener(QuietServer, probe=lambda _h, _p: answers.pop(0))
    assert not listener.lost()  # sin abrir no hay nada que perder
    assert listener.start(object(), ip="100.64.0.1", port=8765, allowed=True)
    assert [listener.lost() for _ in range(4)] == [False, False, False, True]
    assert not listener.listening and listener.address is None


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")  # uvicorn cierra su hilo
def test_si_el_puerto_esta_ocupado_lo_dice_y_lo_sigue_intentando() -> None:
    """Con el servidor de verdad: el hilo se cerraba solo y la app no decía por qué no se podía entrar."""
    pytest.importorskip("uvicorn")
    from product_api import tailscale_app
    from tests.helpers_bot_local import wait_until

    async def app(_scope: Any, _receive: Any, _send: Any) -> None:
        raise AssertionError("nadie pide nada")

    listener = tailscale_app.TeamListener()
    with socket.create_server(("127.0.0.1", 0)) as busy:
        port = busy.getsockname()[1]
        assert listener.start(app, ip="127.0.0.1", port=port, allowed=True)
        assert wait_until(lambda: not listener.listening)
        assert listener.start(app, ip="127.0.0.1", port=port, allowed=True)
        assert listener.problem is not None and str(port) in listener.problem
        assert wait_until(lambda: not listener.listening)
    listener.start(app, ip="127.0.0.1", port=port, allowed=True)
    assert wait_until(lambda: tailscale_app.accepts_connections("127.0.0.1", port))
    assert not listener.lost() and listener.problem is None and listener.listening
    listener.stop()
    assert not listener.listening


def test_en_windows_una_conexion_cortada_no_cierra_el_puerto() -> None:
    """El bucle de serie de Windows deja de escuchar tras un WinError 64 (python/cpython#93821)."""
    pytest.importorskip("fastapi")
    from product_api.red import event_loop

    assert event_loop("win32") == "asyncio:SelectorEventLoop"
    assert event_loop("darwin") == event_loop("linux") == "auto"
    uvicorn = pytest.importorskip("uvicorn")
    loop = uvicorn.Config(object(), loop=event_loop("win32")).get_loop_factory()
    assert loop is asyncio.SelectorEventLoop


@pytest.mark.skipif(sys.platform.startswith("win"), reason="usa un programa falso de sh")
def test_un_aparato_con_tildes_se_lee_bien_en_windows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tailscale escribe en UTF-8 y Windows lo leía como cp1252: con «Í» o «Á» en un nombre decía que no responde."""
    pytest.importorskip("fastapi")
    from product_api import red, tailscale_app

    answer = {
        "BackendState": "Running",
        "Self": {"TailscaleIPs": ["100.64.0.2"], "DNSName": "mío.tail.ts.net."},
        "Peer": {"a": {"HostName": "PORTÁTIL DE MARÍA", "TailscaleIPs": ["100.64.0.1"], "Online": True}},
    }
    (tmp_path / "estado.json").write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
    program = tmp_path / "tailscale"
    program.write_text(f"#!/bin/sh\ncat '{tmp_path / 'estado.json'}'\n", encoding="utf-8")
    program.chmod(0o755)
    monkeypatch.setattr(red, "_tailscale_cmd", lambda: str(program))
    monkeypatch.setattr("locale.getencoding", lambda: "cp1252")
    monkeypatch.setattr("subprocess._text_encoding", lambda: "cp1252")
    status = red.tailscale_status()
    assert status is not None and [p.name for p in red.parse_status(status)[1]] == ["PORTÁTIL DE MARÍA"]
    out = tailscale_app.estado(platform="win32")
    assert out["sesion"] and out["nombre"] == "mío.tail.ts.net"


def test_otro_programa_en_ese_puerto_no_rompe_la_busqueda() -> None:
    """Si en un aparato de la red contesta algo que no es HTTP, «Buscar el bot» daba error 500."""
    pytest.importorskip("fastapi")
    from product_api import red

    with socket.create_server(("127.0.0.1", 0)) as server:

        def answer() -> None:
            conn, _ = server.accept()
            with conn:
                conn.recv(1024)
                conn.sendall(b"SSH-2.0-OpenSSH_9.6\r\n")

        thread = threading.Thread(target=answer, daemon=True)
        thread.start()
        assert red.probe("127.0.0.1", server.getsockname()[1]) is None
        thread.join(5)
