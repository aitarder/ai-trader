"""S42: instalar IB Gateway y Tailscale desde la app. Descargas y procesos falsos (sin red ni instaladores)."""

from __future__ import annotations

import http.client
import io
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from product_api import gateway_local as gl
from product_api import tailscale_app as ta
from product_api.instalar_app import Installer, InstallError, InstallSpec, check_url

HOSTS = frozenset({"descargas.ejemplo.com"})


class FakeRes:
    def __init__(self, data: bytes, url: str = "https://descargas.ejemplo.com/a.exe") -> None:
        self._io, self._url = io.BytesIO(data), url
        self.headers = {"Content-Length": str(len(data))}

    def read(self, n: int) -> bytes:
        return self._io.read(n)

    def geturl(self) -> str:
        return self._url

    def close(self) -> None:
        pass


class FakeProc:
    def __init__(self, code: int | None = 0) -> None:
        self.code = code

    def poll(self) -> int | None:
        return self.code


def spec(min_bytes: int = 10) -> InstallSpec:
    return InstallSpec(
        nombre="Prueba",
        url="https://descargas.ejemplo.com/a.exe",
        archivo="a.exe",
        min_bytes=min_bytes,
        hosts=HOSTS,
        lanzar=lambda p: [str(p), "-q"],
        ventana="Pulsa Sí.",
    )


def installer(tmp: Path, res: FakeRes, detected: list[bool], launched: list[Any], **kw: Any) -> Installer:
    def detect() -> bool:
        return detected.pop(0) if len(detected) > 1 else detected[0]

    def launch(cmd: list[str]) -> FakeProc:
        launched.append(cmd)
        return FakeProc()

    return Installer(
        kw.pop("spec", spec()),
        folder=tmp / "d",
        detect=detect,
        opener=lambda _u, _h: res,
        launch=launch,
        poll=0.01,
        wait_after_exit=0.05,
        **kw,
    )


def test_descarga_lanza_y_detecta(tmp_path: Path) -> None:
    launched: list[Any] = []
    ins = installer(tmp_path, FakeRes(b"x" * 100), [False, False, True], launched)
    ins.start()
    ins.wait()
    st = ins.estado()
    assert st["fase"] == "listo" and st["instalado"] and st["progreso"] == 100
    assert launched == [[str(tmp_path / "d" / "a.exe"), "-q"]]
    assert (tmp_path / "d" / "a.exe").read_bytes() == b"x" * 100
    assert not (tmp_path / "d" / "a.exe.part").exists()


def test_ya_instalado_no_descarga(tmp_path: Path) -> None:
    launched: list[Any] = []
    ins = installer(tmp_path, FakeRes(b""), [True], launched)
    assert ins.start()["fase"] == "listo"
    assert launched == [] and not (tmp_path / "d").exists()


def test_tamano_minimo(tmp_path: Path) -> None:
    ins = installer(tmp_path, FakeRes(b"<html>"), [False], [])
    ins.start()
    ins.wait()
    st = ins.estado()
    assert st["fase"] == "error" and "no es el instalador" in st["error"]
    assert not list((tmp_path / "d").glob("a.exe*"))


def test_una_descarga_cortada_no_se_abre(tmp_path: Path) -> None:
    """Si el servidor cierra a mitad, Python no da error: se lanzaba un instalador roto."""
    launched: list[Any] = []
    res = FakeRes(b"x" * 100)
    res.headers["Content-Length"] = "250"
    ins = installer(tmp_path, res, [False], launched)
    ins.start()
    ins.wait()
    assert ins.estado()["fase"] == "error" and "cortado" in ins.estado()["error"]
    assert launched == [] and not list((tmp_path / "d").glob("a.exe*"))


def test_un_fallo_de_http_se_ve_y_no_deja_la_descarga_colgada(tmp_path: Path) -> None:
    class Cut(FakeRes):
        def read(self, n: int) -> bytes:
            raise http.client.IncompleteRead(b"x")

    ins = installer(tmp_path, Cut(b"x" * 100), [False], [])
    ins.start()
    ins.wait()
    assert ins.estado()["fase"] == "error" and not list((tmp_path / "d").glob("a.exe*"))


