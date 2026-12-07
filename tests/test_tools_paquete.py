"""Instalador y arranque del paquete descargable (sin instalar nada de verdad)."""

from __future__ import annotations

import os
import socket
from pathlib import Path

from tools.arrancar import ibkr_address, port_open
from tools.instalar import ensure_env_file, venv_python

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_env_se_crea_una_vez_y_nunca_se_pisa(tmp_path: Path) -> None:
    (tmp_path / ".env.example").write_text("A=1\n", encoding="utf-8")
    assert ensure_env_file(tmp_path)
    (tmp_path / ".env").write_text("A=mi_clave\n", encoding="utf-8")
    assert not ensure_env_file(tmp_path)
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "A=mi_clave\n"


def test_python_del_entorno(tmp_path: Path) -> None:
    py = venv_python(tmp_path)
    assert py.parent.name == ("Scripts" if os.name == "nt" else "bin")


def test_env_example_es_paper_y_sin_claves() -> None:
    text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "IBKR_PORT=7497" in text
    for line in text.splitlines():
        if line.startswith(("ANTHROPIC_API_KEY=", "LOCAL_LLM_API_KEY=", "API_TOKEN=")):
            assert line.split("=", 1)[1].split("#")[0].strip() == ""


def test_direccion_de_ibkr(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("IBKR_PORT=4002\n", encoding="utf-8")
    assert ibkr_address(tmp_path, env={}) == ("127.0.0.1", 4002)
    assert ibkr_address(tmp_path, env={"IBKR_PORT": "7497"}) == ("127.0.0.1", 7497)


def test_puerto_abierto_o_cerrado() -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        port = server.getsockname()[1]
        assert port_open("127.0.0.1", port)
    assert not port_open("127.0.0.1", port, timeout=0.3)
