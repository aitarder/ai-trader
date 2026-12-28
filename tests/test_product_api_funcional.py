"""S7e: salud, CSV, detalle de decisión, filtros, comparar backtests, informe semanal y validación desde la app.

Casi todo se prueba llamando a las funciones (corre sin ``fastapi``); los tests de rutas reales usan ``importorskip``.
"""

from __future__ import annotations

import csv
import io
import os
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.contracts import (
    AssetClass,
    DecisionRecord,
    Direction,
    Fill,
    RiskDecision,
    RiskVerdict,
    TradeProposal,
)
from engine.journal import EquityPoint, JsonlJournal, decision_to_dict
from engine.live import LiveAsset, LiveConfig
from portfolio.ml_weights import MLConfig, ModelStore, WeightModel
from product_api import funcional
from product_api.validacion import ValidationProblem, ValidationRunner
from tests.helpers_engine import stock
from tests.test_portfolio_ml_weights import SPY, T0, decision, signal, world

NOW = T0 + timedelta(days=100)


@dataclass
class Paths:
    """Lo mínimo de ``ApiSettings`` que usa ``funcional.health``."""

    state_dir: Path
    journal_path: Path
    store_path: Path | None = None

    @property
    def status_path(self) -> Path:
        return self.state_dir / "status.json"


def write_journal(
    path: Path, decisions: list[DecisionRecord], fills: list[Fill], equity: Sequence[EquityPoint] = ()
) -> None:
    j = JsonlJournal(path)
    for d in decisions:
        j.record(d)
    for f in fills:
        j.record_fill(f, "paper")
    for e in equity:
        j.record_equity(e, "paper")
    j.close()


def rows_of(decisions: list[DecisionRecord]) -> list[dict[str, Any]]:
    return [
        {"tipo": "decision", "at": d.decided_at.isoformat(), "simbolo": "SPY", **decision_to_dict(d)} for d in decisions
    ]


def parse_csv(content: bytes) -> list[list[str]]:
    assert content.startswith(b"\xef\xbb\xbf")
    return list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))


# --- salud ----------------------------------------------------------------------------------------------------


def status_file(tmp: Path, as_of: datetime, *, kill: bool = False) -> Paths:
    import json

    (tmp / "status.json").write_text(
        json.dumps(
            {
                "as_of": as_of.isoformat(),
                "mode": "paper",
                "kill_switch": {"active": kill, "reason": "prueba" if kill else None},
                "last_step": {"fills": 0, "decisions": 1},
            }
        ),
        encoding="utf-8",
    )
    return Paths(tmp, tmp / "j.jsonl")


def inputs(
    tmp: Path, *, market: bool = True, last_bar: datetime | None = NOW, ibkr_up: bool = True
) -> funcional.HealthInputs:
    return funcional.HealthInputs(
        universe=[SPY],
        max_bar_age=timedelta(hours=96),
        interval=timedelta(minutes=5),
        lock_path=tmp / "live.lock",
        ibkr_host="127.0.0.1",
        ibkr_port=7497,
        market_open=lambda now: market,
        bars_end=lambda inst: last_bar,
        probe=lambda host, port: ibkr_up,
    )


def test_salud_motor_vivo_y_todo_en_orden(tmp_path: Path) -> None:
    s = status_file(tmp_path, NOW - timedelta(minutes=3))
    h = funcional.health(s, inputs(tmp_path), NOW)  # type: ignore[arg-type]
    assert h["ok"] and h["problemas"] == [] and h["motor"]["estado"] == "vivo"
    assert h["velas"][0]["simbolo"] == "SPY" and not h["velas"][0]["atrasada"]
    assert h["ibkr"]["puerto_abierto"] and h["ibkr"]["modo"] == "paper"
    assert h["candado"]["existe"] is False and h["kill_switch"] == {"activo": False, "motivo": None}