def test_dos_pulsaciones_son_una_sola_descarga(tmp_path: Path) -> None:
    opened: list[str] = []
    gate, both = threading.Event(), threading.Barrier(2)

    def opener(url: str, _hosts: frozenset[str]) -> FakeRes:
        opened.append(url)
        gate.wait(5)
        return FakeRes(b"x" * 100)

    def detect() -> bool:
        time.sleep(0.02)  # comprobar si ya está instalado lleva un rato: ahí entraba la segunda
        return bool(launched)

    launched: list[Any] = []
    ins = Installer(spec(), folder=tmp_path / "d", detect=detect, opener=opener, launch=launched.append, poll=0.01)

    def press() -> None:
        both.wait(5)
        ins.start()

    clicks = [threading.Thread(target=press) for _ in range(2)]
    for t in clicks:
        t.start()
    for t in clicks:
        t.join()
    gate.set()
    ins.wait()
    assert len(opened) == 1 and ins.estado()["fase"] == "listo"


def test_redireccion_a_otro_dominio(tmp_path: Path) -> None:
    ins = installer(tmp_path, FakeRes(b"x" * 100, url="https://malo.example.org/a.exe"), [False], [])
    ins.start()
    ins.wait()
    assert ins.estado()["fase"] == "error" and "oficial" in ins.estado()["error"]


def test_check_url_exige_https_y_host() -> None:
    check_url("https://descargas.ejemplo.com/x", HOSTS)
    for bad in ("http://descargas.ejemplo.com/x", "https://otro.com/x", "https://descargas.ejemplo.com.malo.com/x"):
        with pytest.raises(InstallError):
            check_url(bad, HOSTS)


def test_instalador_que_se_cierra_sin_instalar(tmp_path: Path) -> None:
    ins = installer(tmp_path, FakeRes(b"x" * 100), [False], [])
    ins.start()
    ins.wait()
    assert ins.estado()["fase"] == "error" and "vuelve a pulsar" in ins.estado()["mensaje"]


def test_gateway_spec_por_sistema() -> None:
    win = gl.gateway_install_spec("win32")
    assert win.url == (
        "https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/"
        "ibgateway-stable-standalone-windows-x64.exe"
    )
    assert win.lanzar and win.lanzar(Path("x.exe")) == ["x.exe", "-q"]
    assert "-macos-" in (gl.gateway_install_spec("darwin").url or "")
    assert (gl.gateway_install_spec("linux").url or "").endswith(".sh")
    check_url(win.url or "", win.hosts)


def test_tailscale_spec_por_sistema(tmp_path: Path) -> None:
    win = ta.tailscale_install_spec("win32")
    assert win.url == "https://pkgs.tailscale.com/stable/tailscale-setup-latest.exe"
    assert win.lanzar and win.lanzar(Path("t.exe")) == ["t.exe"]
    linux = ta.tailscale_install_spec("linux")
    assert linux.url is None and linux.comando_manual == ta.TAILSCALE_LINUX_COMMAND
    opened: list[str] = []
    ins = Installer(
        linux, folder=tmp_path, detect=lambda: False, open_url=opened.append, launch=lambda _c: pytest.fail("no")
    )
    st = ins.start()
    assert st["fase"] == "manual" and st["comando_manual"] == ta.TAILSCALE_LINUX_COMMAND and not opened
    mac = Installer(ta.tailscale_install_spec("darwin"), folder=tmp_path, detect=lambda: False, open_url=opened.append)
    assert mac.start()["fase"] == "manual" and opened == [ta.DOWNLOADS["mac"]]


def test_gateway_manager_tiene_su_instalador(tmp_path: Path) -> None:
    mgr = gl.GatewayManager(tmp_path / "h", get_secret=lambda _k: None, set_env=lambda _k, _v: None, platform="win32")
    assert mgr.installer.spec.nombre == "IB Gateway" and mgr.installer.folder == tmp_path / "h" / "descargas"
