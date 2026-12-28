"""Panel semanal por estrategia: reparto neto de costes, estado, validación, marcos y registro de resultados."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import Fill
from engine.journal import JsonlJournal
from engine.strategy_roster import (
    read_validation_results,
    record_validation,
    record_validation_results,
    validation_results_path,
)
from product_api.panel_estrategias import MIN_TRADES, UNATTRIBUTED, PanelInputs, weekly_panel
from tests.test_portfolio_ml_weights import SPY, T0, world
from tests.test_product_api_funcional import write_journal


def _inputs(tmp: Path) -> PanelInputs:
    return PanelInputs(tmp / "strategies_approved.json", 24.0, tmp / "strategy_bench.json", lambda _i: "15m")


def test_las_filas_suman_el_neto_de_la_cuenta(tmp_path: Path) -> None:
    decisions, fills = world(30)
    write_journal(tmp_path / "j.jsonl", decisions, fills)
    until = (T0 + timedelta(days=400)).date()
    p = weekly_panel(tmp_path / "j.jsonl", until, _inputs(tmp_path))
    rows = {r["id"]: r for r in p["estrategias"]}
    lost = (p["sin_atribuir"] or {}).get("neto") or 0.0
    assert p["total"]["operaciones"] == 30
    assert sum(r["total"]["neto"] for r in rows.values()) + lost == pytest.approx(p["total"]["neto"])
    assert sum(r["total"]["costes"] for r in rows.values()) <= p["total"]["costes"] + 1e-6
    assert p["semana"]["operaciones"] == 0 and "Esta semana no se cerró" in p["texto"]
    assert [f["marco"] for f in p["por_marco"]] == ["15m"]
    assert p["por_marco"][0]["neto"] == pytest.approx(p["total"]["neto"])


def test_semana_historia_y_futuro_fuera(tmp_path: Path) -> None:
    decisions, fills = world(30)
    write_journal(tmp_path / "j.jsonl", decisions, fills)
    until = (T0 + timedelta(days=41)).date()
    p = weekly_panel(tmp_path / "j.jsonl", until, _inputs(tmp_path), weeks=3)
    assert 0 < p["semana"]["operaciones"] < p["total"]["operaciones"] < 30
    for r in p["estrategias"]:
        assert [w["hasta"] for w in r["semanas"]][-1] == until.isoformat() and len(r["semanas"]) == 3
        assert r["semanas"][-1]["neto"] == pytest.approx(r["semana"]["neto"])


def test_pocas_operaciones_no_dan_veredicto(tmp_path: Path) -> None:
    decisions, fills = world(MIN_TRADES - 1)
    write_journal(tmp_path / "j.jsonl", decisions, fills)
    p = weekly_panel(tmp_path / "j.jsonl", date(2100, 1, 1), _inputs(tmp_path))
    assert {r["veredicto"] for r in p["estrategias"]} == {"pocos_datos"}
    assert "Todavía no se puede decir" in p["texto"]


def test_operacion_sin_decision_queda_sin_atribuir(tmp_path: Path) -> None:
    at = datetime(2026, 12, 1, 15, tzinfo=UTC)
    fills = [Fill(SPY, at, 10, 100.0, 1.0), Fill(SPY, at + timedelta(hours=2), -10, 101.0, 1.0)]
    write_journal(tmp_path / "j.jsonl", [], fills)
    p = weekly_panel(tmp_path / "j.jsonl", date(2026, 12, 2), _inputs(tmp_path))
    assert p["sin_atribuir"]["neto"] == pytest.approx(8.0) and p["semana"]["neto"] == pytest.approx(8.0)
    assert p["por_marco"][0]["costes_pb"] == pytest.approx(20.0)
    assert UNATTRIBUTED not in {r["id"] for r in p["estrategias"]}


def test_estado_y_validacion(tmp_path: Path) -> None:
    inputs = _inputs(tmp_path)
    now = datetime(2026, 12, 21, tzinfo=UTC)
    yes = {k: (True, "pasa") for k in ("tsmom_v1", "breakout_v1", "seasonality_v1")}
    record_validation(inputs.approvals_path, yes, now - timedelta(days=3))
    record_validation(inputs.approvals_path, yes | {"trend_v2": (True, "pasa")}, now)
    data = json.loads(inputs.approvals_path.read_text(encoding="utf-8"))
    data["breakout_v1"]["vetoed"] = True
    inputs.approvals_path.write_text(json.dumps(data), encoding="utf-8")
    inputs.bench_path.write_text(json.dumps({"benched": {"momentum_v1": {"reason": "mala racha"}}}), encoding="utf-8")
    results = validation_results_path(inputs.approvals_path)
    record_validation_results(results, {"momentum_v1": (False, "PF 0,69")}, now, timeframe="1d")
    record_validation_results(results, {"momentum_v1": (True, "ok")}, now, timeframe="1h")
    p = weekly_panel(tmp_path / "no-hay.jsonl", now.date(), inputs, now=now)
    rows = {r["id"]: r for r in p["estrategias"]}
    expected = {
        "trend_v1": ("base", True), "momentum_v1": ("banquillo", False), "tsmom_v1": ("aprobada", True),
        "breakout_v1": ("vetada", False), "trend_v2": ("plazo_veto", False), "key_levels_v1": ("no_vota", False),
    }  # fmt: skip
    assert {k: (rows[k]["estado"], rows[k]["vota"]) for k in expected} == expected
    assert [(v["marco"], v["aprobada"]) for v in rows["momentum_v1"]["validacion"]] == [("1d", False), ("1h", True)]
    assert rows["momentum_v1"]["motivo_banquillo"] == "mala racha" and rows["trend_v1"]["validacion"] == []
    assert "Aún no hay operaciones" in p["texto"]


def test_resultados_rotos_no_rompen_el_panel(tmp_path: Path) -> None:
    path = tmp_path / "validation_results.json"
    assert read_validation_results(path) == {}
    for bad in ("{", "[]", '{"x": {"1d": {}}}'):
        path.write_text(bad, encoding="utf-8")
        assert read_validation_results(path) == {}


def test_las_operaciones_de_antes_no_cuentan_como_velas_de_1_dia(tmp_path: Path) -> None:
    """Con el bot en velas de 1 día (así viene la config), «Por marco» separa lo de antes, que no lleva apunte."""
    path = tmp_path / "j.jsonl"
    write_journal(path, *world(4))
    after = JsonlJournal(path, frame_of=lambda _i: "1d")
    decisions, fills = world(2, start=T0 + timedelta(days=60))
    for d in decisions:
        after.record(d)
    for f in fills:
        after.record_fill(f, "paper")
    p = weekly_panel(path, (T0 + timedelta(days=90)).date(), PanelInputs.from_config())
    rows = {row["marco"]: row["operaciones"] for row in p["por_marco"]}
    assert rows == {"1h": 4, "1d": 2}  # SPY es de los fijos, que iban en 1 h


def test_ruta(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from product_api import funcional_routes
    from product_api.app import ApiSettings

    app = FastAPI()
    funcional_routes.add_routes(
        app, ApiSettings(state_dir=tmp_path, journal_path=tmp_path / "j.jsonl"), [], entries=list, runner=None,
        explain=lambda _p, _c: {}, panel_inputs=lambda: _inputs(tmp_path),
    )  # fmt: skip
    r = TestClient(app).get("/estrategias/semanal", params={"hasta": "2026-12-21"})
    assert r.status_code == 200 and r.json()["desde"] == "2026-12-15"
