"""S7c: velas con operaciones y stops, Monte Carlo, backtests guardados, informes y la app servida por la API."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from core.contracts import Bar, Direction, Fill
from data.store import ParquetBackend
from engine.journal import JsonlJournal
from product_api.app import ApiSettings, create_app
from product_api.charts import asset_monte_carlo, trades_monte_carlo
from tests.test_portfolio_ml_weights import SPY, T0, decision, signal
from tests.test_product_api_stats import _book


def _bars(n: int = 120) -> list[Bar]:
    out = []
    price = 100.0
    for i in range(n):
        at = T0 - timedelta(days=60) + timedelta(days=i)
        nxt = price * (1 + 0.01 * math.sin(i / 3))
        out.append(Bar(SPY, at, at, price, max(price, nxt) * 1.01, min(price, nxt) * 0.99, nxt, 1e6))
        price = nxt
    return out


def _api(tmp: Path) -> TestClient:
    ParquetBackend(tmp / "store").save(SPY, _bars())
    d, f, e = _book()
    for folder in (tmp, tmp / "runs" / "bt-1"):
        j = JsonlJournal(folder / "j.jsonl" if folder == tmp else folder / "journal.jsonl")
        for x in d:
            j.record(x)
        for x in f:
            j.record_fill(x, "paper")
        for x in e:
            j.record_equity(x, "paper")
        j.close()
    (tmp / "reports").mkdir()
    (tmp / "reports" / "validacion_2026-12-07.md").write_text("# Validación\ntrend_v1: pasa", encoding="utf-8")
    web = tmp / "web"
    web.mkdir()
    (web / "index.html").write_text("<!doctype html><title>AI Trader</title>", encoding="utf-8")
    st = ApiSettings(
        state_dir=tmp,
        journal_path=tmp / "j.jsonl",
        runs_dir=tmp / "runs",
        store_path=tmp / "store",
        reports_dir=tmp / "reports",
        web_dir=web,
    )
    return TestClient(create_app(st))


def test_con_dos_activos_del_mismo_simbolo_se_ve_el_que_sigue_vivo(tmp_path: Path) -> None:
    """Se guardó primero sin bolsa y luego con ella: el gráfico enseñaba el primero que salía, aunque fuera el viejo."""
    c = _api(tmp_path)
    fresh = Bar(SPY, T0 + timedelta(days=90), T0 + timedelta(days=90), 7.0, 7.0, 7.0, 7.0, 1.0)
    for exchange in ("A", "B", "C", "D"):  # el orden de los archivos depende del hash del nombre
        other = replace(SPY, exchange=exchange)
        ParquetBackend(tmp_path / "store").save(other, [replace(b, instrument=other) for b in _bars(5)])
    alive = replace(SPY, exchange="VIVA")
    ParquetBackend(tmp_path / "store").save(alive, [replace(fresh, instrument=alive)])
    assert [v["c"] for v in c.get("/velas", params={"simbolo": "spy"}).json()["velas"]] == [7.0]


def test_velas_con_operaciones_y_stops(tmp_path: Path) -> None:
    c = _api(tmp_path)
    assert c.get("/activos").json()["activos"][0]["simbolo"] == "SPY"
    body = c.get("/velas", params={"simbolo": "spy"}).json()
    assert len(body["velas"]) == 120 and body["velas"][0]["t"] < body["velas"][-1]["t"]
    assert len(body["ejecuciones"]) == 6 and len(body["operaciones"]) == 3
    op = body["operaciones"][0]
    assert op["precio_entrada"] == 100.0 and abs(op["stop_inicial"] - 95.0) < 1e-9  # stop_distance 0,05
    assert body["decisiones"][0]["votos"][0]["estrategia"] == "trend_v1"
    assert c.get("/velas", params={"simbolo": "XXX"}).status_code == 404
    assert c.get("/velas", params={"simbolo": "SPY", "run": "bt-1"}).json()["operaciones"]


def test_montecarlo_de_operaciones_y_de_activo(tmp_path: Path) -> None:
    c = _api(tmp_path)
    mc = c.get("/montecarlo", params={"simulaciones": 200, "futuras": 20}).json()
    assert mc["operaciones"] == 3 and len(mc["abanico"]) == 21
    a = mc["abanico"][-1]
    assert a["p5"] <= a["p25"] <= a["p50"] <= a["p75"] <= a["p95"]
    assert 0 <= mc["final"]["prob_perder"] <= 1 and mc["drawdown"]["p95"] >= mc["drawdown"]["p50"]
    assert sum(h["n"] for h in mc["histograma"]) == 200
    act = c.get("/montecarlo/activo", params={"simbolo": "SPY", "horizonte": 10, "simulaciones": 300}).json()
    assert len(act["abanico"]) == 11 and 0 <= act["probabilidad"] <= 1 and act["stop"] < act["ultimo"]
    assert c.get("/montecarlo/activo", params={"simbolo": "SPY", "stop": 2}).status_code == 422


def test_montecarlo_determinista_y_sin_operaciones() -> None:
    a = trades_monte_carlo([5, -3, 2], 1000, n_sims=100, future_trades=10, drawdown_limit=0.2)
    b = trades_monte_carlo([5, -3, 2], 1000, n_sims=100, future_trades=10, drawdown_limit=0.2)
    assert a == b and trades_monte_carlo([], 1000, n_sims=10, future_trades=5, drawdown_limit=None)["operaciones"] == 0
    assert (
        asset_monte_carlo(
            _bars(10), direction=Direction.LONG, horizon=5, stop_distance=0.05, cost_fraction=0, lookback=100, n_sims=10
        )["retornos"]
        == 9
    )


def test_backtests_guardados_e_informes(tmp_path: Path) -> None:
    c = _api(tmp_path)
    assert c.get("/backtests/guardados").json()["backtests"][0]["nombre"] == "bt-1"
    assert c.get("/estadisticas", params={"run": "bt-1"}).json()["resumen"]["operaciones"] == 3
    assert c.get("/curva", params={"run": "../x"}).status_code in (404, 422)
    assert c.get("/estadisticas", params={"run": "no-existe"}).status_code == 404
    assert c.get("/informes").json()["informes"][0]["nombre"] == "validacion_2026-12-07.md"
    assert "pasa" in c.get("/informes/validacion_2026-12-07.md").json()["texto"]
    assert c.get("/informes/..%2Fsecreto.md").status_code in (404, 422)


def test_la_api_sirve_la_app(tmp_path: Path) -> None:
    c = _api(tmp_path)
    r = c.get("/")
    assert r.status_code == 200 and "AI Trader" in r.text
    assert c.get("/estado").status_code == 200  # la API sigue respondiendo


def test_stop_inicial_sale_de_la_decision_de_entrada() -> None:
    from product_api.charts import candles

    at = T0
    d = decision(at, [signal("trend_v1", Direction.LONG, at)])
    fills = [Fill(SPY, at + timedelta(days=1), 1, 100, 0), Fill(SPY, at + timedelta(days=2), -1, 101, 0)]
    out = candles(SPY, _bars(), [d], fills, None, 500)
    assert out["operaciones"][0]["stop_inicial"] is not None