def test_salud_parado_con_mercado_abierto_pero_normal_con_mercado_cerrado(tmp_path: Path) -> None:
    s = status_file(tmp_path, NOW - timedelta(hours=3))
    parado = funcional.health(s, inputs(tmp_path, market=True), NOW)  # type: ignore[arg-type]
    assert parado["motor"]["estado"] == "parado" and parado["motor"]["peligro"] and not parado["ok"]
    cerrado = funcional.health(s, inputs(tmp_path, market=False), NOW)  # type: ignore[arg-type]
    assert cerrado["motor"]["estado"] == "esperando_mercado" and cerrado["ok"]
    assert cerrado["motor"]["minutos_desde_ultimo_paso"] == 180


def test_salud_sin_motor_velas_atrasadas_ibkr_y_kill_switch(tmp_path: Path) -> None:
    sin = funcional.health(Paths(tmp_path, tmp_path / "j.jsonl"), inputs(tmp_path), NOW)  # type: ignore[arg-type]
    assert sin["motor"]["estado"] == "sin_datos"
    s = status_file(tmp_path, NOW - timedelta(minutes=1), kill=True)
    h = funcional.health(s, inputs(tmp_path, last_bar=NOW - timedelta(days=10), ibkr_up=False), NOW)  # type: ignore[arg-type]
    assert h["velas"][0]["atrasada"] and h["ibkr"]["puerto_abierto"] is False and h["kill_switch"]["motivo"] == "prueba"
    assert not h["ok"] and len(h["problemas"]) == 3
    none = funcional.health(s, inputs(tmp_path, last_bar=None), NOW)  # type: ignore[arg-type]
    assert none["velas"][0]["atrasada"] and none["velas"][0]["ultima_vela"] is None


def test_salud_candado_reciente_y_atascado(tmp_path: Path) -> None:
    s = status_file(tmp_path, NOW - timedelta(minutes=1))
    lock = tmp_path / "live.lock"
    lock.write_text("pid 123 desde ahora", encoding="utf-8")
    now = datetime.now(UTC)
    fresh = funcional.health(s, inputs(tmp_path), now)  # type: ignore[arg-type]
    assert fresh["candado"]["existe"] and not fresh["candado"]["atascado"]
    old = time.time() - 3 * 3600
    os.utime(lock, (old, old))
    stuck = funcional.health(s, inputs(tmp_path), now)  # type: ignore[arg-type]
    assert stuck["candado"]["atascado"] and "lo quita él solo" in stuck["candado"]["texto"] and not stuck["ok"]


