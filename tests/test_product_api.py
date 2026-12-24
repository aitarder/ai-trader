"""S6: API local con FastAPI (cliente de pruebas, sin red ni broker real)."""

from __future__ import annotations

import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from core.contracts import Direction
from engine.journal import EquityPoint, JsonlJournal, Note
from product_api.app import ApiSettings, BacktestIn, BacktestRunner, create_app
from tests.test_engine_live import FakeSource, day, session
from tests.test_portfolio_ml_weights import SPY, T0, decision, signal


def api(tmp: Path, *, token: str | None = None, runner: BacktestRunner | None = None) -> TestClient:
    st = ApiSettings(state_dir=tmp, journal_path=tmp / "j.jsonl", runs_dir=tmp / "runs", token=token)
    return TestClient(create_app(st, runner))


def test_sin_motor_en_marcha_responde_igual(tmp_path: Path) -> None:
    body = api(tmp_path).get("/estado").json()
    assert body["motor"] is None and body["modo"] == "simulacion" and body["modo_aplicado"]
    assert api(tmp_path).get("/diario").json() == {"total": 0, "entradas": []}


def test_estado_kill_switch_y_capital_llegan_al_motor(tmp_path: Path) -> None:
    s, _, _, _ = session(tmp_path, FakeSource())
    c = api(tmp_path)
    s.run_once(day(400) + timedelta(hours=3))  # type: ignore[attr-defined]
    estado = c.get("/estado").json()["motor"]
    assert estado["equity"] > 0 and estado["kill_switch"]["active"] is False

    assert c.post("/kill-switch", json={"motivo": "prueba desde la app"}).json()["enviado"]
    assert c.put("/capital", json={"valor": 5000}).status_code == 200
    assert c.get("/estado").json()["ordenes_sin_aplicar"] == 2
    assert s.has_commands()  # type: ignore[attr-defined]
    s.run_once(day(401) + timedelta(hours=3))  # type: ignore[attr-defined]
    estado = c.get("/estado").json()
    assert estado["motor"]["kill_switch"]["active"] is True
    assert estado["motor"]["allocated_capital"] == 5000
    assert estado["ordenes_sin_aplicar"] == 0

    c.post("/kill-switch/desactivar", json={"quien": "sebas"})
    s.run_once(day(402) + timedelta(hours=3))  # type: ignore[attr-defined]
    assert c.get("/estado").json()["motor"]["kill_switch"]["active"] is False


@pytest.mark.parametrize(
    ("origin", "status"),
    [
        (None, 200),  # la app en otro programa, curl...
        ("http://tauri.localhost", 200),  # la app de escritorio
        ("http://testserver", 200),  # la app del móvil, servida por esta misma API
        ("https://otra-web.example", 403),
        ("null", 403),  # un archivo HTML abierto en el navegador
    ],
)
def test_otra_pagina_web_no_puede_dar_ordenes(tmp_path: Path, origin: str | None, status: int) -> None:
    """Sin token, cualquier web abierta en el ordenador del bot podía parar el motor (CORS no frena un POST vacío)."""
    c = api(tmp_path)
    headers = {} if origin is None else {"Origin": origin}
    assert c.post("/kill-switch", json={"motivo": "prueba"}, headers=headers).status_code == status
    assert c.get("/estado", headers=headers).json()["ordenes_sin_aplicar"] == (1 if status == 200 else 0)
    assert c.post("/bot-local/motor/desconocida", headers=headers).status_code == (403 if status == 403 else 404)


def test_diario_filtrado_y_mas_reciente_primero(tmp_path: Path) -> None:
    j = JsonlJournal(tmp_path / "j.jsonl")
    for i in range(3):
        at = T0 + timedelta(days=i)
        j.record(decision(at, [signal("trend_v1", Direction.LONG, at)]))
    j.record_note(Note(T0, "aviso"), "paper")
    j.close()
    c = api(tmp_path)
    body = c.get("/diario", params={"tipo": "decision", "simbolo": SPY.symbol, "limite": 2}).json()
    assert body["total"] == 3 and len(body["entradas"]) == 2
    assert body["entradas"][0]["at"] > body["entradas"][1]["at"]
    assert c.get("/diario", params={"tipo": "otro"}).status_code == 422
    assert c.get("/diario", params={"tipo": "decision,note"}).json()["total"] == 4
    assert c.get("/diario", params={"tipo": "note,otro"}).status_code == 422


