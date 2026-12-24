"""S26: conexiones y claves desde la app. Sin red real: la red y el llavero son falsos."""

from __future__ import annotations

import http.client as http_client
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from execution.settings import read_dotenv
from product_api.conexiones import ConexionError, ConexionesService


class FakeKeyring:
    def __init__(self, broken: bool = False) -> None:
        self.data: dict[tuple[str, str], str] = {}
        self.broken = broken

    def set_password(self, service: str, name: str, value: str) -> None:
        if self.broken:
            raise RuntimeError("sin llavero")
        self.data[(service, name)] = value

    def get_password(self, service: str, name: str) -> str | None:
        if self.broken:
            raise RuntimeError("sin llavero")
        return self.data.get((service, name))


def svc(tmp: Path, *, kr: Any = None, http: Any = None, connect: Any = None, env: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    return ConexionesService(
        tmp,
        keyring_module=kr,
        use_keyring=kr is not None,
        http_get=http,
        connect=connect,
        env={} if env is None else env,
    )


def test_get_put_y_puertos_de_dinero_real(tmp_path: Path) -> None:
    s = svc(tmp_path)
    assert s.get()["ibkr_puerto"] == 7497 and not (tmp_path / "conexiones.json").exists()
    out = s.put({"ibkr_puerto": 4002, "ibkr_cuenta": "du123", "ia": "ollama", "bot_donde": "local"})
    assert out["ibkr_cuenta"] == "DU123" and json.loads((tmp_path / "conexiones.json").read_text())["ia"] == "ollama"
    for port in (7496, 4001):
        with pytest.raises(ConexionError, match="dinero real"):
            s.put({"ibkr_puerto": port})
    for bad in (
        {"ibkr_cuenta": "U123"},
        {"ia": "gpt"},
        {"ollama_url": "ftp://x"},
        {"bot_donde": "luna"},
        {"ibkr_puerto": 0},
    ):
        with pytest.raises(ConexionError):
            s.put(bad)
    assert s.get()["ibkr_puerto"] == 4002  # lo inválido no se guardó


def test_secreto_en_llavero_y_nunca_se_devuelve(tmp_path: Path) -> None:
    kr, env = FakeKeyring(), dict[str, str]()
    s = svc(tmp_path, kr=kr, env=env)
    out = s.set_secret("FINNHUB_API_KEY", " abc123 ")
    assert out == {"guardado": True, "donde": "llavero"}
    assert kr.data[("AI Trader", "FINNHUB_API_KEY")] == "abc123" and env["FINNHUB_API_KEY"] == "abc123"
    assert not (tmp_path / ".env").exists()
    assert "abc123" not in json.dumps(s.estado())
    for name, value in (("OTRA", "x"), ("FINNHUB_API_KEY", ""), ("FINNHUB_API_KEY", "a\nb")):
        with pytest.raises(ConexionError):
            s.set_secret(name, value)


@pytest.mark.parametrize("kr", [None, FakeKeyring(broken=True)])
def test_secreto_sin_llavero_va_al_env_con_permisos(tmp_path: Path, kr: Any) -> None:
    (tmp_path / ".env").write_text("IBKR_PORT=7497\nFINNHUB_API_KEY=vieja\n", encoding="utf-8")
    s = svc(tmp_path, kr=kr)
    out = s.set_secret("FINNHUB_API_KEY", "nueva")
    assert out["donde"] == "env" and "aviso" in out and "nueva" not in json.dumps(out)
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "IBKR_PORT=7497\nFINNHUB_API_KEY=nueva\n"
    s.set_secret("ANTHROPIC_API_KEY", "sk-1")
    assert "ANTHROPIC_API_KEY=sk-1" in (tmp_path / ".env").read_text(encoding="utf-8")
    if sys.platform != "win32":
        assert stat.S_IMODE(os.stat(tmp_path / ".env").st_mode) == 0o600


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "cp1252", "utf-16"])
def test_guardar_una_clave_en_un_env_del_bloc_de_notas(tmp_path: Path, encoding: str) -> None:
    """Con una ñ guardada en la codificación antigua de Windows, guardar una clave desde la app daba error 500."""
    (tmp_path / ".env").write_text("IBKR_PORT=7497\n# contraseña de Sebastián\n", encoding=encoding)
    svc(tmp_path).set_secret("FINNHUB_API_KEY", "nueva")
    assert (tmp_path / ".env").read_text(encoding="utf-8").splitlines() == [
        "IBKR_PORT=7497", "# contraseña de Sebastián", "FINNHUB_API_KEY=nueva",
    ]  # fmt: skip


