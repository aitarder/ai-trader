"""Tests de ``tools/validar_todo.py`` sin red: datos sintéticos por CSV y almacén en memoria."""

from __future__ import annotations

import csv
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
import yaml

from core.contracts import AssetClass, Bar, Instrument
from data.config import load_data_config
from data.store import BarStore, MemoryBackend, PointInTimeReader
from engine import strategy_roster
from tests.helpers_engine import make_bars, random_walk
from tools import validar_todo as vt
from validation.advanced import load_advanced_settings
from validation.config import load_validation_settings
from validation.report import ValidationReport
from validation.trial_registry import TrialRegistry
from validation.walk_forward import WalkForwardConfig

START = datetime(2019, 1, 1, 21, 0, tzinfo=UTC)
N = 460
SYMBOLS = ["AAA", "BBB", "CCC", "DDD"]


def _instrument(symbol: str) -> Instrument:
    return Instrument(symbol, AssetClass.ETF, exchange="ARCA")


def _write_csv(path: Path, bars: list[Bar]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["timestamp", "open", "high", "low", "close", "volume"])
        for b in bars:
            w.writerow([b.timestamp.isoformat(), b.open, b.high, b.low, b.close, b.volume])


@pytest.fixture
def universe_file(tmp_path: Path) -> Path:
    entries = []
    for i, sym in enumerate(SYMBOLS):
        bars = make_bars(_instrument(sym), random_walk(N, seed=20 + i, drift=0.0008 * (i - 1), vol=0.015), start=START)
        _write_csv(tmp_path / f"{sym}.csv", bars)
        entries.append(
            {"symbol": sym, "asset": "etf", "exchange": "ARCA", "source": f"csv:{tmp_path / (sym + '.csv')}"}
        )
    vix = make_bars(Instrument("^VIX", AssetClass.INDEX), random_walk(N, seed=99, start=18.0, vol=0.05), start=START)
    _write_csv(tmp_path / "vix.csv", vix)
    raw = {
        "download_start": "2019-01-01",
        "instruments": entries,
        "reference": [{"symbol": "^VIX", "asset": "index", "source": f"csv:{tmp_path / 'vix.csv'}"}],
    }
    path = tmp_path / "universo.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")
    return path


def test_el_universo_de_ejemplo_es_valido() -> None:
    spec = vt.load_universe()
    symbols = {i.instrument.symbol for i in spec.tradable}
    assert {"SPY", "BTC/USDT", "^GSPC"} <= symbols
    assert [i.instrument.symbol for i in spec.reference] == ["^VIX"]


def test_universo_rechaza_claves_desconocidas() -> None:
    with pytest.raises(ValueError, match="sobran"):
        vt.parse_universe(
            {
                "download_start": "2020-01-01",
                "instruments": [{"symbol": "A", "asset": "etf", "source": "yahoo", "x": 1}],
            }
        )


def test_el_catalogo_cubre_todas_las_estrategias() -> None:
    ids = set()
    for path in Path("strategies").glob("*.py"):
        ids.update(re.findall(r'^STRATEGY_ID = "(\w+)"', path.read_text(encoding="utf-8"), re.M))
    assert ids <= {s.strategy_id for s in vt.catalog()}, "añade la estrategia nueva a tools/validar_todo.py"


def test_parametros_base_i3_y_rejillas_validas() -> None:
    for spec in vt.catalog():
        if spec.factory is None:
            continue
        current = vt.base_params(spec, "actuales")
        i3 = vt.base_params(spec, "i3")
        assert set(current) == set(i3)
        for name in (*spec.grid.absolute, *(spec.grid.vary or ()), *spec.grid.wide):
            assert name in current, f"{spec.strategy_id}: {name}"
    assert vt.base_params(next(s for s in vt.catalog() if s.strategy_id == "trend_v1"), "i3")["slow_ma"] == 100.0
    assert vt.is_integer_param("fast_ma") and vt.is_integer_param("lookback") and not vt.is_integer_param("bb_std")


def test_trailing_aun_no_disponible() -> None:
    assert vt.trailing_stop_field() is None


