"""Modelo local compatible con OpenAI (Ollama, LM Studio...): servidor HTTP falso en 127.0.0.1, sin red externa."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from engine_ai.client import LabConfig, LabUnavailableError, LocalClient, make_client
from product_api.chat import ask, availability

SEEN: list[dict[str, object]] = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:  # silencio en los tests
        pass

    def do_GET(self) -> None:
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"data": []}')

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append(body)
        out = {
            "model": body["model"],
            "choices": [{"message": {"role": "assistant", "content": "Respuesta local"}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3},
        }
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(out).encode())


@pytest.fixture
def server() -> Iterator[str]:
    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/v1"
    httpd.shutdown()


def test_cliente_local_habla_openai_y_no_gasta(server: str, tmp_path: Path) -> None:
    cfg = LabConfig(provider="local", local_url=server, local_model="llama3.1", spend_path=tmp_path / "s.json")
    client = make_client(cfg)
    assert isinstance(client, LocalClient)
    reply = client.complete("sistema", "hola", max_tokens=100)
    assert reply.text == "Respuesta local" and reply.input_tokens == 12
    assert SEEN[-1]["model"] == "llama3.1" and SEEN[-1]["messages"][0]["role"] == "system"  # type: ignore[index]
    assert cfg.cost(reply) == 0.0 and cfg.active_model == "llama3.1"
    out = ask("¿qué tal?", [], {"x": 1}, config=cfg)
    assert out["respuesta"] == "Respuesta local" and out["coste_usd"] == 0.0
    assert availability(cfg, tmp_path)["disponible"] is True


def test_local_caido_explica_que_abrir(tmp_path: Path) -> None:
    cfg = LabConfig(provider="local", local_url="http://127.0.0.1:9/v1", spend_path=tmp_path / "s.json")
    with pytest.raises(LabUnavailableError, match="no responde"):
        LocalClient(cfg, tmp_path, timeout=2).complete("s", "p", max_tokens=10)
    av = availability(cfg, tmp_path)
    assert av["disponible"] is False and "ollama" in av["motivo"].lower()


@pytest.mark.parametrize("url", ["localhost:11434/v1", "http://", "http://127.0.0.1:puerto/v1"])
def test_direccion_mal_escrita_no_da_error_500(url: str, tmp_path: Path) -> None:
    cfg = LabConfig(provider="local", local_url=url, spend_path=tmp_path / "s.json")
    assert availability(cfg, tmp_path)["disponible"] is False
    with pytest.raises(LabUnavailableError, match="no responde"):
        LocalClient(cfg, tmp_path, timeout=2).complete("s", "p", max_tokens=10)


def test_proveedor_desconocido() -> None:
    with pytest.raises(ValueError, match="provider"):
        LabConfig(provider="otro")


def test_env_elige_el_modelo_sin_tocar_la_config(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("AI_PROVIDER=local\nLOCAL_LLM_MODEL=qwen2.5  # comentario\n", encoding="utf-8")
    cfg = LabConfig.from_config(root=tmp_path, env={"LOCAL_LLM_URL": "http://127.0.0.1:1234/v1"})
    assert cfg.provider == "local"
    assert cfg.local_model == "qwen2.5"
    assert cfg.local_url == "http://127.0.0.1:1234/v1"
    assert LabConfig.from_config(root=tmp_path / "nada", env={}).provider == "anthropic"
