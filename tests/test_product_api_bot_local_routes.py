"""S39: rutas ``/bot-local`` (necesitan fastapi; en CI sí lo hay). Procesos y red falsos."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from product_api import tailscale_app  # noqa: E402
from product_api.app import ApiSettings, create_app  # noqa: E402
from product_api.bot_local import BotLocalService, KeepAwake  # noqa: E402
from product_api.bot_local_routes import BotLocalHub  # noqa: E402
from product_api.conexiones import ConexionesService  # noqa: E402
from product_api.gateway_local import GatewayManager  # noqa: E402
from product_api.notificaciones import NtfyConfig  # noqa: E402
from tests.helpers_bot_local import FakePopen, wait_until  # noqa: E402

H = {"Authorization": "Bearer " + "t" * 20}


def make(tmp: Path, popen: FakePopen) -> tuple[TestClient, BotLocalHub]:
    home = tmp / "home"
    cons = ConexionesService(home, use_keyring=False, env={})
    service = BotLocalService(
        home,
        popen=popen,
        keep_awake=KeepAwake(platform="linux", which=lambda _p: None),
        ibkr_address=lambda _h: ("127.0.0.1", 4002),
        port_open=lambda _h, _p: True,
        poll=0.01,
    )
    gateway = GatewayManager(
        home,
        get_secret=cons.get_secret,
        set_env=cons.set_env_value,
        platform="linux",
        env={"HOME": str(tmp / "u")},
        popen=popen,
        port_open=lambda _h, _p: False,
    )
    hub = BotLocalHub(
        home,
        cons,
        service=service,
        gateway=gateway,
        tailscale=lambda **kw: tailscale_app.estado(platform="linux", find=lambda: None, **kw),
    )
    st = ApiSettings(state_dir=tmp, journal_path=tmp / "j.jsonl", runs_dir=tmp / "runs", token="t" * 20)
    return TestClient(create_app(st, conexiones_service=cons, bot_local_hub=hub)), hub


def test_la_configuracion_sabe_desde_cuando_corre_el_motor(tmp_path: Path) -> None:
    """Para no pedir «Reinicia el motor» cuando el que corre ya arrancó después del cambio."""
    popen = FakePopen([None])
    c, hub = make(tmp_path, popen)
    service = c.app.state.config_bot  # type: ignore[attr-defined]
    assert service.engine_since() is None  # nadie lo ha arrancado: no se sabe si corre otro fuera de la app
    before = datetime.now(UTC) - timedelta(seconds=1)
    hub.service.start_motor()
    assert wait_until(lambda: hub.service.motor_status()["pid"] is not None)
    assert before <= service.engine_since() <= datetime.now(UTC)
    hub.service.stop_motor()
    assert service.engine_since() is None


def test_estado_requiere_token_y_motor_arranca_y_para(tmp_path: Path) -> None:
    popen = FakePopen([None])
    c, hub = make(tmp_path, popen)
    assert c.get("/bot-local/estado").status_code == 401
    est: dict[str, Any] = c.get("/bot-local/estado", headers=H).json()
    assert est["motor"]["estado"] == "parado" and est["gateway"]["puerto"] == 4002
    assert c.post("/bot-local/motor/arrancar", headers=H).status_code == 200
    assert wait_until(lambda: len(popen.calls) == 1)
    assert c.post("/bot-local/motor/reiniciar", headers=H).status_code == 200
    assert c.post("/bot-local/motor/parar", headers=H).json()["estado"] == "parado"
    assert c.post("/bot-local/motor/borrar", headers=H).status_code == 404
    assert isinstance(c.get("/bot-local/motor/log", headers=H).json()["lineas"], list)
    hub.shutdown()


def test_config_persistente_y_validada(tmp_path: Path) -> None:
    c, _ = make(tmp_path, FakePopen([]))
    r = c.put("/bot-local/config", json={"activo": True, "panel_equipo": True}, headers=H)
    assert r.json()["config"]["activo"] is True
    assert c.get("/bot-local/estado", headers=H).json()["activo"] is True
    assert c.put("/bot-local/config", json={"activo": "quizá"}, headers=H).status_code == 422


def test_solo_late_el_ordenador_que_lleva_el_bot(tmp_path: Path) -> None:
    """Otro ordenador con la app y el mismo tema de ntfy taparía que el del bot se ha apagado."""
    c, _ = make(tmp_path, FakePopen([]))
    notifier = c.app.state.notifier  # type: ignore[attr-defined]
    sent: list[str] = []
    notifier.config = NtfyConfig(topic="ai-trader-test-123456")
    notifier.send = lambda _config, message: sent.append(message.title)
    assert not notifier.beat()
    c.put("/bot-local/config", json={"activo": True}, headers=H)
    assert notifier.beat() and sent == ["El ordenador del bot no da señal"]


def test_gateway_sin_instalar_da_enlace_y_no_arranca(tmp_path: Path) -> None:
    c, _ = make(tmp_path, FakePopen([]))
    gw = c.get("/bot-local/gateway", headers=H).json()
    assert gw["instalado"] is False and gw["url_descarga"].startswith("https://")
    assert c.post("/bot-local/gateway/preparar", json={}, headers=H).status_code == 422
    assert c.post("/bot-local/gateway/arrancar", headers=H).status_code == 422


def test_tailscale_e_importar(tmp_path: Path) -> None:
    c, _ = make(tmp_path, FakePopen([]))
    assert c.get("/bot-local/tailscale", headers=H).json()["instalado"] is False
    old = tmp_path / "old"
    (old / "engine_state").mkdir(parents=True)
    (old / ".env").write_text("IBKR_PORT=4002\n", encoding="utf-8")
    r = c.post("/bot-local/importar", json={"carpeta": str(old)}, headers=H)
    assert r.status_code == 200 and ".env" in r.json()["copiados"]
    assert (old / ".env").exists()  # el origen no se toca
    assert c.post("/bot-local/importar", json={"carpeta": str(tmp_path / "nada")}, headers=H).status_code == 422


def test_instalar_solo_desde_este_ordenador_y_estado(tmp_path: Path) -> None:
    client, hub = make(tmp_path, FakePopen([None]))
    hub.gateway.installer.start = lambda: {"fase": "listo", "progreso": 100}  # type: ignore[method-assign]
    ok = client.post("/bot-local/gateway/instalar", headers=H)
    assert ok.status_code == 200 and ok.json()["fase"] == "listo" and "programa" in ok.json()
    assert client.get("/bot-local/gateway/instalar/estado", headers=H).status_code == 200
    ts = client.get("/bot-local/tailscale/instalar/estado", headers=H)
    assert ts.status_code == 200 and ts.json()["fase"] == "inactivo"
    remote = TestClient(client.app, client=("100.64.0.9", 5000))
    assert remote.post("/bot-local/gateway/instalar", headers=H).status_code == 403
    assert remote.post("/bot-local/tailscale/instalar", headers=H).status_code == 403
