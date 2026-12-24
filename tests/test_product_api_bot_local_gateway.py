"""Tests de IB Gateway + IBC desde la app (S39, ``product_api/gateway_local.py``). Sin red ni procesos reales."""

from __future__ import annotations

import io
import itertools
import zipfile
from pathlib import Path
from typing import Any

import pytest

from product_api import gateway_local as gl
from tests.helpers_bot_local import FakePopen, wait_until

START_BAT = (
    "@echo off\nset TWS_MAJOR_VRSN=1019\nset IBC_INI=%IBC_PATH%\\config.ini\nset TRADING_MODE=\n"
    "set TWOFA_TIMEOUT_ACTION=exit\nset IBC_PATH=C:\\IBC\nset TWS_PATH=C:\\Jts\nrem fin\n"
)


def make_zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    return buf.getvalue()


IBC_ZIP = make_zip({"StartGateway.bat": START_BAT, "config.ini": "IbLoginId=edemo\nIbPassword=\nTradingMode=live\n"})
RELEASE = {
    "tag_name": "3.23.0",
    "assets": [
        {"name": "IBCLinux-3.23.0.zip", "browser_download_url": gl.IBC_ASSET_PREFIX + "3.23.0/IBCLinux-3.23.0.zip"},
        {"name": "IBCWin-3.23.0.zip", "browser_download_url": gl.IBC_ASSET_PREFIX + "3.23.0/IBCWin-3.23.0.zip"},
    ],
}


def manager(
    tmp_path: Path, *, secrets: dict[str, str] | None = None, gateway_version: str | None = "1037", **kw: Any
) -> tuple[gl.GatewayManager, Any, Any]:
    local = tmp_path / "local"
    env = {"LOCALAPPDATA": str(local), "USERPROFILE": str(tmp_path / "u")}
    if gateway_version:
        (tmp_path / "jts").mkdir(exist_ok=True)
    stored = dict(secrets or {})
    env_written: dict[str, str] = {}
    mgr = gl.GatewayManager(
        tmp_path / "home",
        get_secret=stored.get,
        set_env=env_written.__setitem__,
        platform="win32",
        env=env,
        fetch_json=lambda _u: RELEASE,
        download=lambda _u: IBC_ZIP,
        port_open=lambda _h, _p: False,
        poll=0.01,
        **kw,
    )
    return mgr, env_written, local


def with_gateway(monkeypatch: pytest.MonkeyPatch, version: str | None = "1037") -> None:
    monkeypatch.setattr(
        gl,
        "detect_gateway",
        lambda *_a, **_k: {"version": version, "ruta": "x", "tws_path": r"C:\Jts"} if version else None,
    )


def test_detecta_la_version_mas_nueva(tmp_path: Path) -> None:
    for v in ("1019", "1037", "abc"):
        (tmp_path / "Jts" / "ibgateway" / v).mkdir(parents=True)
    found = gl.detect_gateway("linux", {"HOME": str(tmp_path)})
    assert found and found["version"] == "1037"
    assert gl.detect_gateway("linux", {"HOME": str(tmp_path / "vacio")}) is None


def test_detecta_gateway_en_mac(tmp_path: Path) -> None:
    (tmp_path / "Applications" / "IB Gateway 10.37").mkdir(parents=True)
    found = gl.detect_gateway("darwin", {"HOME": str(tmp_path)})
    assert found and found["version"] == "1037"


def test_pick_asset_por_sistema_y_solo_del_repo_oficial() -> None:
    assert gl.pick_asset(RELEASE, "win32")[0] == "IBCWin-3.23.0.zip"
    assert gl.pick_asset(RELEASE, "linux")[0].startswith("IBCLinux")
    evil = {"assets": [{"name": "IBCWin-1.zip", "browser_download_url": "https://evil.example/IBCWin-1.zip"}]}
    with pytest.raises(gl.GatewayError, match="oficial"):
        gl.pick_asset(evil, "win32")
    with pytest.raises(gl.GatewayError, match="No encuentro"):
        gl.pick_asset({"assets": []}, "win32")


def test_zip_slip_rechazado(tmp_path: Path) -> None:
    with pytest.raises(gl.GatewayError, match="no seguras"):
        gl.safe_extract(make_zip({"../fuera.txt": "x"}), tmp_path / "ibc")
    assert not (tmp_path / "fuera.txt").exists()


