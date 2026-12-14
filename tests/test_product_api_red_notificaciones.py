"""S28: encontrar el bot por Tailscale y avisos al móvil con ntfy (sin red: Tailscale y ntfy falsos)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from product_api import notificaciones as nt
from product_api import red

STATUS: dict[str, Any] = {
    "Self": {"HostName": "mac-carlos", "TailscaleIPs": ["100.64.0.2", "fd7a::2"]},
    "Peer": {
        "a": {"HostName": "surface", "TailscaleIPs": ["100.64.0.1"], "OS": "windows", "Online": True},
        "b": {"HostName": "movil", "TailscaleIPs": ["100.64.0.3"], "OS": "iOS", "Online": True},
        "c": {"HostName": "viejo", "TailscaleIPs": ["100.64.0.9"], "OS": "linux", "Online": False},
    },
}


def test_tailscale_encuentra_solo_los_aparatos_con_ai_trader() -> None:
    probed: list[str] = []

    def prober(ip: str, port: int) -> dict[str, Any] | None:
        probed.append(ip)
        return {"app": "ai-trader", "version": "0.0.1"} if ip == "100.64.0.1" else None

    out = red.discover(STATUS, prober=prober)
    assert out["mi_ip"] == "100.64.0.2" and out["encendidos"] == 2
    assert sorted(probed) == ["100.64.0.1", "100.64.0.3"]  # el apagado no se prueba
    assert out["servidores"] == [
        {
            "nombre": "surface",
            "ip": "100.64.0.1",
            "sistema": "windows",
            "url": "http://100.64.0.1:8765",
            "version": "0.0.1",
        }
    ]
    assert out["ayuda"] is None


def test_tailscale_sin_servidor_o_apagado_explica_que_hacer() -> None:
    none = red.discover(STATUS, prober=lambda ip, port: None)
    assert none["servidores"] == [] and "--host 100.64.0.2" in none["ayuda"]
    off = red.discover(None)
    assert off["tailscale"] is False and "tailscale.com/download" in off["ayuda"]
    assert red.tailscale_status(lambda args: "no es json") is None
    assert red.tailscale_status(lambda args: json.dumps(STATUS)) == STATUS


def test_hola_es_publica_y_tailscale_pide_token(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from product_api.app import ApiSettings, create_app

    app = create_app(ApiSettings(state_dir=tmp_path, journal_path=tmp_path / "j.jsonl", token="x"))
    c = TestClient(app)
    hola = c.get("/hola")
    assert hola.status_code == 200 and set(hola.json()) == {"app", "version"}  # nada de cuentas ni usuarios
    assert c.get("/tailscale").status_code == 401
    assert c.get("/notificaciones").status_code == 401
    assert c.get("/notificaciones", headers={"Authorization": "Bearer x"}).json()["movil"] is False

    small = FastAPI()
    red.add_routes(small, [], version="9", status=lambda: STATUS, prober=lambda ip, port: None)
    assert TestClient(small).get("/tailscale").json()["encendidos"] == 2


def entries() -> list[dict[str, Any]]:
    return [
        {
            "tipo": "fill",
            "at": "2026-12-14T15:00:00+00:00",
            "simbolo": "SPY",
            "quantity": 10,
            "price": 600.5,
            "costs": 1,
        },
        {
            "tipo": "decision",
            "at": "2026-12-14T15:05:00+00:00",
            "simbolo": "QQQ",
            "verdict": {"decision": "block", "reasons": ["pérdida del día"], "proposal": {"direction": "long"}},
        },
        {
            "tipo": "decision",
            "at": "2026-12-14T15:06:00+00:00",
            "simbolo": "QQQ",
            "verdict": {"decision": "approve", "reasons": [], "proposal": {"direction": "long"}},
        },
        {"tipo": "note", "at": "2026-12-14T15:10:00+00:00", "simbolo": None, "mensaje": "Error en el paso: sin IBKR"},
        {"tipo": "note", "at": "2026-12-14T15:11:00+00:00", "simbolo": None, "mensaje": "datos: todo bien"},
    ]


def test_mensajes_de_operaciones_bloqueos_y_errores() -> None:
    msgs = nt.messages_from_entries(entries())
    assert [m.title for m in msgs] == ["Operación: Compra SPY", "Bloqueada por riesgo: QQQ", "Aviso del motor"]
    assert "pérdida del día" in msgs[1].body and msgs[2].priority == "high"


def test_cada_aviso_sale_una_vez_y_al_encender_no_llega_el_historial(tmp_path: Path) -> None:
    sent: list[nt.Message] = []
    data = entries()
    notifier = nt.Notifier(
        nt.NtfyConfig("tema-secreto-123"), lambda: data, tmp_path / "n.json", lambda c, m: sent.append(m)
    )
    notifier.prime()
    assert notifier.run_once() == 0 and sent == []
    data.append({"tipo": "fill", "at": "2026-12-14T16:00:00+00:00", "simbolo": "GLD", "quantity": -3, "price": 250})
    assert notifier.run_once() == 1 and sent[-1].title == "Operación: Venta GLD"
    assert notifier.run_once() == 0  # no se repite


def test_muchos_avisos_se_resumen_y_un_fallo_de_red_no_lanza(tmp_path: Path) -> None:
    sent: list[nt.Message] = []
    many = [
        {"tipo": "fill", "at": f"2026-12-14T15:{i:02d}:00+00:00", "simbolo": "SPY", "quantity": 1, "price": 1}
        for i in range(15)
    ]
    notifier = nt.Notifier(
        nt.NtfyConfig("tema-secreto-123"), lambda: many, tmp_path / "n.json", lambda c, m: sent.append(m)
    )
    assert notifier.run_once() == 1 and sent[0].key == "resumen" and "15 avisos" in sent[0].body

    def broken(c: nt.NtfyConfig, m: nt.Message) -> None:
        raise OSError("sin red")

    many.append({"tipo": "fill", "at": "2026-12-14T17:00:00+00:00", "simbolo": "SPY", "quantity": 1, "price": 1})
    failing = nt.Notifier(nt.NtfyConfig("tema-secreto-123"), lambda: many, tmp_path / "n.json", broken)
    assert failing.run_once() == 0 and failing.last_error and "sin red" in failing.last_error


def test_config_ntfy_apagada_por_defecto_y_validada() -> None:
    assert not nt.NtfyConfig.from_env({}).enabled
    assert nt.NtfyConfig.from_env({"NTFY_TEMA": "ai-trader-xyz-2026"}).server == "https://ntfy.sh"
    with pytest.raises(ValueError):
        nt.NtfyConfig.from_env({"NTFY_TEMA": "corto"})
    with pytest.raises(ValueError):
        nt.NtfyConfig.from_env({"NTFY_TEMA": "ai-trader-xyz-2026", "NTFY_SERVIDOR": "http://inseguro"})
    off = nt.Notifier(nt.NtfyConfig(), lambda: entries(), Path("/nonexistent/x.json"), lambda c, m: None)
    assert off.run_once() == 0
