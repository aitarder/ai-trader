"""Tests de «Traer mi bot» (importar) y de Tailscale en la app (S39)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from product_api import importar, tailscale_app


def make_old_bot(root: Path) -> Path:
    (root / "engine_state").mkdir(parents=True)
    (root / "engine_state" / "journal.jsonl").write_text('{"a":1}\n', encoding="utf-8")
    (root / "engine_state" / "motor.lock").write_text("x", encoding="utf-8")
    (root / "config").mkdir()
    (root / "config" / "live.yaml").write_text("a: 1\n", encoding="utf-8")
    (root / "config" / "live.example.yaml").write_text("a: 0\n", encoding="utf-8")
    (root / ".env").write_text("IBKR_PORT=4002\nTEAM_USERS=a:b\n", encoding="utf-8")
    return root


def test_importa_sin_tocar_el_origen(tmp_path: Path) -> None:
    src, dst = make_old_bot(tmp_path / "old"), tmp_path / "new"
    before = {p: p.read_bytes() for p in src.rglob("*") if p.is_file()}
    out = importar.import_bot(src, dst)
    assert {p: p.read_bytes() for p in src.rglob("*") if p.is_file()} == before
    assert (dst / ".env").read_text(encoding="utf-8").startswith("IBKR_PORT=4002")
    assert (dst / "config" / "live.yaml").exists() and not (dst / "config" / "live.example.yaml").exists()
    assert (dst / "engine_state" / "journal.jsonl").exists() and not (dst / "engine_state" / "motor.lock").exists()
    assert out["origen_intacto"] and ".env" in out["copiados"]


def test_no_pisa_lo_existente_salvo_que_se_pida(tmp_path: Path) -> None:
    src, dst = make_old_bot(tmp_path / "old"), tmp_path / "new"
    dst.mkdir()
    (dst / ".env").write_text("OTRA=1\n", encoding="utf-8")
    out = importar.import_bot(src, dst)
    assert (dst / ".env").read_text(encoding="utf-8") == "OTRA=1\n" and ".env" in out["omitidos"]
    importar.import_bot(src, dst, overwrite=True)
    assert "IBKR_PORT" in (dst / ".env").read_text(encoding="utf-8")
    assert (dst / ".env.antes-de-importar").read_text(encoding="utf-8") == "OTRA=1\n"


def test_lleva_ibkr_ignorar_aunque_el_env_ya_exista(tmp_path: Path) -> None:
    """Sin esto el motor de la app se paraba con código 4 por las NVDA previas de la paper (15-12)."""
    src, dst = make_old_bot(tmp_path / "old"), tmp_path / "new"
    (src / ".env").write_text("IBKR_PORT=4002\nIBKR_IGNORAR=nvda, AAPL  # previas\n", encoding="utf-8")
    dst.mkdir()
    (dst / ".env").write_text("IBKR_PORT=4002\nIBKR_IGNORAR=AAPL\nOTRA=1\n", encoding="utf-8")
    out = importar.import_bot(src, dst)
    text = (dst / ".env").read_text(encoding="utf-8")
    assert "IBKR_IGNORAR=AAPL,NVDA" in text and "OTRA=1" in text and text.count("IBKR_IGNORAR") == 1
    assert ".env: IBKR_IGNORAR" in out["copiados"]
    out = importar.import_bot(src, dst)  # una segunda vez no cambia nada
    assert ".env: IBKR_IGNORAR" not in out["copiados"]


def test_rechaza_carpetas_malas(tmp_path: Path) -> None:
    src = make_old_bot(tmp_path / "old")
    with pytest.raises(ValueError, match="No existe"):
        importar.import_bot(tmp_path / "nada", tmp_path / "x")
    with pytest.raises(ValueError, match="misma carpeta"):
        importar.import_bot(src, src)
    with pytest.raises(ValueError, match="misma carpeta"):
        importar.import_bot(src, src / "dentro")
    (tmp_path / "vacia").mkdir()
    with pytest.raises(ValueError, match="no parece"):
        importar.import_bot(tmp_path / "vacia", tmp_path / "x")


def test_avisa_de_puerto_real_y_detecta(tmp_path: Path) -> None:
    src = make_old_bot(tmp_path / "old")
    (src / ".env").write_text("IBKR_PORT=4001\n", encoding="utf-8")
    assert importar.import_bot(src, tmp_path / "new")["avisos"]
    found = importar.detect([src], "linux", {"HOME": str(tmp_path / "nadie")})
    assert found and found[0]["tiene_env"] and found[0]["configs"] == ["live.yaml"]


# --- Tailscale -----------------------------------------------------------------------------------------------------


def status(state: str, ip: str | None = "100.64.0.1") -> str:
    return json.dumps(
        {"BackendState": state, "Self": {"TailscaleIPs": [ip] if ip else [], "DNSName": "surface.tail.ts.net."}}
    )


def test_tailscale_no_instalado_da_descarga_y_pasos() -> None:
    out = tailscale_app.estado(platform="win32", find=lambda: None)
    assert out["instalado"] is False and out["url_descarga"] == "https://tailscale.com/download/windows"
    assert len(out["pasos"]) == 3
    assert tailscale_app.estado(platform="darwin", find=lambda: None)["url_descarga"].endswith("/mac")


def test_tailscale_con_sesion_da_la_direccion() -> None:
    out = tailscale_app.estado(run=lambda _a: status("Running"), port=8765, platform="linux", panel_equipo=True)
    assert out["sesion"] and out["direccion"] == "http://100.64.0.1:8765" and out["nombre"] == "surface.tail.ts.net"


@pytest.mark.parametrize("state", ["NeedsLogin", "Stopped", "Starting"])
def test_tailscale_sin_sesion_explica(state: str) -> None:
    out = tailscale_app.estado(run=lambda _a: status(state, None), platform="linux")
    assert out["instalado"] and not out["sesion"] and out["direccion"] is None and out["ayuda"]


def test_tailscale_que_no_responde_no_falla() -> None:
    def boom(_a: object) -> str:
        raise OSError("x")

    out = tailscale_app.estado(run=boom, platform="linux")
    assert out["instalado"] and not out["sesion"] and "no responde" in out["ayuda"]
    assert not tailscale_app.estado(run=lambda _a: "no es json", platform="linux")["sesion"]


class FakeServer:
    def __init__(self, app: object, host: str, port: int) -> None:
        self.host, self.port, self.should_exit = host, port, False

    def run(self) -> None:
        import time

        while not self.should_exit:
            time.sleep(0.01)


def test_panel_del_equipo_solo_con_tokens() -> None:
    listener = tailscale_app.TeamListener(FakeServer)
    assert not listener.start(object(), ip=None, port=8765, allowed=True)
    assert not listener.start(object(), ip="100.64.0.1", port=8765, allowed=False, why_not="sin tokens")
    assert listener.problem == "sin tokens" and not listener.listening
    assert listener.start(object(), ip="100.64.0.1", port=8765, allowed=True)
    assert listener.listening and listener.address == "http://100.64.0.1:8765"
    listener.stop()
    assert not listener.listening


def test_queda_marcado_como_traido_para_la_guia(tmp_path: Path) -> None:
    """La guía da el paso 5 por hecho también tras reiniciar la app (antes volvía a «ahora»)."""
    src, dst = make_old_bot(tmp_path / "old"), tmp_path / "new"
    assert importar.imported(dst) is None
    importar.import_bot(src, dst)
    marca = importar.imported(dst)
    assert marca is not None and marca["origen"] == str(src.resolve())