def test_preparar_descarga_ibc_y_escribe_ini_paper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with_gateway(monkeypatch)
    mgr, env_written, local = manager(tmp_path, secrets={"IBKR_USUARIO": "carlos_paper", "IBKR_PASSWORD": "s3cr3t"})
    out = mgr.configure(account="dur123")
    assert out["configurado"]
    ibc = local / "AI Trader" / "ibc"
    ini = (ibc / gl.INI_NAME).read_text(encoding="utf-8")
    assert "IbLoginId=carlos_paper" in ini and "TradingMode=paper" in ini and "OverrideTwsApiPort=4002" in ini
    assert "TradingMode=live" not in ini
    bat = (ibc / "StartGateway.bat").read_text(encoding="ascii")
    assert "TWS_MAJOR_VRSN=1037" in bat and "TRADING_MODE=paper" in bat and str(ibc / gl.INI_NAME) in bat
    assert env_written == {"IBKR_HOST": "127.0.0.1", "IBKR_PORT": "4002", "IBKR_ACCOUNT": "DUR123"}
    assert "s3cr3t" not in str(mgr.estado())  # la contraseña nunca sale en el estado


def test_preparar_pide_lo_que_falta(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with_gateway(monkeypatch)
    mgr, _, _ = manager(tmp_path)
    with pytest.raises(gl.GatewayError, match="Faltan"):
        mgr.configure()
    with pytest.raises(gl.GatewayError, match="paper"):
        mgr.configure("u", "p", "U1234567")  # cuenta real
    with_gateway(monkeypatch, None)
    with pytest.raises(gl.GatewayError, match="no está instalado"):
        mgr.configure("u", "p")


def test_reutiliza_el_ibc_del_preparador_de_la_surface(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with_gateway(monkeypatch)
    mgr, _, local = manager(tmp_path, secrets={"IBKR_USUARIO": "u", "IBKR_PASSWORD": "p"})
    legacy = local / "IBC"
    legacy.mkdir(parents=True)
    (legacy / "StartGateway.bat").write_text(START_BAT, encoding="ascii")
    (legacy / "config.ini").write_text("IbLoginId=\n", encoding="utf-8")
    assert mgr.ibc_dir() == legacy
    assert mgr.install_ibc()["descargado"] is False  # no pisa lo que ya había
    mgr.configure()
    assert (legacy / gl.INI_NAME).exists()


def test_arranca_y_para_gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with_gateway(monkeypatch)
    popen = FakePopen([None])
    mgr, _, _ = manager(tmp_path, secrets={"IBKR_USUARIO": "u", "IBKR_PASSWORD": "p"}, popen=popen)
    with pytest.raises(gl.GatewayError, match="Falta preparar"):
        mgr.start()
    mgr.configure()
    mgr.start()
    assert wait_until(lambda: bool(popen.calls))
    assert popen.calls[0][:2] == ["cmd.exe", "/c"] and popen.calls[0][-1] == "/INLINE"
    assert wait_until(lambda: mgr.estado()["estado"] == "iniciando")
    mgr.stop()
    assert popen.procs[0].terminated and mgr.estado()["estado"] == "parado"


def test_no_arranca_si_el_ini_no_es_paper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with_gateway(monkeypatch)
    mgr, _, _ = manager(tmp_path, secrets={"IBKR_USUARIO": "u", "IBKR_PASSWORD": "p"}, popen=FakePopen([None]))
    mgr.configure()
    mgr.ini.write_text("TradingMode=live\nOverrideTwsApiPort=4001\n", encoding="utf-8")
    with pytest.raises(gl.GatewayError, match="paper"):
        mgr.start()
    mgr.ini.write_text("TradingMode=paper\nOverrideTwsApiPort=4001\n", encoding="utf-8")
    with pytest.raises(gl.GatewayError, match="dinero real"):
        mgr.start()


def test_estado_da_enlace_pasos_y_aviso_2fa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with_gateway(monkeypatch, None)
    mgr, _, _ = manager(tmp_path)
    est = mgr.estado()
    assert est["instalado"] is False and est["url_descarga"].startswith("https://www.interactivebrokers.com")
    assert est["pasos"] and "IBKR Mobile" in est["aviso_2fa"] and est["puerto"] == 4002


def test_script_incompatible_se_explica() -> None:
    with pytest.raises(gl.GatewayError, match="script de arranque"):
        gl.patch_start_script("echo hola\n", version="1037", ibc_dir=Path("x"), tws_path="y", ini=Path("z.ini"))


def test_no_lanza_otro_gateway_si_el_puerto_ya_responde(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with_gateway(monkeypatch)
    popen = FakePopen([None])
    mgr, _, _ = manager(tmp_path, secrets={"IBKR_USUARIO": "u", "IBKR_PASSWORD": "p"}, popen=popen)
    mgr.configure()
    mgr._port_open = lambda _h, _p: True
    estado = mgr.start()
    assert estado["estado"] == "conectado"
    assert wait_until(lambda: "se vigila" in mgr.supervisor.status()["detalle"])
    assert not popen.calls
    mgr.stop()


def test_si_se_cierra_el_gateway_que_ya_estaba_abierto_se_lanza_otro(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tras actualizar la app, el Gateway de antes seguía abierto y nadie lo vigilaba: si se cerraba, el motor se
    quedaba esperando a IBKR hasta que una persona pulsara Arrancar."""
    with_gateway(monkeypatch)
    popen = FakePopen([None])
    ticks = itertools.count(0.0, 100.0)
    mgr, _, _ = manager(
        tmp_path,
        secrets={"IBKR_USUARIO": "u", "IBKR_PASSWORD": "p"},
        popen=popen,
        relaunch_after=0.0,
        clock=lambda: next(ticks),
    )
    mgr.configure()
    up = [True]
    mgr._port_open = lambda _h, _p: up[0]
    mgr.supervisor.spec.stuck_check_every = 0.001
    mgr.start()
    assert wait_until(lambda: "se vigila" in mgr.supervisor.status()["detalle"])
    up[0] = False
    assert wait_until(lambda: len(popen.calls) == 1)
    assert popen.calls[0][:2] == ["cmd.exe", "/c"]
    mgr.stop()


def test_gateway_vivo_sin_abrir_el_puerto_se_relanza(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 16-12: atascado en «Unrecognized Username or Password» con el proceso vivo y el 4002 cerrado.
    with_gateway(monkeypatch)
    popen = FakePopen([None, None])
    ticks = itertools.count(0.0, 100.0)
    mgr, _, _ = manager(
        tmp_path,
        secrets={"IBKR_USUARIO": "u", "IBKR_PASSWORD": "p"},
        popen=popen,
        relaunch_after=0.0,
        stuck_backoff=(0.0,),
        clock=lambda: next(ticks),
    )
    mgr.configure()
    mgr.start()
    assert wait_until(lambda: len(popen.calls) >= 2)
    assert popen.procs[0].terminated and "sin dar servicio" in mgr.log.read_text(encoding="utf-8")
    mgr.stop()


def _ibc_log(folder: Path, name: str, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / name
    f.write_text(text, encoding="utf-8")
    return f


def test_contrasena_rechazada_se_lee_del_ultimo_arranque_de_ibc(tmp_path: Path) -> None:
    logs = tmp_path / "Logs"
    assert not gl.ibc_login_rejected([logs])  # sin diagnóstico: no se sabe, no cuenta
    rejected = "Starting IBC version 3.24.2\nIBC: detected dialog entitled: Unrecognized Username or Password\n"
    throttled = "Starting IBC version 3.24.2\nIBC: detected frame entitled: Authenticating (trying for another 18 s)\n"
    f = _ibc_log(logs, "IBC-3.24.2_GATEWAY-1053_MONDAY.txt", rejected)
    assert gl.ibc_login_rejected([logs])
    f.write_text(rejected + throttled, encoding="utf-8")  # el rechazo era de un arranque anterior
    assert not gl.ibc_login_rejected([tmp_path / "otra", logs])


def test_el_diagnostico_mas_reciente_manda(tmp_path: Path) -> None:
    import os

    logs = tmp_path / "Logs"
    old = _ibc_log(logs, "IBC-a_SUNDAY.txt", "Starting IBC version\nUnrecognized Username or Password\n")
    _ibc_log(logs, "IBC-a_MONDAY.txt", "Starting IBC version\nAuthenticating...\n")
    os.utime(old, (1, 1))
    assert not gl.ibc_login_rejected([logs])


def test_gateway_atascado_en_authenticating_no_gasta_el_tope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 21-12: IBKR frenó los inicios de sesión de 00:07 a 01:45 y los 3 relanzamientos se gastaron en 33 min.
    with_gateway(monkeypatch)
    popen = FakePopen([None] * 6)
    ticks = itertools.count(0.0, 100.0)
    mgr, _, local = manager(
        tmp_path,
        secrets={"IBKR_USUARIO": "u", "IBKR_PASSWORD": "p"},
        popen=popen,
        relaunch_after=0.0,
        stuck_backoff=(0.0,),
        clock=lambda: next(ticks),
    )
    _ibc_log(local / "IBC" / "Logs", "IBC-x.txt", "Starting IBC version\nAuthenticating...\n")
    mgr.configure()
    mgr.start()
    assert wait_until(lambda: len(popen.calls) >= 5)  # más que el tope de 3: el freno de IBKR no cuenta
    assert mgr.supervisor.status()["estado"] != "necesita_persona"
    assert "no cuenta para el tope" in mgr.log.read_text(encoding="utf-8")
    mgr.stop()