def test_una_clave_repetida_en_el_env_se_cambia_de_verdad(tmp_path: Path) -> None:
    """Se cambiaba la primera línea, pero al leer vale la última: seguía la de antes."""
    (tmp_path / ".env").write_text("FINNHUB_API_KEY=a\nIBKR_PORT=4002\nFINNHUB_API_KEY=b\n", encoding="utf-8")
    s = svc(tmp_path)
    s.set_secret("FINNHUB_API_KEY", "nueva")
    assert read_dotenv(tmp_path / ".env") == {"FINNHUB_API_KEY": "nueva", "IBKR_PORT": "4002"}
    assert (tmp_path / ".env").read_text(encoding="utf-8").count("FINNHUB_API_KEY") == 1


@pytest.mark.parametrize("value", ["normal", "con #almohadilla", '"entre comillas"', "a'b #c", "con=igual", "ñ€"])
def test_la_contrasena_guardada_se_lee_identica(tmp_path: Path, value: str) -> None:
    s = svc(tmp_path)
    s.set_secret("IBKR_PASSWORD", value)
    assert read_dotenv(tmp_path / ".env")["IBKR_PASSWORD"] == value
    with pytest.raises(ConexionError):  # mejor avisar que guardar otra cosa
        s.set_secret("IBKR_PASSWORD", """'a" #b""")


def test_borrar_la_cuenta_de_ibkr_vale_ya(tmp_path: Path) -> None:
    """El motor lanzado después seguía con la cuenta anterior hasta cerrar y abrir la app."""
    env: dict[str, str] = {}
    s = svc(tmp_path, env=env)
    s.put({"ibkr_cuenta": "DU123"})
    s.put({"ibkr_puerto": 4002})
    assert env["IBKR_ACCOUNT"] == "DU123"
    s.put({"ibkr_cuenta": ""})
    assert "IBKR_ACCOUNT" not in env and env["IBKR_PORT"] == "4002"


def test_carga_en_entorno_sin_pisar(tmp_path: Path) -> None:
    kr = FakeKeyring()
    kr.set_password("AI Trader", "ANTHROPIC_API_KEY", "del-llavero")
    kr.set_password("AI Trader", "FINNHUB_API_KEY", "del-llavero-2")
    env = {"FINNHUB_API_KEY": "ya-definida"}
    s = svc(tmp_path, kr=kr, env=env)
    s.put({"ibkr_puerto": 4002})
    env["IBKR_HOST"] = "10.0.0.5"
    assert s.load_into_env() == ["ANTHROPIC_API_KEY"]
    assert env["ANTHROPIC_API_KEY"] == "del-llavero" and env["FINNHUB_API_KEY"] == "ya-definida"
    assert env["IBKR_PORT"] == "4002" and env["IBKR_HOST"] == "10.0.0.5"


def test_estado(tmp_path: Path) -> None:
    s = svc(tmp_path, kr=FakeKeyring())
    assert s.estado()["completo"] is False and s.estado()["faltan"] == ["bot"]
    s.put({"bot_donde": "local"})
    assert s.estado()["faltan"] == ["ia"]  # claude elegida sin clave
    s.set_secret("ANTHROPIC_API_KEY", "k")
    assert s.estado() == {"completo": True, "faltan": [], "secretos": s.estado()["secretos"]}
    s.put({"bot_donde": "equipo"})
    assert s.estado()["completo"] is True


