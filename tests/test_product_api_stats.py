"""S7b: estadísticas del agente y chat (cliente de Claude falso, sin red)."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from core.contracts import Direction, Fill, RiskDecision
from engine.journal import EquityPoint, JsonlJournal
from engine_ai.client import ClaudeReply, LabConfig
from product_api.app import ApiSettings, create_app
from product_api.chat import ChatTurn, build_prompt
from product_api.stats import agent_stats
from tests.test_portfolio_ml_weights import SPY, T0, decision, signal


def _book() -> tuple[list, list[Fill], list[EquityPoint]]:  # type: ignore[type-arg]
    """3 operaciones en SPY: +18, −12, +8 netas (2 de costes cada una). trend vota a favor; mr, en contra."""
    decisions, fills, equity = [], [], []
    results = [(100.0, 110.0), (100.0, 95.0), (100.0, 105.0)]
    eq = 10_000.0
    for i, (buy, sell) in enumerate(results):
        at = T0 + timedelta(days=10 * i)
        sigs = [signal("trend_v1", Direction.LONG, at), signal("mr_v1", Direction.SHORT, at)]
        decisions.append(decision(at, sigs))
        fills.append(Fill(SPY, at + timedelta(days=1), 2.0, buy, 1.0))
        fills.append(Fill(SPY, at + timedelta(days=3), -2.0, sell, 1.0))
        eq += 2 * (sell - buy) - 2
        equity.append(EquityPoint(at + timedelta(days=3), eq, eq, 10_000.0, 0.0, False))
    return decisions, fills, equity


def test_resumen_aciertos_y_profit_factor() -> None:
    d, f, e = _book()
    s = agent_stats(d, f, e)
    r = s["resumen"]
    assert r["operaciones"] == 3 and r["ganadoras"] == 2 and r["perdedoras"] == 1
    assert abs(r["acierto"] - 2 / 3) < 1e-9
    assert r["resultado_neto"] == 14.0 and r["ganancias"] == 26.0 and r["perdidas"] == -12.0
    assert abs(r["profit_factor"] - 26 / 12) < 1e-9
    assert r["mejor"] == 18.0 and r["peor"] == -12.0 and r["costes_totales"] == 6.0
    assert s["decisiones"]["approve"] == 3 and s["por_activo"][0]["simbolo"] == "SPY"
    assert len(s["por_mes"]) >= 1 and s["atribuidas"] == 3
    assert s["operaciones"][0]["cerrada"] > s["operaciones"][-1]["cerrada"]  # lo más reciente primero


def test_atribucion_por_estrategia() -> None:
    d, f, e = _book()
    by = {x["id"]: x for x in agent_stats(d, f, e)["por_estrategia"]}
    assert by["trend_v1"]["a_favor"]["operaciones"] == 3 and abs(by["trend_v1"]["acierto_voto"] - 2 / 3) < 1e-9
    assert by["mr_v1"]["en_contra"] == 3 and abs(by["mr_v1"]["acierto_voto"] - 1 / 3) < 1e-9


def test_sin_operaciones_todo_null_no_nan() -> None:
    s = agent_stats([], [], [])
    assert s["resumen"]["operaciones"] == 0 and s["resumen"]["acierto"] is None
    assert s["resumen"]["profit_factor"] is None and s["cuenta"]["rentabilidad"] is None


def test_filtro_desde() -> None:
    d, f, e = _book()
    s = agent_stats(d, f, e, since=(T0 + timedelta(days=15)).date())
    assert s["resumen"]["operaciones"] == 1


def test_una_posicion_abierta_antes_del_periodo_no_descuadra_las_siguientes() -> None:
    """``desde`` cae con la segunda operación abierta: su venta parecía un corto nuevo, la compra siguiente lo
    «cerraba», y el periodo salía con una operación inventada, el resultado cambiado y una posición abierta de más."""
    d, f, e = _book()
    s = agent_stats(d, f, e, since=(T0 + timedelta(days=12)).date())  # la 2.ª se abre el día 11 y se cierra el 13
    r = s["resumen"]
    assert (r["operaciones"], r["resultado_neto"], r["abiertas"]) == (2, -12.0 + 8.0, 0)
    assert [(o["direccion"], o["resultado_neto"]) for o in s["operaciones"]] == [("long", 8.0), ("long", -12.0)]
    assert s["atribuidas"] == 2, "la decisión que la abrió es de antes del periodo, y cuenta"
    # lo que sí es del periodo: decisiones, ejecuciones y costes
    assert s["decisiones"]["total"] == 1 and r["ejecuciones"] == 3 and r["costes_totales"] == 3.0


def test_la_decision_de_entrada_es_la_ultima_no_bloqueada_de_ese_sentido() -> None:
    def at(hour: int) -> datetime:
        return T0 + timedelta(hours=hour)

    long, short = Direction.LONG, Direction.SHORT
    blocked = decision(at(3), [signal("bloqueada", long, at(3))])
    blocked = replace(blocked, verdict=replace(blocked.verdict, decision=RiskDecision.BLOCK, approved_quantity=0.0))
    decisions = [
        decision(at(2), [signal("buena", long, at(2))]),
        decision(at(1), [signal("vieja", long, at(1))]),
        blocked,
        decision(at(3), [signal("al_reves", short, at(3))], short),
        decision(at(9), [signal("tarde", long, at(9))]),
    ]
    fills = [Fill(SPY, at(4), 1.0, 100.0, 0.0), Fill(SPY, at(8), -1.0, 101.0, 0.0)]
    s = agent_stats(decisions, fills, [])
    assert [x["id"] for x in s["por_estrategia"]] == ["buena"]
    s = agent_stats(decisions[-1:], fills, [])  # sin ninguna antes de abrir: no se atribuye a nadie
    assert s["atribuidas"] == 0 and s["por_estrategia"] == []


class FakeClaude:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def complete(self, system: str, prompt: str, *, max_tokens: int) -> ClaudeReply:
        self.prompts.append(prompt)
        return ClaudeReply("Llevas 3 operaciones, 2 ganadoras.", "claude-opus-5-5", 1000, 100)


def _api(tmp: Path, fake: FakeClaude, budget: float = 5.0) -> TestClient:
    d, f, e = _book()
    j = JsonlJournal(tmp / "j.jsonl")
    for x in d:
        j.record(x)
    for x in f:
        j.record_fill(x, "paper")
    for x in e:
        j.record_equity(x, "paper")
    j.close()
    st = ApiSettings(state_dir=tmp, journal_path=tmp / "j.jsonl", runs_dir=tmp / "runs")
    lab = LabConfig(monthly_budget_usd=budget, spend_path=tmp / "spend.json")
    return TestClient(create_app(st, chat_factory=lambda cfg: fake, lab_config=lab))


def test_api_estadisticas(tmp_path: Path) -> None:
    body = _api(tmp_path, FakeClaude()).get("/estadisticas").json()
    assert body["resumen"]["operaciones"] == 3 and body["cuenta"]["max_drawdown"] is not None


def test_chat_manda_datos_e_historial_y_apunta_gasto(tmp_path: Path) -> None:
    fake = FakeClaude()
    c = _api(tmp_path, fake)
    assert c.get("/chat").json()["disponible"] is True
    r = c.post(
        "/chat",
        json={"pregunta": "¿Qué tal vamos?", "historial": [{"rol": "usuario", "texto": "hola"}]},
    )
    assert r.status_code == 200 and "2 ganadoras" in r.json()["respuesta"]
    assert r.json()["coste_usd"] > 0 and (tmp_path / "spend.json").exists()
    prompt = fake.prompts[0]
    assert "¿Qué tal vamos?" in prompt and "Usuario: hola" in prompt and '"operaciones": 3' in prompt
    assert c.post("/chat", json={"pregunta": ""}).status_code == 422


def test_chat_sin_presupuesto_da_503(tmp_path: Path) -> None:
    c = _api(tmp_path, FakeClaude(), budget=0.0)
    r = c.post("/chat", json={"pregunta": "hola"})
    assert r.status_code == 503 and "presupuesto" in r.json()["detail"]


def test_prompt_limita_historial() -> None:
    hist = [ChatTurn("usuario", f"m{i}") for i in range(30)]
    p = build_prompt("q", hist, {})
    assert "m29" in p and "m5" not in p
