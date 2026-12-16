"""S30: pantallas nuevas (Mercado en vivo, Escáner, Riesgo, Paper frente a real) sin red ni motor."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from core.contracts import Direction
from engine.journal import EquityPoint, JsonlJournal
from product_api import pantallas
from risk.limits import load_risk_limits
from tests.test_portfolio_ml_weights import T0, decision, signal

LIMITS = load_risk_limits()


def status(**kw: object) -> dict[str, object]:
    base: dict[str, object] = {
        "allocated_capital": 10_000.0,
        "equity": 10_000.0,
        "daily_pnl": -150.0,
        "drawdown": 0.02,
        "positions": [
            {"symbol": "SPY", "quantity": 10, "avg_price": 100.0, "last_price": 102.0, "stop": 97.0},
            {"symbol": "QQQ", "quantity": -5, "avg_price": 200.0, "last_price": 198.0, "stop": 206.0},
            {"symbol": "IWM", "quantity": 4, "avg_price": 50.0, "last_price": 50.0, "stop": None},
        ],
    }
    base.update(kw)
    return base


def test_mercado_muestra_la_ultima_decision_con_votos_y_precio() -> None:
    old = decision(T0, [signal("trend_v1", Direction.SHORT, T0)], Direction.SHORT)
    new = decision(T0 + timedelta(hours=1), [signal("trend_v1", Direction.LONG, T0), signal("rev", Direction.FLAT, T0)])
    rows = pantallas.market_view([new, old], status(positions=[]), lambda s: 101.5)
    assert len(rows) == 1
    row = rows[0]
    assert row["simbolo"] == "SPY" and row["precio"] == 101.5 and row["direccion"] == "long"
    assert [v["estrategia"] for v in row["votos"]] == ["trend_v1", "rev"] and row["veredicto"] == "approve"


def test_mercado_incluye_posiciones_sin_decision_con_su_precio() -> None:
    rows = pantallas.market_view([], status(), lambda s: None)
    assert {r["simbolo"]: r["precio"] for r in rows} == {"IWM": 50.0, "QQQ": 198.0, "SPY": 102.0}


def test_riesgo_mal_dia_con_largos_cortos_y_sin_stop() -> None:
    view = pantallas.risk_view(status(), LIMITS, [])
    # SPY largo: (102 - 97) × 10 = 50; QQQ corto: (198 - 206) × -5 = 40; IWM sin stop
    assert view["mal_dia"]["si_saltan_todos_los_stops"] == pytest.approx(90.0)
    assert view["mal_dia"]["sin_stop"] == ["IWM"] and view["mal_dia"]["peor_dia_historico_5pct"] is None
    limits = {limit["nombre"]: limit for limit in view["limites"]}
    assert limits["Pérdida máxima del día"]["usado"] == pytest.approx(0.015)
    assert limits["Exposición total"]["usado"] == pytest.approx((1020 + 990 + 200) / 10_000)
    assert limits["Mayor posición"]["usado"] == pytest.approx(0.102)


def test_riesgo_peor_dia_historico_con_20_dias() -> None:
    values = [10_000.0 * (1.01 if d % 5 else 0.97) ** 1 for d in range(30)]
    curve = [EquityPoint(T0 + timedelta(days=d), v, v, 10_000.0, 0.0, False) for d, v in enumerate(values)]
    view = pantallas.risk_view(status(positions=[]), LIMITS, curve)
    assert view["mal_dia"]["peor_dia_historico_5pct"] == pytest.approx(0.0397 * 10_000, rel=0.05)


def test_escaner_sin_registro_y_con_registro(tmp_path: Path) -> None:
    path = tmp_path / "realtime_universe.json"
    assert pantallas.scanner_view(path)["activo"] is False
    path.write_text(
        json.dumps(
            {
                "at": "2026-12-14T14:00:00+00:00",
                "session": "2026-12-14",
                "max_lines": 100,
                "lines_used": 2,
                "assets": [
                    {"symbol": "NVDA", "asset_class": "stock", "why": "escáner: volumen", "source": "yahoo:15m"}
                ],
                "left_out": ["TSLA"],
                "warnings": [],
            }
        ),
        encoding="utf-8",
    )
    view = pantallas.scanner_view(path)
    assert view["activo"] and view["activos"][0] == {
        "simbolo": "NVDA",
        "clase": "stock",
        "motivo": "escáner: volumen",
        "marco": "15 min",
    }


def test_paper_frente_a_real_con_perfil_interno_y_real_apagado(tmp_path: Path) -> None:
    journal = tmp_path / "journal.jsonl"
    profile = tmp_path / "paper" / "limitadas"
    profile.mkdir(parents=True)
    for path in (journal, profile / "journal.jsonl"):
        j = JsonlJournal(path)
        j.record(decision(T0, [signal("trend_v1", Direction.LONG, T0)]))
        j.close()
    cols = pantallas.paper_vs_real(tmp_path, journal)
    assert [c["tipo"] for c in cols] == ["paper", "paper_interno", "real"]
    assert cols[0]["datos"]["decisiones"]["total"] == 1
    assert cols[-1]["datos"] is None and "Apagado" in cols[-1]["nota"]


def test_rutas_con_token(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from product_api.app import ApiSettings, create_app

    st = ApiSettings(state_dir=tmp_path, journal_path=tmp_path / "j.jsonl", runs_dir=tmp_path / "runs", token="x")
    c = TestClient(create_app(st))
    ok = {"Authorization": "Bearer x"}
    for ruta in ("/mercado", "/escaner", "/riesgo", "/paper-real"):
        assert c.get(ruta).status_code == 401
        assert c.get(ruta, headers=ok).status_code == 200, ruta
