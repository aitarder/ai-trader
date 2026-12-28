"""Informe diario automático: resultado, operaciones, qué filtro frena más y lanzamiento tras el cierre."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from engine.daily_report import DailyReportRunner, build_report, classify, target_day
from engine.journal import MemoryJournal
from engine.narrator import read_entries
from product_api.notificaciones import messages_from_entries

DAY = date(2026, 12, 18)  # viernes
INST = {"symbol": "XOM", "asset_class": "stock", "currency": "USD", "exchange": None}


def _inst(symbol: str) -> dict[str, Any]:
    return {**INST, "symbol": symbol}


def _equity(at: str, value: float) -> dict[str, Any]:
    return {"type": "equity", "mode": "paper", "at": at, "equity": value, "cash": value, "allocated_capital": 10_000.0}


def _fill(at: str, symbol: str, qty: float, price: float, costs: float = 1.0) -> dict[str, Any]:
    return {
        "type": "fill",
        "mode": "paper",
        "at": at,
        "instrument": _inst(symbol),
        "filled_at": at,
        "quantity": qty,
        "price": price,
        "costs": costs,
    }


def _decision(at: str, symbol: str, direction: str, decision: str, reasons: list[str]) -> dict[str, Any]:
    proposal = {
        "instrument": _inst(symbol),
        "direction": direction,
        "reason": "votación [trend_v2=+1]",
        "stop_distance": 0.03,
    }
    return {
        "type": "decision",
        "mode": "paper",
        "at": at,
        "verdict": {"proposal": proposal, "decision": decision, "approved_quantity": 10.0, "reasons": reasons},
        "notes": "@ ~100.0",
    }


def _note(at: str, message: str, symbol: str | None = None) -> dict[str, Any]:
    return {
        "type": "note",
        "mode": "paper",
        "at": at,
        "message": message,
        "instrument": _inst(symbol) if symbol else None,
    }


def _journal() -> list[dict[str, Any]]:
    return [
        _equity("2026-12-17T20:55:00+00:00", 10_000.0),  # cierre del jueves
        _fill("2026-12-17T15:00:00+00:00", "MSFT", -4, 420.0),  # corto abierto el jueves
        _equity("2026-12-18T14:35:00+00:00", 10_010.0),
        _decision("2026-12-18T15:00:00+00:00", "AAPL", "long", "approve", []),
        _fill("2026-12-18T15:05:00+00:00", "AAPL", 10, 100.0),
        _decision(
            "2026-12-18T16:00:00+00:00",
            "UNH",
            "long",
            "block",
            [
                "volatilidad de la cartera 13.6% → limitada al objetivo 10% (entrada al 0%)",
                "la cantidad aprobada redondeada es 0: ...",
            ],
        ),
        _decision(
            "2026-12-18T16:30:00+00:00",
            "JPM",
            "short",
            "block",
            ["JPM cierra por encima de su media de 50 días: un corto iría contra su tendencia"],
        ),
        _decision(
            "2026-12-18T17:00:00+00:00",
            "COST",
            "long",
            "block",
            ["volatilidad de la cartera 12% → limitada al objetivo 10% (entrada al 0%)"],
        ),
        _decision(
            "2026-12-18T17:10:00+00:00",
            "COST",
            "flat",
            "block",
            ["nada que cerrar: no hay posición abierta en este activo"],
        ),
        _note(
            "2026-12-18T17:20:00+00:00",
            "descarte del director: presupuesto diario agotado (5/5 entradas hoy): x",
            "META",
        ),
        _note(
            "2026-12-18T17:25:00+00:00", "pausa por sentido: hoy ya saltaron 2 stops (calendario y apertura)", "AMZN"
        ),
        _note("2026-12-18T17:30:00+00:00", "error en el paso: nada"),  # no es un descarte
        _fill("2026-12-18T19:00:00+00:00", "MSFT", 4, 410.0),  # cierra el corto: +40 − 2 de costes
        _equity("2026-12-18T21:00:00+00:00", 10_100.0),
        _decision("2026-12-19T15:00:00+00:00", "AAPL", "long", "block", ["kill-switch activo"]),  # otro día
    ]


def test_clasifica_los_motivos_por_filtro() -> None:
    assert (
        classify("ya hay 2 posiciones en corto (tope 2): no se suma más riesgo")
        == "Tope de posiciones en el mismo sentido"
    )
    assert (
        classify("el mercado sube (70% del universo sobre su media): no se abren cortos")
        == "Filtro de amplitud del mercado"
    )
    assert classify("sin entrada: beneficio esperado 1.20 veces el riesgo, menos de las 2 exigidas") == (
        "Beneficio esperado < riesgo exigido"
    )
    assert classify("meta-label v3: p(gana tras costes)=0.41") == "Meta-filtro (ML)"
    assert classify("poder de compra 120.00 (1.5 × equity con margen)") == "Efectivo libre"
    assert classify("algo nuevo") == "Otro"


def test_informe_del_dia() -> None:
    report = build_report(_journal(), DAY)
    assert report.equity_start == 10_000.0 and report.equity_end == 10_100.0
    assert len(report.entries) == 1 and "AAPL" in report.entries[0]
    assert [(t.symbol, round(t.net_pnl, 2)) for t in report.closed] == [("MSFT", 38.0)]
    assert report.costs == 2.0
    ranking = report.ranking()
    assert ranking[0][:3] == ("Volatilidad de la cartera", 2, 2)  # UNH y COST; el FLAT bloqueado no cuenta
    labels = {r[0] for r in ranking}
    assert labels == {
        "Volatilidad de la cartera",
        "Filtro de tendencia del valor",
        "Cupo diario de entradas",
        "Pausa por sentido (stops del día)",  # no la confunde con el calendario ni la apertura del paréntesis
    }
    assert report.open_positions == {"AAPL": 10.0}
    text = report.markdown()
    assert "El que más frena: **Volatilidad de la cartera** (2 veces, 40 % de los descartes)" in text
    assert "+1,00 %" in text and "MSFT" in text
    headline = report.headline()
    assert headline.startswith("18-12; cuenta 10.100 $ (+1,0 %)") and "volatilidad de la cartera (2)" in headline


def test_de_una_sola_operacion_se_habla_en_singular() -> None:
    lines = _journal()
    report = build_report(lines, DAY)
    assert "; 1 entrada, 1 cierre (+38 $ netos); 5 descartes, " in report.headline()
    assert "Cerradas 1 (1 gana, 0 pierden): +38 $ netos." in report.phone_text()
    text = report.markdown()
    assert "(1 ganadora, 0 perdedoras)" in text and "## Operaciones (1 entrada, 0 cierres decididos)" in text
    trend = "JPM cierra por encima de su media"
    only = [e for e in lines if e["type"] in ("fill", "equity") or trend in str(e)]
    report = build_report(only, DAY)
    assert "; 1 descarte, el que más frena" in report.headline()
    assert "(1 descarte)" in report.markdown() and "(1 vez, 100 % de los descartes)" in report.markdown()


def test_una_entrada_decidida_tras_el_cierre_cuenta_el_dia_en_que_se_ejecuta() -> None:
    """Con velas de 1 día, el resumen de las 22:20 daba por abierto hoy lo que entraba mañana."""
    trend = ["JPM cierra por encima de su media de 50 días: un corto iría contra su tendencia"]
    lines = [
        _decision("2026-12-17T22:00:00+00:00", "AAPL", "long", "approve", []),
        _fill("2026-12-18T14:30:01+00:00", "AAPL", 6, 100.0),
        _fill("2026-12-18T14:30:02+00:00", "AAPL", 4, 100.0),  # la misma orden, en dos trozos
        _decision("2026-12-18T22:00:00+00:00", "XOM", "short", "approve", []),
        _decision("2026-12-19T05:30:00+00:00", "UNH", "long", "approve", []),  # sábado: entró en la lista de noche
        _decision("2026-12-19T05:30:00+00:00", "JPM", "short", "block", trend),
        _fill("2026-12-21T14:30:01+00:00", "XOM", -10, 90.0),
        _fill("2026-12-21T14:30:01+00:00", "UNH", 10, 300.0),
    ]

    def symbols(texts: list[str]) -> list[str]:
        return [s for text in texts for s in ("AAPL", "XOM", "UNH") if s in text]

    thursday, friday, monday = (build_report(lines, date(2026, 12, d)) for d in (17, 18, 21))
    assert (symbols(thursday.entries), symbols(thursday.queued)) == ([], ["AAPL"])
    assert (symbols(friday.entries), symbols(friday.queued)) == (["AAPL"], ["XOM"])
    assert (symbols(monday.entries), symbols(monday.queued)) == (["XOM", "UNH"], [])
    assert [(d.symbol, d.label) for d in monday.discards] == [("JPM", "Filtro de tendencia del valor")]
    assert friday.discards == []
    assert "0 entradas, 0 cierres (+0 $ netos); 1 entrada para la próxima apertura; " in thursday.headline()
    phone = friday.phone_text()
    assert phone.index("Abiertas hoy (1):") < phone.index("Para la próxima apertura (1):") < phone.index("XOM")
    assert "Para la próxima apertura:" in friday.markdown() and "Para la próxima apertura:" not in monday.markdown()


def test_una_entrada_en_cola_que_no_llega_a_ejecutarse_no_se_cuenta() -> None:
    lines = [
        _decision("2026-12-17T22:00:00+00:00", "AAPL", "long", "approve", []),  # el bróker la rechaza
        _decision("2026-12-18T15:00:00+00:00", "AAPL", "long", "approve", []),
        _fill("2026-12-18T15:00:01+00:00", "AAPL", 10, 100.0),
        _decision("2026-12-18T13:00:00+00:00", "XOM", "long", "approve", []),  # antes de abrir, y tampoco entra
    ]
    report = build_report(lines, DAY)
    assert len(report.entries) == 1 and report.queued == []


def test_dia_objetivo_tras_el_cierre_y_fin_de_semana() -> None:
    assert target_day(datetime(2026, 12, 18, 21, 0, tzinfo=UTC)) == date(2026, 12, 17)  # 16:00 NY: aún no
    assert target_day(datetime(2026, 12, 18, 21, 30, tzinfo=UTC)) == DAY  # 16:30 NY
    assert target_day(datetime(2026, 12, 20, 12, 0, tzinfo=UTC)) == DAY  # domingo → viernes


def test_en_festivo_no_hay_informe_nuevo_ni_aviso_vacio(tmp_path: Path) -> None:
    """El 25-12 (viernes, sin bolsa) salía un «Resumen del día» sin nada que contar."""
    assert target_day(datetime(2026, 12, 25, 22, 0, tzinfo=UTC)) == date(2026, 12, 24)
    assert target_day(datetime(2026, 12, 28, 15, 0, tzinfo=UTC)) == date(2026, 12, 24)  # lunes: aún el jueves
    path = tmp_path / "journal.jsonl"
    path.write_text(json.dumps(_equity("2026-12-24T18:00:00+00:00", 10_000.0)) + "\n", encoding="utf-8")
    journal = MemoryJournal()
    runner = DailyReportRunner(path, tmp_path / "informes", journal, "paper")
    assert runner.tick(datetime(2026, 12, 24, 21, 30, tzinfo=UTC)) is not None
    assert runner.tick(datetime(2026, 12, 25, 21, 30, tzinfo=UTC)) is None
    assert len(journal.notes) == 1


def test_runner_una_vez_por_dia_y_nota_para_el_movil(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in _journal()), encoding="utf-8")
    journal = MemoryJournal()
    runner = DailyReportRunner(path, tmp_path / "informes", journal, "paper")
    after_close = datetime(2026, 12, 18, 21, 30, tzinfo=UTC)
    out = runner.tick(after_close)
    assert out == tmp_path / "informes" / "informe_diario_2026-12-18.md" and out.exists()
    assert (tmp_path / "informes" / "ultimo_informe_diario.md").read_text(encoding="utf-8") == out.read_text(
        encoding="utf-8"
    )
    assert runner.tick(after_close) is None
    # tras reiniciar el motor no lo repite (estado en disco)
    assert DailyReportRunner(path, tmp_path / "informes", journal, "paper").tick(after_close) is None
    assert len(journal.notes) == 1 and journal.notes[0].message.startswith("informe diario: 18-12;")
    api_entry = {"tipo": "note", "at": after_close.isoformat(), "mensaje": journal.notes[0].message}
    messages = messages_from_entries([api_entry])
    assert [m.title for m in messages] == ["Resumen del día"]
    assert messages[0].body.startswith("18-12: ganado +100 $ (+1,0 %), cuenta 10.100 $.")
    skip = {"tipo": "note", "at": after_close.isoformat(), "mensaje": "descarte del director: error raro"}
    assert messages_from_entries([skip]) == []


def test_runner_nunca_lanza(tmp_path: Path) -> None:
    bad = tmp_path / "journal.jsonl"
    bad.write_text("{no es json\n", encoding="utf-8")
    journal = MemoryJournal()
    runner = DailyReportRunner(bad, tmp_path / "informes", journal, "paper")
    assert runner.tick(datetime(2026, 12, 18, 21, 30, tzinfo=UTC)) is None
    assert journal.notes and "no generado" in journal.notes[0].message


def test_lee_el_diario_real_del_motor(tmp_path: Path) -> None:
    path = tmp_path / "j.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in _journal()), encoding="utf-8")
    entries, _ = read_entries(path)
    assert build_report(entries, date(2026, 12, 19)).discards[0].label == "Kill-switch"


def test_el_motor_apunta_los_descartes_del_director() -> None:
    from core.contracts import Direction
    from engine.clock import GuardedReader
    from engine.runner import Engine, EngineConfig
    from tests.helpers_engine import (
        FakeCosts,
        FakeDirector,
        FakeKillSwitch,
        FakeRisk,
        FakeSimBroker,
        ScriptedStrategy,
        make_bars,
        memory_reader,
        stock,
    )

    class SkippingDirector(FakeDirector):
        def propose(self, *args: Any, **kwargs: Any) -> Any:
            self.last_skip_reason = "presupuesto diario agotado (5/5 entradas hoy): racha"
            return None

    aaa = stock("AAA")
    bars = make_bars(aaa, [100.0 + i * 0.1 for i in range(30)])
    reader = GuardedReader(memory_reader(bars))
    kill = FakeKillSwitch()
    journal = MemoryJournal()
    engine = Engine(
        reader=reader,
        universe=[aaa],
        strategies=[ScriptedStrategy("s1", {bars[-1].timestamp: Direction.LONG})],
        director=SkippingDirector(reader),
        risk=FakeRisk(kill),
        broker=FakeSimBroker(reader, FakeCosts(), 10_000.0),
        journal=journal,
        kill_switch=kill,
        allocated_capital=10_000.0,
        mode="backtest",
        config=EngineConfig(lookback_bars=20),
    )
    engine.step(bars[-1].available_at)
    skips = [n for n in journal.notes if n.message.startswith("descarte del director: ")]
    assert skips and skips[0].instrument == aaa
    assert classify(skips[0].message.removeprefix("descarte del director: ")) == "Cupo diario de entradas"


def _exits_journal() -> list[dict[str, Any]]:
    return [
        _equity("2026-12-17T20:55:00+00:00", 10_000.0),
        _decision("2026-12-17T14:55:00+00:00", "MSFT", "short", "approve", []),
        _fill("2026-12-17T15:00:00+00:00", "MSFT", -4, 420.0),  # corto del jueves
        _decision("2026-12-18T15:00:00+00:00", "AAPL", "long", "approve", []),
        _fill("2026-12-18T15:05:00+00:00", "AAPL", 10, 100.0),
        _fill("2026-12-18T16:00:00+00:00", "AAPL", -10, 97.0),  # sin cierre aprobado: el stop del broker
        _decision("2026-12-18T18:55:00+00:00", "MSFT", "flat", "approve", []),
        _fill("2026-12-18T19:00:00+00:00", "MSFT", 4, 410.0),
        _decision("2026-12-18T19:30:00+00:00", "XOM", "long", "approve", []),
        _fill("2026-12-18T19:35:00+00:00", "XOM", 10, 100.0),  # abierta hoy, sigue abierta
        _equity("2026-12-18T21:00:00+00:00", 9_990.0),
    ]


def test_resumen_movil_con_el_porque_de_cada_operacion() -> None:
    report = build_report(_exits_journal(), DAY)
    by_symbol = {t.symbol: t for t in report.closed}
    assert by_symbol["AAPL"].side == "largo" and by_symbol["AAPL"].closed_because == "saltó el stop"
    assert by_symbol["AAPL"].opened_because == "trend v2 a favor"
    assert by_symbol["MSFT"].side == "corto" and by_symbol["MSFT"].closed_because.startswith("lo cerró el motor")
    text = report.phone_text()
    lines = text.splitlines()
    assert lines[0] == "18-12: perdido −10 $ (−0,1 %), cuenta 9.990 $."
    assert lines[1].startswith("Cerradas 2 (1 gana, 1 pierde)")
    assert "• AAPL largo −32 $. Entró: trend v2 a favor. Salió: saltó el stop." in lines
    assert any(line.startswith("• MSFT corto +38 $") for line in lines)
    assert "Abiertas hoy (2):" in lines and "Abiertas al cierre: XOM." in lines
    assert len(report.phone_text(limit=150)) <= 150


def test_salida_parcial_y_luego_stop() -> None:
    journal = [
        _decision("2026-12-18T15:00:00+00:00", "AAPL", "long", "approve", []),
        _fill("2026-12-18T15:05:00+00:00", "AAPL", 10, 100.0),
        _decision("2026-12-18T16:00:00+00:00", "AAPL", "flat", "approve", []),
        _fill("2026-12-18T16:05:00+00:00", "AAPL", -5, 103.0),
        _fill("2026-12-18T17:00:00+00:00", "AAPL", -5, 100.0),
    ]
    journal[2]["verdict"]["proposal"]["reason"] = "salida parcial 1/2: cierre 103 cruza 103"
    (trade,) = build_report(journal, DAY).closed
    assert trade.closed_because == "salida parcial con beneficio; luego saltó el stop"


def test_el_resumen_del_dia_nunca_se_esconde_entre_avisos_acumulados(tmp_path: Path) -> None:
    from product_api.notificaciones import MAX_PER_ROUND, Notifier, NtfyConfig

    at = "2026-12-18T21:30:00+00:00"
    fills = [
        {"tipo": "fill", "at": f"2026-12-18T20:{i:02d}:00+00:00", "simbolo": "AAPL", "quantity": 1, "price": 1}
        for i in range(MAX_PER_ROUND + 1)
    ]
    rows: list[Any] = []
    sent: list[Any] = []
    notifier = Notifier(
        NtfyConfig("tema-de-prueba-123"), lambda: rows, tmp_path / "n.json", lambda c, m: sent.append(m)
    )
    notifier.prime()
    rows += [*fills, {"tipo": "note", "at": at, "mensaje": "informe diario: 18-12; x (f.md)\nlínea 1\nlínea 2"}]
    notifier.run_once()
    titles = [m.title for m in sent]
    assert "Resumen del día" in titles and "AI Trader: avisos acumulados" in titles
    assert next(m for m in sent if m.title == "Resumen del día").body == "línea 1\nlínea 2"
