"""Bot autónomo que informa (14 dic): pausa tras un stop con pérdida, estrategias aprobadas solas con plazo de
veto, avisos en lenguaje llano y recuento de stops del broker en el resumen del backtest."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from engine.backtest import run_backtest, summary
from engine.narrator import daily_summary, explain, read_entries, sync_notices
from engine.runner import EngineConfig
from engine.state import EngineState
from engine.strategy_roster import active_ids, default_strategies, record_validation, veto
from tests.helpers_engine import T0, make_bars, memory_reader, random_walk, stock

UNIVERSE = [stock(s) for s in ("AAA", "BBB", "CCC", "DDD")]
START = T0 + timedelta(days=170)
END = T0 + timedelta(days=425)


def _bars() -> list:  # type: ignore[type-arg]
    drifts = [0.002, -0.0015, 0.001, 0.0]
    return [
        b
        for i, inst in enumerate(UNIVERSE)
        for b in make_bars(inst, random_walk(420, seed=11 + i, drift=drifts[i], vol=0.02))
    ]


def _run(cooldown: float, out: Path | None = None):  # type: ignore[no-untyped-def]
    cfg = replace(EngineConfig(lookback_bars=300), reentry_cooldown_hours=cooldown)
    return run_backtest(
        base_reader=memory_reader(_bars()),
        universe=UNIVERSE,
        start=START,
        end=END,
        capital=100_000.0,
        config=cfg,
        output_dir=out,
    )


def test_pausa_tras_stop_con_perdida(tmp_path: Path) -> None:
    result = _run(72.0, tmp_path / "bt")
    entries, _ = read_entries(tmp_path / "bt" / "journal.jsonl")
    pauses = [e for e in entries if e["type"] == "note" and e["message"].startswith("pausa tras")]
    assert pauses, "el escenario debe tener algún stop con pérdida seguido de una señal en el mismo lado"
    assert result.broker_stops > 0
    assert "cierres por stop: 0" not in summary(result)
    # La pausa bloquea de verdad: en el momento de cada nota no hay decisión de ese activo. (Comparar el nº total
    # de decisiones con y sin pausa no vale: al cambiar el camino cambian los huecos libres de otros topes.)
    for note in pauses:
        at = datetime.fromisoformat(note["at"])
        symbol = note["instrument"]["symbol"]
        assert not [
            d for d in result.decisions if d.decided_at == at and d.verdict.proposal.instrument.symbol == symbol
        ], f"la pausa de {symbol} a las {at} no bloqueó la entrada"


def test_estado_guarda_la_pausa() -> None:
    at = datetime(2026, 1, 5, tzinfo=UTC)
    from core.contracts import Direction

    s = EngineState(allocated_capital=1.0, stopped_out={UNIVERSE[0]: (at, Direction.LONG)})
    again = EngineState.from_dict(json.loads(json.dumps(s.to_dict())))
    assert again.stopped_out == {UNIVERSE[0]: (at, Direction.LONG)}


def test_estrategias_aprobadas_con_plazo_de_veto(tmp_path: Path) -> None:
    path = tmp_path / "aprobadas.json"
    now = datetime(2026, 12, 14, tzinfo=UTC)
    notes = record_validation(
        path, {"tsmom_v1": (True, "PASA"), "breakout_v1": (False, "no"), "trend_v1": (True, "★")}, now
    )
    assert len(notes) == 1 and "tsmom_v1" in notes[0]
    assert active_ids(path, now + timedelta(hours=23), 24) == []
    assert active_ids(path, now + timedelta(hours=24), 24) == ["tsmom_v1"]
    reader = memory_reader(_bars())
    ids = [
        s.metadata.strategy_id
        for s in default_strategies(reader, UNIVERSE, now=now + timedelta(days=2), path=path, veto_hours=24)
    ]
    assert ids[:3] == ["trend_v1", "mean_reversion_v1", "momentum_v1"] and "tsmom_v1" in ids
    assert veto(path, "tsmom_v1") and active_ids(path, now + timedelta(days=2), 24) == []
    record_validation(path, {"tsmom_v1": (False, "ya no pasa")}, now)
    assert active_ids(path, now + timedelta(days=9), 24) == []
    assert default_strategies(reader, UNIVERSE, now=now, path=tmp_path / "no-hay.json", veto_hours=24)


def test_aprobada_con_parametros_que_ya_no_existen_no_para_el_motor(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path, now = tmp_path / "aprobadas.json", datetime(2026, 12, 14, tzinfo=UTC)
    good = {"trend_v2": (True, "PASA"), "tsmom_v1": (True, "PASA"), "breakout_v1": (True, "PASA")}
    record_validation(path, good, now, params={"trend_v2": {"slow_ma": 100.0}, "tsmom_v1": {"ya_no_existe": 1.0}})

    def voting() -> dict[str, object]:
        chosen = default_strategies(memory_reader(_bars()), UNIVERSE, now=now + timedelta(days=2), path=path)
        return {s.strategy_id: s.metadata.params.get("slow_ma") for s in chosen[3:]}

    assert voting() == {"breakout_v1": None, "trend_v2": 100.0}
    assert "tsmom_v1 no se puede montar como se validó" in capsys.readouterr().err
    # Una aprobación anterior a este cambio no dice con qué se validó: sigue votando con la config.
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["trend_v2"]["params"], data["tsmom_v1"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert voting() == {"breakout_v1": None, "trend_v2": 50.0}


def test_avisos_en_lenguaje_llano(tmp_path: Path) -> None:
    _run(72.0, tmp_path / "bt")
    journal = tmp_path / "bt" / "journal.jsonl"
    first = sync_notices(journal)
    assert first and any(t.startswith(("Compro", "Vendo en corto")) and "Por qué" in t for t in first)
    assert sync_notices(journal) == []  # incremental: nunca repite
    lines = (tmp_path / "bt" / "avisos.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == len(first)
    entries, _ = read_entries(journal)
    day = datetime.fromisoformat(next(e["at"] for e in entries if e["type"] == "decision")).date()
    text = daily_summary(entries, day)
    assert text.startswith(f"# Resumen del {day.isoformat()}") and "Lo que hice" in text
    blocked = {
        "type": "decision",
        "notes": "X long → block 0 @ ~10",
        "verdict": {
            "decision": "block",
            "approved_quantity": 0,
            "reasons": ["kill-switch activo (prueba): no se abren posiciones"],
            "proposal": {"instrument": {"symbol": "XOM"}, "direction": "long", "reason": "r"},
        },
    }
    assert explain(blocked) == "No abro XOM largo: kill-switch activo (prueba): no se abren posiciones."
    assert explain({"type": "equity"}) is None


@pytest.mark.parametrize(
    ("message", "symbol"),
    [
        ("sistema detenido, no abre posiciones (sí las cierra) hasta que lo mire una persona: descuadre", None),
        ("el stop saltó en IBKR sin el bot conectado: -10", "SPY"),
        ("la orden se ejecutó en IBKR sin el bot conectado: +10", "SPY"),
        ("no se pudo dejar puesto el stop en IBKR (Error 201): se vuelve a intentar", "SPY"),
        ("el stop vuelve a estar puesto en IBKR", "SPY"),
    ],
)
def test_lo_que_cuenta_el_broker_sale_en_el_resumen_del_dia(message: str, symbol: str | None) -> None:
    entry = {"type": "note", "message": message, "instrument": {"symbol": symbol} if symbol else None}
    assert explain(entry) == (f"{symbol}: {message}" if symbol else message)