def test_de_punta_a_punta_con_datos_sinteticos(universe_file: Path, tmp_path: Path) -> None:
    # Ventanas pequeñas y config de validación rápida para que el test dure segundos.
    data_config = load_data_config()
    data_config = replace(data_config, split=replace(data_config.split, train_start=START - timedelta(days=1)))
    data_config = replace(data_config, split=replace(data_config.split, validation_end=START + timedelta(days=N)))
    store = BarStore(MemoryBackend())
    spec = vt.load_universe(universe_file)
    assert (
        vt.download_universe(spec, store, data_config, end=datetime(2022, 1, 1, tzinfo=UTC), log=lambda _: None) == []
    )
    assert len(store.instruments()) == len(SYMBOLS) + 1

    vsettings = load_validation_settings()
    walk = WalkForwardConfig(
        train=timedelta(days=90),
        test=timedelta(days=90),
        step=timedelta(days=90),
        purge=timedelta(days=10),
        embargo=timedelta(days=5),
    )
    adv = load_advanced_settings(default_embargo=timedelta(days=5))
    adv = replace(adv, robustness=replace(adv.robustness, steps=(-0.2, 0.2), n_joint=2))
    adv = replace(adv, monte_carlo=replace(adv.monte_carlo, n_sims=50))
    registry = TrialRegistry(tmp_path / "trials.jsonl")
    text, outcomes = vt.run_validation(
        store=store,
        spec=spec,
        data_config=data_config,
        vsettings=vsettings,
        adv=adv,
        registry=registry,
        options=vt.Options(quick=True, stops=("fijo", "trailing")),
        strategy_ids=["trend_v1", "earnings_v1"],
        walk_config=walk,
        log=lambda _: None,
    )
    by_id = {o.strategy_id: o for o in outcomes}
    assert by_id["earnings_v1"].status == "omitida"
    trend = by_id["trend_v1"]
    assert trend.status == "ok", trend.note
    assert trend.report is not None and trend.plateau is not None
    assert {c.name for c in trend.report.checks} >= {"cpcv_paths", "pbo", "robustness_plateau", "mc_drawdown"}
    assert registry.n_trials("trend_v1") > 1  # cada variante de la rejilla quedó registrada
    assert {t.dataset for t in registry.trials()} == {vt.dataset_id([_instrument(s) for s in SYMBOLS], "1d")}
    assert "| trend_v1 |" in text and "OMITIDA" in text and "MODO RÁPIDO" in text
    assert "trailing: no disponible" in text


def test_cli_escribe_el_informe(universe_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vt, "run_validation", lambda **_: ("# informe\n", []))
    out = tmp_path / "reports"
    code = vt.main(
        [
            "--descargar",
            "--universo",
            str(universe_file),
            "--salida",
            str(out),
            "--registro",
            str(tmp_path / "t.jsonl"),
        ],
        backend=MemoryBackend(),
    )
    assert code == 0
    files = list(out.glob("validacion_*.md"))
    assert len(files) == 1 and files[0].read_text(encoding="utf-8") == "# informe\n"