def test_probar_una_direccion_rara_lo_dice_y_no_da_error(tmp_path: Path) -> None:
    def http(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        if "puerto" in url:
            raise http_client.InvalidURL("nonnumeric port: 'puerto'")
        return 200, '{"models": null}'

    s = svc(tmp_path, http=http)
    s.put({"ollama_url": "http://localhost:puerto"})
    assert s.probar("ollama")["ok"] is False and "No se pudo conectar" in s.probar("ollama")["mensaje"]
    s.put({"ollama_url": "http://localhost:11434"})
    assert "ningún modelo" in s.probar("ollama")["mensaje"]


def test_probar_con_red_simulada(tmp_path: Path) -> None:
    calls: list[str] = []

    def http(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        calls.append(url)
        assert timeout <= 10
        if "anthropic" in url:
            return (200, "{}") if headers.get("x-api-key") == "bueno" else (401, "")
        if "11434" in url:
            return 200, json.dumps({"models": [{"name": "llama3.1"}]})
        if "finnhub" in url:
            return 200, "{}"
        return 200, '{"Error Message": "invalid"}'

    up = {"ok": True}

    def connect(host: str, port: int, timeout: float) -> None:
        if not up["ok"]:
            raise ConnectionRefusedError()

    s = svc(tmp_path, kr=FakeKeyring(), http=http, connect=connect)
    assert s.probar("claude")["ok"] is False and "Falta" in s.probar("claude")["mensaje"]
    s.set_secret("ANTHROPIC_API_KEY", "malo")
    assert s.probar("claude") == {"ok": False, "mensaje": "La clave no es válida o no tiene permiso."}
    s.set_secret("ANTHROPIC_API_KEY", "bueno")
    assert s.probar("claude")["ok"] is True
    assert s.probar("ollama")["ok"] is True and "1 modelo" in s.probar("ollama")["mensaje"]
    assert s.probar("finnhub")["ok"] is False
    s.set_secret("FINNHUB_API_KEY", "f")
    assert s.probar("finnhub")["ok"] is True
    s.set_secret("ALPHAVANTAGE_API_KEY", "a")
    assert s.probar("alphavantage") == {"ok": False, "mensaje": "Alpha Vantage no reconoce la clave."}
    assert s.probar("ibkr")["ok"] is True
    up["ok"] = False
    assert s.probar("ibkr")["ok"] is False and "paper" in s.probar("ibkr")["mensaje"]
    with pytest.raises(ConexionError):
        s.probar("nada")
    assert all(
        u.startswith(("https://api.anthropic", "http://localhost", "https://finnhub", "https://www.alpha"))
        for u in calls
    )


def test_ollama_caido(tmp_path: Path) -> None:
    def http(url: str, headers: dict[str, str], timeout: float) -> tuple[int, str]:
        raise ConnectionRefusedError()

    r = svc(tmp_path, http=http).probar("ollama")
    assert r["ok"] is False and "Ollama no responde" in r["mensaje"]


# --- rutas ----------------------------------------------------------------------------------------------------


def client(tmp: Path):  # type: ignore[no-untyped-def]
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from product_api.app import ApiSettings, create_app

    st = ApiSettings(state_dir=tmp, journal_path=tmp / "j.jsonl", runs_dir=tmp / "runs", token="t" * 20)
    service = svc(tmp / "home", kr=FakeKeyring(), http=lambda u, h, t: (200, "{}"), connect=lambda h, p, t: None)
    return TestClient(create_app(st, conexiones_service=service))


H = {"Authorization": "Bearer " + "t" * 20}


def test_rutas(tmp_path: Path) -> None:
    c = client(tmp_path)
    assert c.get("/conexiones").status_code == 401
    assert c.get("/conexiones", headers=H).json()["ibkr_puerto"] == 7497
    r = c.put("/conexiones", json={"ibkr_puerto": 7496}, headers=H)
    assert r.status_code == 422 and "dinero real" in r.json()["detail"]
    assert (
        c.put("/conexiones", json={"ibkr_puerto": 4002, "bot_donde": "local"}, headers=H).json()["ibkr_puerto"] == 4002
    )
    r = c.put("/conexiones/secretos", json={"nombre": "ANTHROPIC_API_KEY", "valor": "sk-secreto"}, headers=H)
    assert r.json() == {"guardado": True, "donde": "llavero"} and "sk-secreto" not in r.text
    assert c.put("/conexiones/secretos", json={"nombre": "X", "valor": "v"}, headers=H).status_code == 422
    assert c.get("/conexiones/estado", headers=H).json()["completo"] is True
    assert c.post("/conexiones/probar/claude", headers=H).json()["ok"] is True
    assert c.post("/conexiones/probar/ibkr", headers=H).json()["ok"] is True
    assert c.post("/conexiones/probar/otro", headers=H).status_code == 422


def test_guardar_el_puerto_se_aplica_ya_sin_reiniciar(tmp_path: Path) -> None:
    """El gestor del motor lee IBKR_PORT del entorno: lo guardado en el asistente manda al momento.

    En la Surface, el motor siguió buscando el 7497 tras cambiar a 4002 hasta reiniciar la app.
    """
    env = {"IBKR_PORT": "7497"}
    s = svc(tmp_path, env=env)
    s.put({"ibkr_puerto": 4002, "ibkr_cuenta": "dur933797"})
    assert env["IBKR_PORT"] == "4002"
    assert env["IBKR_ACCOUNT"] == "DUR933797"


def test_preparar_el_gateway_sigue_valiendo_al_reabrir_la_app(tmp_path: Path) -> None:
    """«Preparar IBC» ponía el 4002 en el .env, pero al abrir la app mandaba el 7497 guardado por el asistente."""
    s = svc(tmp_path, env={})
    s.put({"bot_donde": "local"})  # el asistente lo guarda todo, con el puerto de TWS
    s.set_env_value("IBKR_PORT", "4002")
    s.set_env_value("IBKR_ACCOUNT", "DU123")
    env: dict[str, str] = {}
    svc(tmp_path, env=env).load_into_env()  # la app se cierra y se vuelve a abrir
    assert (env["IBKR_PORT"], env["IBKR_ACCOUNT"]) == ("4002", "DU123")


@pytest.mark.parametrize("en_entorno", [True, False])
def test_guardar_otro_dato_no_cambia_el_ibkr_que_ya_usa_el_motor(tmp_path: Path, en_entorno: bool) -> None:
    """Tras «Traer mi bot» el .env dice 4002; elegir «este ordenador» en el asistente ponía el 7497 de fábrica."""
    values = {"IBKR_HOST": "10.0.0.5", "IBKR_PORT": "4002", "IBKR_ACCOUNT": "du123"}
    env = dict(values) if en_entorno else {}
    if not en_entorno:
        (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in values.items()), encoding="utf-8")
    s = svc(tmp_path, env=env)
    saved = s.put({"bot_donde": "local"})
    assert (saved["ibkr_host"], saved["ibkr_puerto"], saved["ibkr_cuenta"]) == ("10.0.0.5", 4002, "DU123")
    assert (env["IBKR_HOST"], env["IBKR_PORT"], env["IBKR_ACCOUNT"]) == ("10.0.0.5", "4002", "DU123")


def test_un_ibkr_de_dinero_real_en_el_env_no_se_propone_ni_impide_guardar(tmp_path: Path) -> None:
    s = svc(tmp_path, env={"IBKR_PORT": "7496", "IBKR_ACCOUNT": "U123", "IBKR_HOST": "a b"})
    data = s.put({"bot_donde": "local"})
    assert (data["ibkr_host"], data["ibkr_puerto"], data["ibkr_cuenta"]) == ("127.0.0.1", 7497, "")