def test_salud_el_candado_desaparece_mientras_se_lee(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """El motor quita el candado al acabar cada paso: si pasaba entre mirar y leer, la pantalla de Salud daba error."""
    s = status_file(tmp_path, NOW - timedelta(minutes=1))
    lock = tmp_path / "live.lock"
    lock.write_text("pid 123", encoding="utf-8")
    original = Path.read_text

    def gone(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == lock:
            raise FileNotFoundError(str(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", gone)
    h = funcional.health(s, inputs(tmp_path), NOW)  # type: ignore[arg-type]
    assert h["candado"]["existe"] is False and h["motor"]["estado"] == "vivo"


def test_salud_conoce_festivos_y_cierres_a_las_13_como_el_motor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """En festivo el motor en tiempo real no da pasos y la salud decía «Parado o atascado: el mercado está abierto»."""
    config = LiveConfig.from_config()
    stocks = tuple(a for a in config.assets if a.instrument.asset_class is AssetClass.STOCK) or (
        LiveAsset(stock("AAPL"), "yahoo:1h"),
    )
    for enabled, christmas, eve_afternoon in ((True, False, False), (False, True, True)):
        live = replace(config, assets=stocks, realtime=replace(config.realtime, enabled=enabled))
        monkeypatch.setattr(LiveConfig, "from_config", classmethod(lambda cls, live=live: live))
        got = funcional.default_health_inputs(Paths(tmp_path, tmp_path / "j.jsonl", tmp_path))  # type: ignore[arg-type]
        assert got is not None
        assert got.market_open(datetime(2026, 12, 23, 17, 0, tzinfo=UTC)) is True  # un miércoles normal
        assert got.market_open(datetime(2026, 12, 25, 17, 0, tzinfo=UTC)) is christmas
        assert got.market_open(datetime(2026, 12, 24, 20, 30, tzinfo=UTC)) is eve_afternoon


def test_salud_ve_que_no_llegan_velas_con_la_bolsa_abierta(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Yahoo puede dejar de dar velas sin dar ningún error: el bot no decidía nada y la salud decía «Todo en orden»
    hasta que pasaban de ``max_bar_age_hours`` (4 días)."""
    config = replace(LiveConfig.from_config(), assets=(LiveAsset(stock("AAPL"), "yahoo:1h"),))
    monkeypatch.setattr(LiveConfig, "from_config", classmethod(lambda cls: config))
    got = funcional.default_health_inputs(Paths(tmp_path, tmp_path / "j.jsonl", tmp_path))  # type: ignore[arg-type]
    assert got is not None

    def problems(now: datetime, last_bar: datetime) -> list[str]:
        s = status_file(tmp_path, now - timedelta(minutes=3))
        there = replace(got, bars_end=lambda _: last_bar, probe=lambda *_: True)
        return funcional.health(s, there, now)["problemas"]  # type: ignore[arg-type, no-any-return]

    yesterday = datetime(2026, 12, 22, 21, 0, tzinfo=UTC)
    opens = datetime(2026, 12, 23, 14, 30, tzinfo=UTC)
    assert problems(opens + timedelta(minutes=70), yesterday) == []  # la primera vela del día acaba de cerrar
    assert problems(opens + timedelta(hours=2), yesterday) == ["Vela atrasada: AAPL."]
    assert problems(opens + timedelta(hours=2), opens + timedelta(hours=1)) == []
    assert problems(opens + timedelta(hours=9), opens + timedelta(hours=1)) == []  # ya cerró: no se puede saber
    christmas = datetime(2026, 12, 25, 17, 0, tzinfo=UTC)
    assert problems(christmas, datetime(2026, 12, 24, 18, 0, tzinfo=UTC)) == []


def test_salud_con_velas_diarias_no_avisa_tras_un_puente(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """El lunes 28-12, de 21:00 a 22:00 UTC, la última vela diaria (la del jueves) pasaba de 4 días y la app avisaba de
    que todas iban atrasadas, justo antes de decidir. Si de verdad falta la del día, sí avisa."""
    config = replace(LiveConfig.from_config(), assets=(LiveAsset(stock("AAPL"), "yahoo:1d"),))
    monkeypatch.setattr(LiveConfig, "from_config", classmethod(lambda cls: config))
    got = funcional.default_health_inputs(Paths(tmp_path, tmp_path / "j.jsonl", tmp_path))  # type: ignore[arg-type]
    assert got is not None

    def problems(now: datetime, last_bar: datetime) -> list[str]:
        s = status_file(tmp_path, now - timedelta(minutes=3))
        there = replace(got, bars_end=lambda _: last_bar, probe=lambda *_: True)
        return funcional.health(s, there, now)["problemas"]  # type: ignore[arg-type, no-any-return]

    wednesday, thursday, monday = (datetime(2026, 12, d, 21, 0, tzinfo=UTC) for d in (23, 24, 28))
    late = ["Vela atrasada: AAPL."]
    assert problems(datetime(2026, 12, 28, 15, 0, tzinfo=UTC), thursday) == []
    assert problems(datetime(2026, 12, 28, 21, 30, tzinfo=UTC), thursday) == []
    assert problems(datetime(2026, 12, 28, 22, 5, tzinfo=UTC), monday) == []
    assert problems(datetime(2026, 12, 28, 23, 0, tzinfo=UTC), thursday) == late  # la del lunes no ha llegado
    assert problems(datetime(2026, 12, 28, 15, 0, tzinfo=UTC), wednesday) == late  # falta la de Nochebuena


def test_salud_ultima_decision_bloqueada(tmp_path: Path) -> None:
    at = NOW - timedelta(minutes=10)
    p = TradeProposal(SPY, at, Direction.LONG, 0.6, 0.01, 0.05, (signal("a", Direction.LONG, at),), "t")
    blocked = DecisionRecord(at, RiskVerdict(p, RiskDecision.BLOCK, 0.0, ("drawdown en el límite",), 0.0), "paper")
    s = status_file(tmp_path, NOW)
    write_journal(s.journal_path, [decision(NOW - timedelta(days=1), []), blocked], [])
    h = funcional.health(s, inputs(tmp_path), NOW)  # type: ignore[arg-type]
    assert h["ultima_bloqueada"] == {"at": at.isoformat(), "simbolo": "SPY", "motivos": ["drawdown en el límite"]}


# --- filtros del diario ---------------------------------------------------------------------------------------


def test_filtros_fechas_estrategia_veredicto_y_resultado(tmp_path: Path) -> None:
    decisions, fills = world(40)
    write_journal(tmp_path / "j.jsonl", decisions, fills)
    rows = rows_of(decisions)
    path = tmp_path / "j.jsonl"
    day = (T0 + timedelta(days=30)).date()
    got = funcional.refine_entries(rows, path, since=day, until=day + timedelta(days=5))
    assert 1 < len(got) < 5 and all(
        day.isoformat() <= r["at"][:10] <= (day + timedelta(days=5)).isoformat() for r in got
    )
    assert len(funcional.refine_entries(rows, path, strategy="good")) == 40
    assert funcional.refine_entries(rows, path, strategy="no_existe") == []
    assert len(funcional.refine_entries(rows, path, verdict="approve")) == 40
    assert funcional.refine_entries(rows, path, verdict="block") == []
    wins = funcional.refine_entries(rows, path, outcome="ganadora")
    losses = funcional.refine_entries(rows, path, outcome="perdedora")
    assert len(wins) + len(losses) == 40 and wins and losses
    # un filtro de decisión deja fuera ejecuciones y avisos
    mixed = rows + [{"tipo": "fill", "at": NOW.isoformat(), "simbolo": "SPY"}]
    assert all(r["tipo"] == "decision" for r in funcional.refine_entries(mixed, path, strategy="good"))
    with pytest.raises(funcional.Problem):
        funcional.refine_entries(rows, path, verdict="otro")
    with pytest.raises(funcional.Problem):
        funcional.refine_entries(rows, path, outcome="otro")


# --- CSV ------------------------------------------------------------------------------------------------------


def test_csv_del_diario_con_bom_y_sin_formulas(tmp_path: Path) -> None:
    decisions, fills = world(2)
    rows = rows_of(decisions) + [
        {"tipo": "note", "at": NOW.isoformat(), "simbolo": None, "mensaje": '=HYPERLINK("http://x")'},
        {"tipo": "fill", "at": NOW.isoformat(), "simbolo": "SPY", "quantity": -3.0, "price": 101.5, "costs": 1.0},
    ]  # fmt: skip
    table = parse_csv(funcional.diary_csv(rows))
    assert table[0][:3] == ["fecha", "tipo", "simbolo"] and len(table) == 5
    decision_row = table[1]
    assert decision_row[1] == "decision" and decision_row[4] == "approve" and "good:" in decision_row[8]
    note_row = table[3]
    assert note_row[13].startswith("'=HYPERLINK")  # no se ejecuta como fórmula
    fill_row = table[4]
    assert fill_row[10:13] == ["-3.0", "101.5", "1.0"]  # los números negativos siguen siendo números


def test_csv_de_operaciones_incluye_todas_y_netas_de_costes(tmp_path: Path) -> None:
    decisions, fills = world(320)
    write_journal(tmp_path / "j.jsonl", decisions, fills)
    table = parse_csv(funcional.trades_csv(tmp_path / "j.jsonl"))
    assert len(table) == 321 and table[0][4] == "resultado_neto"  # la lista de la pantalla se corta en 300
    assert float(table[1][4]) in (pytest.approx(28.0), pytest.approx(-32.0)) and float(table[1][6]) == 2.0
    assert "good:" in table[1][8]
    assert len(parse_csv(funcional.trades_csv(tmp_path / "no_hay.jsonl"))) == 1  # solo la cabecera


def test_csv_de_estadisticas(tmp_path: Path) -> None:
    from product_api.stats import agent_stats

    decisions, fills = world(30)
    table = parse_csv(funcional.stats_csv(agent_stats(decisions, fills, [])))
    groups = {r[0] for r in table[1:]}
    assert {"resumen", "mes", "activo", "sentido", "estrategia", "cuenta"} <= groups
    assert any(r[0] == "estrategia" and r[1] == "good" and r[10] != "" for r in table)
    assert all(len(r) == len(funcional.STATS_HEADER) for r in table)


# --- detalle de una decisión ----------------------------------------------------------------------------------

REASON = (
    "long: votación +0.640 → p=0.742 [good+extra=+0.80×1.00, noise=-0.10×0.50]; "
    "Monte Carlo medium p=0.610 (media +1.20%, stop 18% de caminos); stop 5.00%; costes ida y vuelta 0.100%"
)


def test_parse_reason_del_director() -> None:
    parsed = funcional.parse_reason(REASON)
    assert parsed is not None
    assert parsed["votacion"]["probabilidad"] == 0.742
    assert parsed["votacion"]["grupos"][0] == {"estrategias": ["good", "extra"], "voto": 0.8, "peso_correlacion": 1.0}
    assert parsed["monte_carlo"] == {"horizonte": "medium", "probabilidad": 0.61, "media": 0.012, "toca_stop": 0.18}
    assert funcional.parse_reason("texto libre") is None


def test_detalle_de_una_decision(tmp_path: Path) -> None:
    at = T0
    sigs = (signal("good", Direction.LONG, at), signal("noise", Direction.SHORT, at))
    p = TradeProposal(SPY, at, Direction.LONG, 0.61, 0.01, 0.05, sigs, REASON)
    checks = {"gross_exposure": True, "drawdown": False}
    verdict = RiskVerdict(p, RiskDecision.REDUCE, 7.0, ("exposición recortada",), 2.0, checks)
    record = DecisionRecord(at, verdict, "paper")
    fills = [
        Fill(SPY, at + timedelta(hours=13), 7.0, 100.0, 1.0),
        Fill(SPY, at + timedelta(days=2), -7.0, 103.0, 1.0),
    ]
    write_journal(tmp_path / "j.jsonl", [record], fills)
    store = ModelStore(tmp_path / "m.json")
    store.versions.append(
        WeightModel(1, at - timedelta(days=1), at - timedelta(days=2), 100, {"good": 1.8, "noise": 0.4}, True)
    )
    store.versions.append(
        WeightModel(2, at + timedelta(days=50), at, 150, {"good": 0.1, "noise": 0.1}, True)
    )  # posterior
    store.save()

    d = funcional.decision_detail(tmp_path / "j.jsonl", at.isoformat(), "SPY", tmp_path / "m.json")
    assert d["version_modelo"] == 1  # el modelo vigente ese día, no el posterior
    votos = {v["estrategia"]: v for v in d["votos"]}
    assert votos["good"]["peso_ml"] == 1.8 and votos["noise"]["direccion"] == "short"
    assert d["director"]["probabilidad_final"] == 0.61 and d["director"]["limita"] == "monte_carlo"
    assert d["director"]["monte_carlo"]["probabilidad"] == 0.61 and d["director"]["votacion"]["probabilidad"] == 0.742
    assert d["riesgo"]["veredicto"] == "reduce" and d["riesgo"]["motivos"] == ["exposición recortada"]
    assert {"clave": "gross_exposure", "superado": True} in d["riesgo"]["checks"]
    e = d["ejecucion"]
    assert len(e["ejecuciones"]) == 2 and e["costes_totales"] == 2.0
    assert e["operacion"]["neto"] == pytest.approx(19.0)  # +21 bruto − 2 de costes

    with pytest.raises(funcional.Problem) as err:
        funcional.decision_detail(tmp_path / "j.jsonl", at.isoformat(), "QQQ", tmp_path / "m.json")
    assert err.value.status == 404
    with pytest.raises(funcional.Problem) as bad:
        funcional.decision_detail(tmp_path / "j.jsonl", "ayer", "SPY", tmp_path / "m.json")
    assert bad.value.status == 422


def test_el_peso_ml_de_una_decision_es_el_de_sus_velas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """El ML de las velas de 1 día va en otro archivo: al cambiar, las decisiones de antes no pierden sus pesos."""
    monkeypatch.setattr(MLConfig, "from_config", lambda: MLConfig(model_path=tmp_path / "m.json"))
    for name, weight in (("m.json", 1.8), ("m_1d.json", 0.4)):
        store = ModelStore(tmp_path / name)
        store.versions.append(WeightModel(1, T0, T0, 100, {"good": weight}, True))
        store.save()
    times = {None: T0 + timedelta(days=1), "1d": T0 + timedelta(days=30)}
    for frame, at in times.items():
        journal = JsonlJournal(tmp_path / "j.jsonl", frame_of=dict.fromkeys([SPY], frame).get)
        journal.record(decision(at, [signal("good", Direction.LONG, at)]))
    weights = [
        funcional.decision_detail(tmp_path / "j.jsonl", at.isoformat(), "SPY")["votos"][0]["peso_ml"]
        for at in times.values()
    ]
    assert weights == [1.8, 0.4]


# --- comparar backtests ---------------------------------------------------------------------------------------


def eq(day: int, value: float) -> EquityPoint:
    return EquityPoint(T0 + timedelta(days=day), value, value, 10_000.0, 0.0, False)


def test_comparar_backtests(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    for name, mult in (("a", 1.001), ("b", 0.999)):
        (runs / name).mkdir(parents=True)
        decisions, fills = world(10)
        write_journal(runs / name / "journal.jsonl", decisions, fills, [eq(i, 10_000 * mult**i) for i in range(60)])
    out = funcional.compare_runs(runs, ["a", "b"], points=20)
    a, b = out["backtests"]
    assert (
        a["nombre"] == "a"
        and a["curva"][0]["valor"] == 100.0
        and a["curva"][-1]["valor"] > 100 > b["curva"][-1]["valor"]
    )
    assert len(a["curva"]) <= 22 and a["metricas"]["operaciones"] == 10 and a["metricas"]["rentabilidad"] > 0
    assert b["metricas"]["rentabilidad"] < 0
    for bad, status in ((["a"], 422), (["a", "../x"], 422), (["a", "no_existe"], 404), (["a", "a"], 422)):
        with pytest.raises(funcional.Problem) as err:
            funcional.compare_runs(runs, bad)
        assert err.value.status == status


# --- informe semanal ------------------------------------------------------------------------------------------


def test_informe_semanal(tmp_path: Path) -> None:
    decisions, fills = world(30)
    write_journal(tmp_path / "j.jsonl", decisions, fills, [eq(i, 10_000 + 10 * i) for i in range(0, 90, 3)])
    store = ModelStore(tmp_path / "m.json")
    store.versions.append(WeightModel(1, T0 + timedelta(days=5), T0, 100, {"good": 1.2}, True))
    store.versions.append(WeightModel(2, T0 + timedelta(days=40), T0, 100, {"good": 1.6}, True, notes="aprobado"))
    store.save()
    until = (T0 + timedelta(days=41)).date()
    r = funcional.weekly_report(tmp_path / "j.jsonl", until, tmp_path / "m.json")
    assert r["desde"] == (until - timedelta(days=6)).isoformat() and r["hasta"] == until.isoformat()
    assert 1 <= r["operaciones"] <= 4 and r["poca_muestra"]
    assert r["decisiones"]["total"] > 0 and r["decisiones"]["approve"] == r["decisiones"]["total"]
    assert r["cuenta"]["inicio"] < r["cuenta"]["fin"]
    assert [v["version"] for v in r["aprendizaje"]["versiones"]] == [2]
    assert r["aprendizaje"]["versiones"][0]["cambios"] == {"good": pytest.approx(0.4)}
    assert "versión 2" in r["texto"] and "operaciones cerradas" in r["texto"]
    assert len(r["mejores"]) + len(r["peores"]) == r["operaciones"]
    quiet = funcional.weekly_report(tmp_path / "j.jsonl", (T0 + timedelta(days=900)).date(), tmp_path / "m.json")
    assert quiet["operaciones"] == 0 and "No se cerró ninguna operación" in quiet["texto"]
    assert "no se reentrenó" in quiet["aprendizaje"]["texto"]
    empty = funcional.weekly_report(tmp_path / "no_hay.jsonl", date(2026, 12, 6), tmp_path / "m.json")
    assert empty["operaciones"] == 0 and empty["cuenta"]["inicio"] is None


def test_una_semana_con_una_sola_operacion_se_cuenta_en_singular(tmp_path: Path) -> None:
    decisions, fills = world(1)
    write_journal(tmp_path / "j.jsonl", decisions, fills, [eq(0, 10_000)])
    text = funcional.weekly_report(tmp_path / "j.jsonl", T0.date() + timedelta(days=6))["texto"]
    assert text.startswith("1 operación cerrada (1 ganadora): ")
    assert "El director tomó 1 decisión: 1 aprobada, 0 reducidas y 0 bloqueadas por riesgo." in text


# --- validación en segundo plano ------------------------------------------------------------------------------


def fake_launcher(lines: list[str], code: int = 0, seen: list[list[str]] | None = None) -> Callable[..., Any]:
    def launch(args: list[str]) -> tuple[Iterable[str], Callable[[], int]]:
        if seen is not None:
            seen.append(args)
        return iter(lines), lambda: code

    return launch


def runner(tmp: Path, launcher: Callable[..., Any], internet: bool = True) -> ValidationRunner:
    return ValidationRunner(tmp / "reports", strategy_count=lambda: 2, launcher=launcher, internet=lambda: internet)


def test_validacion_progreso_e_informe(tmp_path: Path) -> None:
    seen: list[list[str]] = []
    lines = [
        "Validando trend_v1...",
        "  trend_v1: pasa",
        "Validando breakout_v1...",
        "",
        "Informe: /x/reports/validacion_2026-12-08.md",
    ]
    r = runner(tmp_path, fake_launcher(lines, seen=seen))
    job = r.start(download=False, quick=True, strategies=None, wait=True).to_dict()
    assert job["estado"] == "terminado" and job["progreso"] == 1.0 and job["informe"] == "validacion_2026-12-08.md"
    assert job["lineas"][0] == "Validando trend_v1..." and "" not in job["lineas"]
    assert seen[0] == ["--salida", str(tmp_path / "reports"), "--rapido"]
    full = runner(tmp_path, fake_launcher([], seen=seen)).start(
        download=True, quick=False, strategies=["trend_v1"], wait=True
    )
    assert seen[1] == ["--salida", str(tmp_path / "reports"), "--descargar", "--estrategias", "trend_v1"]
    assert full.total == 1


def test_validacion_error_conflicto_internet_e_ids(tmp_path: Path) -> None:
    bad = runner(tmp_path, fake_launcher(["Validando trend_v1...", "AVISO: 2 descarga(s) fallaron: SPY"], code=2))
    job = bad.start(download=False, quick=True, strategies=None, wait=True).to_dict()
    assert job["estado"] == "error" and job["aviso_internet"] and "falte internet" in job["error"]

    offline = runner(tmp_path, fake_launcher([]), internet=False)
    with pytest.raises(ValidationProblem) as err:
        offline.start(download=True, quick=True, strategies=None)
    assert err.value.status == 503 and "No hay internet" in err.value.detail
    offline.start(download=False, quick=True, strategies=None, wait=True)  # sin descargar no necesita internet

    with pytest.raises(ValidationProblem) as unsafe:
        runner(tmp_path, fake_launcher([])).start(download=False, quick=True, strategies=["x; rm -rf /"])
    assert unsafe.value.status == 422

    def crash(args: list[str]) -> Any:
        raise OSError("sin python")

    broken = runner(tmp_path, crash).start(download=False, quick=True, strategies=None, wait=True)
    assert broken.status == "error" and "sin python" in broken.error

    import threading

    gate = threading.Event()

    def slow(args: list[str]) -> tuple[Iterable[str], Callable[[], int]]:
        def gen() -> Iterable[str]:
            gate.wait(5)
            yield "Validando a..."

        return gen(), lambda: 0

    busy = runner(tmp_path, slow)
    first = busy.start(download=False, quick=True, strategies=None)
    with pytest.raises(ValidationProblem) as conflict:
        busy.start(download=False, quick=True, strategies=None)
    assert conflict.value.status == 409
    gate.set()
    for _ in range(100):
        if first.status != "en_marcha":
            break
        time.sleep(0.02)
    assert first.status == "terminado"


# --- rutas reales (necesitan fastapi) -------------------------------------------------------------------------


def test_rutas_reales(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from engine_ai.client import ClaudeReply, LabConfig
    from product_api.app import ApiSettings, create_app

    decisions, fills = world(12)
    write_journal(tmp_path / "j.jsonl", decisions, fills, [eq(i, 10_000 + i) for i in range(30)])
    (tmp_path / "runs" / "a").mkdir(parents=True)
    (tmp_path / "runs" / "b").mkdir(parents=True)
    for n in ("a", "b"):
        write_journal(tmp_path / "runs" / n / "journal.jsonl", decisions, fills, [eq(i, 10_000 + i) for i in range(30)])
    status_file(tmp_path, datetime.now(UTC))

    class Fake:
        def complete(self, system: str, prompt: str, *, max_tokens: int) -> ClaudeReply:
            assert "informe_semanal" in prompt
            return ClaudeReply("Semana tranquila.", "claude-opus-5-5", 1000, 100)

    st = ApiSettings(
        state_dir=tmp_path,
        journal_path=tmp_path / "j.jsonl",
        runs_dir=tmp_path / "runs",
        reports_dir=tmp_path / "reports",
        model_path=tmp_path / "m.json",
        health_inputs=lambda: inputs(tmp_path),
        token="t",
    )
    lab = LabConfig(monthly_budget_usd=5.0, spend_path=tmp_path / "spend.json")
    vr = runner(tmp_path, fake_launcher(["Validando a...", "Informe: reports/v.md"]))
    c = TestClient(create_app(st, chat_factory=lambda cfg: Fake(), lab_config=lab, validation_runner=vr))
    h = {"Authorization": "Bearer t"}

    assert c.get("/salud").status_code == 401
    assert c.get("/salud", headers=h).json()["motor"]["estado"] == "vivo"
    r = c.get("/exportar/operaciones", headers=h)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"] and r.content.startswith(b"\xef\xbb\xbf")
    assert (
        c.get("/exportar/diario", params={"estrategia": "good", "resultado": "ganadora"}, headers=h).status_code == 200
    )
    assert c.get("/exportar/estadisticas", params={"run": "a"}, headers=h).status_code == 200
    assert c.get("/exportar/otra", headers=h).status_code == 404
    assert c.get("/exportar/diario", params={"run": "../x"}, headers=h).status_code == 422
    body = c.get("/diario", params={"estrategia": "good", "veredicto": "approve", "limite": 5}, headers=h).json()
    assert body["total"] == 12 and len(body["entradas"]) == 5
    assert c.get("/diario", params={"veredicto": "x"}, headers=h).status_code == 422
    d0 = decisions[0]
    det = c.get("/diario/decision", params={"at": d0.decided_at.isoformat(), "simbolo": "SPY"}, headers=h)
    assert det.status_code == 200 and det.json()["ejecucion"]["ejecuciones"]
    assert (
        c.get("/diario/decision", params={"at": d0.decided_at.isoformat(), "simbolo": "QQQ"}, headers=h).status_code
        == 404
    )
    assert len(c.get("/backtests/comparar", params={"runs": "a,b"}, headers=h).json()["backtests"]) == 2
    assert c.get("/backtests/comparar", params={"runs": "a"}, headers=h).status_code == 422
    assert c.get("/informe-semanal", params={"hasta": "2024-03-01"}, headers=h).status_code == 200
    ex = c.post("/informe-semanal/explicar", json={"hasta": "2024-03-01"}, headers=h)
    assert ex.status_code == 200 and "tranquila" in ex.json()["respuesta"]
    job = c.post("/validacion", json={"descargar": False}, headers=h)
    assert job.status_code == 202
    for _ in range(100):
        state = c.get(f"/validacion/{job.json()['id']}", headers=h).json()
        if state["estado"] != "en_marcha":
            break
        time.sleep(0.02)
    assert state["estado"] == "terminado" and state["informe"] == "v.md"
    assert len(c.get("/validacion", headers=h).json()["validaciones"]) == 1
    assert c.get("/validacion/nada", headers=h).status_code == 404