@pytest.mark.parametrize(("mode", "slow_ma"), [("i3", 100.0), ("actuales", 50.0)])
def test_lo_aprobado_vota_con_los_parametros_que_se_validaron(
    mode: str, slow_ma: float, universe_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Se validaba trend_v2 con medias 20/100 (I3) y, al aprobarla, votaba con las 20/50 de la config."""
    approvals = tmp_path / "engine_state" / "strategies_approved.json"
    monkeypatch.setattr(strategy_roster, "roster_settings", lambda: (approvals, 24.0))
    monkeypatch.setattr("engine.narrator.append_notices", lambda *_: None)
    metrics = SimpleNamespace(sharpe=0.8, n_trades=200, max_drawdown=0.1)
    report = cast(ValidationReport, SimpleNamespace(passed=True, checks=(), metrics=metrics))
    outcomes = [vt.StrategyOutcome(sid, "ok", report=report) for sid in ("trend_v2", "trend_v1", "gap_drift_v1")]
    monkeypatch.setattr(vt, "run_validation", lambda **_: ("# informe\n", outcomes))
    args = ["--universo", str(universe_file), "--salida", str(tmp_path), "--registro", str(tmp_path / "t.jsonl")]
    assert vt.main([*args, "--parametros", mode], backend=MemoryBackend()) == 0

    later = datetime.now(UTC) + timedelta(days=2)
    reader = PointInTimeReader(BarStore(MemoryBackend()))
    voting = strategy_roster.default_strategies(reader, [], now=later, path=approvals, veto_hours=24.0)
    by_id = {s.strategy_id: s for s in voting}
    assert {"trend_v2", "gap_drift_v1"} <= set(by_id)
    assert by_id["trend_v2"].metadata.params["slow_ma"] == slow_ma
    assert by_id["trend_v1"].metadata.params["slow_ma"] == 50.0  # las ★ no dependen de la validación
    results = strategy_roster.read_validation_results(approvals.with_name("validation_results.json"))
    assert results["trend_v1"]["1d"]["params"]["slow_ma"] == slow_ma


def test_el_segundo_informe_del_dia_no_pisa_al_primero(
    universe_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Con una estrategia por proceso, en cadena, solo quedaba el informe de la última."""
    monkeypatch.setattr(strategy_roster, "roster_settings", lambda: (tmp_path / "aprobadas.json", 24.0))
    out = tmp_path / "reports"
    args = ["--universo", str(universe_file), "--salida", str(out), "--registro", str(tmp_path / "t.jsonl")]
    for text in ("# trend_v1\n", "# gap_drift_v1\n"):
        monkeypatch.setattr(vt, "run_validation", lambda text=text, **_: (text, []))
        assert vt.main(args, backend=MemoryBackend()) == 0
        shown = re.search(r"^Informe: (.+)$", capsys.readouterr().out, re.MULTILINE)
        assert shown is not None and Path(shown.group(1)).read_text(encoding="utf-8") == text
    assert sorted(f.read_text(encoding="utf-8") for f in out.glob("validacion_*.md")) == [
        "# gap_drift_v1\n",
        "# trend_v1\n",
    ]


def test_los_datos_de_la_validacion_distinguen_activos_y_velas() -> None:
    etf, stock = [_instrument("AAA"), _instrument("BBB")], [Instrument("AAA", AssetClass.STOCK, exchange="NYSE")]
    assert vt.dataset_id(etf, "1d") == vt.dataset_id(etf[::-1], "1d")
    assert len({vt.dataset_id(etf, "1d"), vt.dataset_id(etf, "1h"), vt.dataset_id(stock, "1d")}) == 3


def test_cli_sin_datos_da_error_claro(universe_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = vt.main(["--universo", str(universe_file), "--salida", str(tmp_path)], backend=MemoryBackend())
    assert code == 2 and "--descargar" in capsys.readouterr().err


def test_universo_en_1h_cambia_fuentes_y_quita_indices() -> None:
    spec = vt.load_universe()
    hourly, notes = vt.hourly_universe(spec, "ibkr")
    sources = {i.instrument.symbol: i.source for i in hourly.tradable}
    assert sources["SPY"] == "ibkr:1h"
    assert sources["BTC/USDT"] == "ccxt:binance:1h"
    assert "^GSPC" not in sources and notes and "^GSPC" in notes[0]
    assert hourly.reference == spec.reference  # el VIX se sigue leyendo en diario
    assert hourly.download_start >= vt.HOURLY_DOWNLOAD_START
    assert vt.hourly_universe(spec, "yahoo")[0].tradable[0].source == "yahoo:1h"
    with pytest.raises(ValueError, match="no válida"):
        vt.hourly_universe(spec, "kraken")


def test_cli_en_1h_usa_almacen_propio_y_su_informe(
    universe_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, object] = {}

    def fake_run(**kw: object) -> tuple[str, list[object]]:
        seen.update(kw)
        return "# informe\n", []

    monkeypatch.setattr(vt, "run_validation", fake_run)
    monkeypatch.setattr(vt, "ParquetBackend", lambda path: seen.setdefault("store_path", path) and MemoryBackend())
    out = tmp_path / "reports"
    code = vt.main(["--marco", "1h", "--salida", str(out), "--registro", str(tmp_path / "t.jsonl")])
    assert code == 0
    assert Path(str(seen["store_path"])).name == vt.HOURLY_STORE_NAME
    files = list(out.glob("validacion_1h_*.md"))
    assert len(files) == 1 and "1 h" in files[0].read_text(encoding="utf-8")
