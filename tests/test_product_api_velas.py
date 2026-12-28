"""Velas (15 min, 30 min, 1 h) con las que se hizo cada operación: diario del motor → API."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Fill, Instrument
from engine.journal import JsonlJournal, Note, read_journal
from engine.live import LiveConfig
from engine.timeframes import bar_frame, frame_for_symbol
from product_api import velas
from product_api.justificaciones import justifications
from product_api.notificaciones import messages_from_entries
from product_api.stats import agent_stats
from product_api.velas import frame_label, frame_lookup

T0 = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)
MSFT = Instrument("MSFT", AssetClass.STOCK)
AMD = Instrument("AMD", AssetClass.STOCK)
FRAMES = ("15m", "30m", "1h")


def _fill(at: datetime, qty: float, instrument: Instrument = AMD) -> Fill:
    return Fill(instrument, at, qty, 100.0, 1.0)


def test_bar_frame_de_cada_fuente() -> None:
    specs = ["yahoo", "yahoo:15m", "ibkr", "ibkr:30m", "ccxt:kraken", "ccxt:kraken:4h", "csv:/tmp/x.csv"]
    assert [bar_frame(s) for s in specs] == ["1d", "15m", "1h", "30m", "1d", "4h", None]
    assert frame_label("15m") == "15 min" and frame_label("4h") == "4h" and frame_label(None) is None


def test_la_config_da_la_fuente_fija_o_la_del_escaner() -> None:
    live = LiveConfig.from_dict(
        {
            "universe": [{"symbol": "MSFT", "asset_class": "stock", "source": "yahoo:1h"}],
            "realtime": {"scanner_source": "yahoo:1h", "scanner_timeframes": list(FRAMES)},
        }
    )
    assert live.source_of(MSFT) == "yahoo:1h"
    assert live.source_of(AMD) == f"yahoo:{frame_for_symbol('AMD', FRAMES)}"


def test_el_diario_apunta_las_velas_y_manda_sobre_la_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "journal.jsonl"
    JsonlJournal(path).record_fill(_fill(T0, 1), "paper")  # diario antiguo: sin velas
    JsonlJournal(path, frame_of=lambda _i: "15m").record_fill(_fill(T0 + timedelta(hours=1), -1), "paper")
    JsonlJournal(path, frame_of=lambda _i: "30m").record_fill(_fill(T0 + timedelta(hours=2), 1), "paper")
    journal = read_journal(path)
    assert len(journal.fills) == 3
    monkeypatch.setattr(velas, "configured_frame", lambda **_kw: lambda _i: "1h")
    at = frame_lookup(journal)
    assert at(AMD, T0) == "1h"  # sin apunte: el marco de la config
    assert at(AMD, T0 + timedelta(hours=1)) == "15m"
    assert at(AMD, T0 + timedelta(hours=3)) == "30m"  # lo último apuntado
    assert at(MSFT, T0 + timedelta(hours=3)) == "1h"
    assert frame_lookup(journal, infer=False)(AMD, T0) is None  # un backtest no se deduce de la config


def test_lo_de_antes_de_las_velas_de_1_dia_no_sale_como_1_dia(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Lo anterior al 23-12 no lleva apuntadas sus velas: al pasar el bot a 1 día, salía como hecho con ellas."""
    fixed = [
        {"symbol": "MSFT", "asset_class": "stock", "source": "yahoo:1d"},
        {"symbol": "KO", "asset_class": "stock", "source": "yahoo"},  # siempre ha ido en velas de 1 día
    ]
    rt = {"enabled": True, "scanner_source": "yahoo:1h", "scanner_timeframes": ["1d"]}
    live = LiveConfig.from_dict({"universe": fixed, "realtime": rt})
    monkeypatch.setattr(LiveConfig, "from_config", lambda: live)
    path, ko, nvda = (
        tmp_path / "journal.jsonl",
        Instrument("KO", AssetClass.STOCK),
        Instrument("NVDA", AssetClass.STOCK),
    )
    JsonlJournal(path).record_fill(_fill(T0, 1), "paper")
    before = frame_lookup(read_journal(path))
    split = [frame_for_symbol(s, FRAMES) for s in ("AMD", "NVDA")]
    assert [before(i, T0) for i in (AMD, nvda, MSFT, ko)] == [*split, "1h", "1d"]

    change = T0 + timedelta(days=5)
    JsonlJournal(path, frame_of=lambda _i: "1d").record_fill(_fill(change, -1), "paper")
    at = frame_lookup(read_journal(path))
    assert [at(i, T0) for i in (AMD, nvda, MSFT, ko)] == [*split, "1h", "1d"]
    # Una nota (no llevan apunte) de un valor nuevo, ya con las velas de 1 día en marcha.
    assert [at(i, change + timedelta(days=1)) for i in (AMD, nvda, MSFT)] == ["1d"] * 3
    assert velas.configured_frame()(AMD) == "1d"


def test_estadisticas_y_aviso_dicen_las_velas(tmp_path: Path) -> None:
    path = tmp_path / "journal.jsonl"
    disk = JsonlJournal(path, frame_of=lambda _i: "15m")
    disk.record_fill(_fill(T0, 1), "paper")
    disk.record_fill(_fill(T0 + timedelta(hours=1), -1), "paper")
    journal = read_journal(path)
    stats = agent_stats([], journal.fills, [], None, frame_lookup(journal, infer=False))
    assert [o["velas"] for o in stats["operaciones"]] == ["15m"]
    entry = {"tipo": "fill", "at": T0.isoformat(), "simbolo": "AMD", "quantity": 1, "price": 100, "costs": 1}
    assert messages_from_entries([entry | {"velas": "15m"}])[0].body.endswith("velas de 15 min")
    assert "velas" not in messages_from_entries([entry])[0].body


def test_por_que_dice_las_velas_de_eventos_y_posiciones(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path, status = tmp_path / "journal.jsonl", tmp_path / "status.json"
    note = Note(T0, "stop fixed ejecutado en el broker: +4 a 431.29", AMD)
    JsonlJournal(path).record_note(note, "paper")
    position = {"symbol": "MSFT", "asset_class": "stock", "quantity": -4, "avg_price": 420.0, "last_price": 410.0}
    status.write_text(json.dumps({"as_of": T0.isoformat(), "positions": [position]}), encoding="utf-8")
    monkeypatch.setattr(velas, "configured_frame", lambda **_kw: lambda i: "30m" if i == AMD else "1h")
    out = justifications(path, status)
    assert [e["velas"] for e in out["eventos"]] == ["30m"]
    assert [h["velas"] for h in out["mantener"]] == ["1h"]