def test_modo_se_guarda_y_dice_si_se_aplica(tmp_path: Path) -> None:
    c = api(tmp_path)
    assert c.put("/modo", json={"modo": "turbo"}).status_code == 422
    assert c.put("/modo", json={"modo": "semiautomatico"}).json() == {"modo": "semiautomatico", "aplicado": False}
    assert c.get("/modo").json()["modo"] == "semiautomatico"


@pytest.mark.parametrize("content", [b"", b'{"modo": "semi', b"\x00" * 40, b"[]", b"\xff\xfe"])
def test_unos_ajustes_danados_no_dejan_la_app_sin_pantalla_principal(tmp_path: Path, content: bytes) -> None:
    c = api(tmp_path)
    c.put("/modo", json={"modo": "semiautomatico"})
    path = next(p for p in tmp_path.glob("*.json") if "semiautomatico" in p.read_text(encoding="utf-8"))
    path.write_bytes(content)  # un apagón a mitad de guardarlos
    assert c.get("/estado").json()["modo"] == c.get("/modo").json()["modo"] == "simulacion"
    assert c.put("/modo", json={"modo": "semiautomatico"}).status_code == 200  # y se arregla al guardar
    assert c.get("/estado").json()["modo"] == "semiautomatico"


def test_los_avisos_leen_la_ultima_semana_del_diario_y_no_todo(tmp_path: Path) -> None:
    j = JsonlJournal(tmp_path / "j.jsonl")
    for i in range(60):
        at = T0 + timedelta(days=i)
        j.record_note(Note(at, f"aviso {i}"), "paper")
        j.record_equity(EquityPoint(at, 1.0, 1.0, 1.0, 0.0, False), "paper")
    j.close()
    entries = api(tmp_path).app.state.notifier.entries()  # type: ignore[attr-defined]
    assert [e["mensaje"] for e in entries] == [f"aviso {i}" for i in range(59, 51, -1)]  # sin las fotos de la cuenta


def test_token_obligatorio_si_esta_configurado(tmp_path: Path) -> None:
    c = api(tmp_path, token="secreto")
    assert c.get("/estado").status_code == 401
    assert c.get("/estado", headers={"Authorization": "Bearer secreto"}).status_code == 200


def test_capital_invalido(tmp_path: Path) -> None:
    assert api(tmp_path).put("/capital", json={"valor": -5}).status_code == 422


def test_backtest_en_segundo_plano(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def launcher(args: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="Sharpe 1.2", stderr="")

    runner = BacktestRunner(tmp_path / "runs", launcher)
    job = runner.start(BacktestIn.model_validate({"desde": "2020-01-01", "simbolos": ["SPY"]}), wait=True)
    c = api(tmp_path, runner=runner)
    body = c.get(f"/backtests/{job.id}").json()
    assert body["estado"] == "terminado" and "Sharpe" in body["informe"]
    assert calls[0][:2] == ["--desde", "2020-01-01"] and "SPY" in calls[0]
    assert c.get("/backtests/nada").status_code == 404
    assert c.post("/backtests", json={"desde": "2021-01-01", "hasta": "2020-01-01"}).status_code == 422


def test_estrategias(tmp_path: Path) -> None:
    ids = [e["id"] for e in api(tmp_path).get("/estrategias").json()["estrategias"]]
    assert "trend_v1" in ids


def test_curva_ordenada_y_reducida(tmp_path: Path) -> None:
    from engine.journal import EquityPoint

    j = JsonlJournal(tmp_path / "j.jsonl")
    for i in range(50):
        j.record_equity(EquityPoint(T0 + timedelta(days=i), 1000.0 + i, 500.0, 1000.0, 0.0, False), "paper")
    j.close()
    c = api(tmp_path)
    body = c.get("/curva", params={"puntos": 10}).json()
    pts = body["puntos"]
    assert body["total"] == 50 and len(pts) == 10
    assert pts[0]["equity"] == 1000.0 and pts[-1]["equity"] == 1049.0  # conserva el primero y el último
    assert all(a["at"] < b["at"] for a, b in zip(pts, pts[1:], strict=False))
    desde = (T0 + timedelta(days=45)).date().isoformat()
    assert c.get("/curva", params={"desde": desde}).json()["total"] == 5
    assert api(tmp_path / "vacio").get("/curva").json() == {"total": 0, "puntos": []}
