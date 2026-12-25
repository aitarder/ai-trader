"""S30: pantallas nuevas (Mercado en vivo, Escáner, Riesgo, Paper frente a real) sin red ni motor."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from core.contracts import DecisionRecord, Direction, Instrument
from engine.journal import EquityPoint, JsonlJournal
from product_api import pantallas
from risk.limits import load_risk_limits
from tests.helpers_engine import stock
from tests.test_portfolio_ml_weights import T0, decision, signal

LIMITS = load_risk_limits()


def replace_instrument(record: DecisionRecord, instrument: Instrument) -> DecisionRecord:
    """La misma decisión, sobre otro activo."""
    proposal = record.verdict.proposal
    signals = tuple(replace(s, instrument=instrument) for s in proposal.contributing_signals)
    other = replace(proposal, instrument=instrument, contributing_signals=signals)
    return replace(record, verdict=replace(record.verdict, proposal=other))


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
    rows = pantallas.market_view([new, old], status(positions=[]), lambda symbols: dict.fromkeys(symbols, 101.5))
    assert len(rows) == 1
    row = rows[0]
    assert row["simbolo"] == "SPY" and row["precio"] == 101.5 and row["direccion"] == "long"
    assert [v["estrategia"] for v in row["votos"]] == ["trend_v1", "rev"] and row["veredicto"] == "approve"


def test_mercado_incluye_posiciones_sin_decision_con_su_precio() -> None:
    rows = pantallas.market_view([], status(), lambda symbols: {})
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


def test_riesgo_dice_lo_que_de_verdad_pasa_al_llegar_a_cada_limite() -> None:
    """Decía «salta el kill-switch» y «sin apalancamiento» aunque la config lo tuviera manual (#39) y con margen."""

    def limit(name: str, **changes: Any) -> dict[str, Any]:
        view = pantallas.risk_view(status(), replace(LIMITS, **changes), [])
        found: dict[str, Any] = next(x for x in view["limites"] if x["nombre"] == name)
        return found

    assert "NO se para solo" in limit("Caída máxima total", kill_switch_auto=False)["explicacion"]
    assert "salta el kill-switch" in limit("Caída máxima total", kill_switch_auto=True)["explicacion"]
    assert "margen" in limit("Exposición total", max_gross_exposure=1.5)["explicacion"]
    assert "sin apalancamiento" in limit("Exposición total", max_gross_exposure=1.0)["explicacion"]


def test_riesgo_mide_cada_posicion_contra_el_tope_de_su_clase() -> None:
    """Un ETF al 40 % (tope 60 %) salía como el doble del máximo, y una acción al 19 % (tope 20 %) no se veía."""
    limits = replace(LIMITS, max_exposure_per_asset=0.2, max_exposure_by_class={"etf": 0.6})
    held = [
        {"symbol": "SPY", "asset_class": "etf", "quantity": 40, "avg_price": 100.0, "last_price": 100.0, "stop": 97.0},
        {"symbol": "KO", "asset_class": "stock", "quantity": 19, "avg_price": 100.0, "last_price": 100.0, "stop": 97.0},
    ]

    def biggest(positions: list[dict[str, Any]]) -> tuple[float, float]:
        view = pantallas.risk_view(status(positions=positions), limits, [])
        row = next(x for x in view["limites"] if x["nombre"] == "Mayor posición")
        return row["usado"], row["limite"]

    assert biggest(held[:1]) == (0.4, 0.6)
    assert biggest(held) == (0.19, 0.2)
    assert biggest([]) == (0.0, 0.2)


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


@pytest.mark.parametrize("content", ["", "{a medias", "[1, 2]"])
def test_escaner_con_la_lista_danada_trae_las_mismas_claves(tmp_path: Path, content: str) -> None:
    path = tmp_path / "realtime_universe.json"
    without = pantallas.scanner_view(path)
    path.write_text(content, encoding="utf-8")
    view = pantallas.scanner_view(path)
    assert view["activo"] is False and "No se pudo leer" in view["explicacion"]
    assert view.keys() == without.keys()


def test_mercado_mira_el_almacen_una_vez_y_no_una_por_activo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Con 100 activos tardaba 9 s (la app espera 8) porque recorría todos los archivos por cada activo."""
    pytest.importorskip("pyarrow")
    from fastapi.testclient import TestClient

    from core.contracts import Bar
    from data.store import ParquetBackend
    from product_api.app import ApiSettings, create_app

    insts = [stock(f"S{k:02d}") for k in range(12)]
    journal = JsonlJournal(tmp_path / "j.jsonl")
    for k, inst in enumerate(insts):
        root = tmp_path / "velas" / ("" if k % 2 else "marco_30m")
        bars = [
            Bar(inst, T0 + timedelta(hours=h), T0 + timedelta(hours=h + 1), 10.0, 12.0, 9.0, 10.0 + k / 100 + h, 1.0)
            for h in range(2)
        ]
        ParquetBackend(root).save(inst, bars)
        journal.record(replace_instrument(decision(T0, [signal("trend_v1", Direction.LONG, T0)]), inst))
    listed: list[Path] = []
    real = ParquetBackend.instruments

    def counting(self: ParquetBackend) -> list[Instrument]:
        listed.append(self._root)
        return real(self)

    monkeypatch.setattr(ParquetBackend, "instruments", counting)
    monkeypatch.setattr(ParquetBackend, "load", lambda *_: pytest.fail("no hace falta leer todas las velas"))
    st = ApiSettings(
        state_dir=tmp_path, journal_path=tmp_path / "j.jsonl", runs_dir=tmp_path, store_path=tmp_path / "velas"
    )
    rows = TestClient(create_app(st)).get("/mercado").json()["activos"]
    assert {r["simbolo"]: r["precio"] for r in rows} == {f"S{k:02d}": 11.0 + k / 100 for k in range(12)}
    assert len(listed) == len(set(listed)) == 4  # la carpeta de 1 h, la de 30 min, la de 15 min y la de 1 día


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
