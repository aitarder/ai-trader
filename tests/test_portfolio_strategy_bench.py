"""Banquillo: una estrategia en mala racha en real deja de votar hasta que se recupera en simulación."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Direction, Instrument
from engine.strategy_bench_job import run_weekly_bench
from engine.strategy_roster import build_strategy
from portfolio.director import VotingDirector
from portfolio.meta_label import MetaSample
from portfolio.strategy_bench import BenchConfig, BenchState, describe, load_benched, run_bench
from tests.helpers_portfolio import NOW, FakeCosts, params, sig, state
from tests.helpers_strategies import FakeReader, geometric, make_bars, stock

SPY = Instrument("SPY", AssetClass.ETF)
T0 = datetime(2024, 1, 2, 21, tzinfo=UTC)
AAA = stock("AAA")
NOW1 = T0 + timedelta(days=30)
VOTING = {"good", "bad", "core1", "core2"}


def sample(i: int, r: float, votes: dict[str, float]) -> MetaSample:
    at = T0 + timedelta(days=i)
    return MetaSample(SPY, at, at + timedelta(hours=5), Direction.LONG, {}, votes, r, r > 0)


def world(n: int = 12) -> list[MetaSample]:
    out = []
    for i in range(n):
        wiggle = 0.1 * (i % 3)
        out.append(sample(i, 1.0 + wiggle, {"good": 1.0}))
        out.append(sample(i, -1.0 + wiggle, {"bad": 1.0}))
    return out


def cfg(tmp: Path, **kw: object) -> BenchConfig:
    values: dict[str, object] = {"min_voting": 2, **kw}
    return BenchConfig(state_path=tmp / "b.json", enabled=True, **values)  # type: ignore[arg-type]


def never(sid: str, start: datetime, end: datetime) -> list[float]:
    raise AssertionError("no debe simular")


def sim(values: list[float]) -> object:
    calls: list[tuple[str, datetime, datetime]] = []

    def simulate(sid: str, start: datetime, end: datetime) -> list[float]:
        calls.append((sid, start, end))
        return values

    simulate.calls = calls  # type: ignore[attr-defined]
    return simulate


def test_manda_al_banquillo_la_que_pierde_en_real_con_motivo(tmp_path: Path) -> None:
    st, changes = run_bench(world(), VOTING, cfg(tmp_path), NOW1, never)
    assert set(st.benched) == {"bad"}
    assert changes[0]["action"] == "banquillo" and "mala racha" in changes[0]["reason"]
    assert load_benched(tmp_path / "b.json") == {"bad"}
    assert "good" in st.last_report and st.last_report["good"].startswith("vota")
    assert "banquillo" in describe(changes[0])


def test_pocas_operaciones_no_juzga(tmp_path: Path) -> None:
    st, changes = run_bench(world(4), VOTING, cfg(tmp_path), NOW1, never)
    assert not st.benched and not changes
    assert "mínimo" in st.last_report["bad"]


def test_solo_una_vez_por_semana_salvo_forzar(tmp_path: Path) -> None:
    c = cfg(tmp_path)
    run_bench([], VOTING, c, NOW1, never)
    st, changes = run_bench(world(), VOTING, c, NOW1 + timedelta(days=1), never)
    assert not st.benched and not changes
    st, _ = run_bench(world(), VOTING, c, NOW1 + timedelta(days=1), never, force=True)
    assert set(st.benched) == {"bad"}


def test_nunca_deja_menos_de_min_voting(tmp_path: Path) -> None:
    c = cfg(tmp_path, min_voting=2)
    st, changes = run_bench(world(), {"good", "bad"}, c, NOW1, never)
    assert not st.benched and not changes
    assert "quedarían menos" in st.last_report["bad"]


def test_vuelve_solo_si_gana_en_simulacion_y_tras_el_plazo(tmp_path: Path) -> None:
    c = cfg(tmp_path)
    run_bench(world(), VOTING, c, NOW1, never)
    # antes del plazo mínimo: ni se simula
    st, changes = run_bench(world(), VOTING, c, NOW1 + timedelta(days=3), never, force=True)
    assert "bad" in st.benched and not changes
    # pasado el plazo, simulación perdedora: sigue
    losing = sim([-0.5, -0.4, -0.6, -0.5, -0.3])
    st, changes = run_bench(world(), VOTING, c, NOW1 + timedelta(days=8), losing, force=True)  # type: ignore[arg-type]
    assert "bad" in st.benched and not changes and "sigue en el banquillo" in st.last_report["bad"]
    sid, start, end = losing.calls[0]  # type: ignore[attr-defined]
    assert sid == "bad" and end - start == timedelta(days=c.sim_days)
    # simulación ganadora: vuelve, y sus operaciones viejas ya no cuentan (no vuelve al banquillo en el acto)
    winning = sim([0.8, 0.5, 1.2, 0.6, 0.9])
    st, changes = run_bench(world(), VOTING, c, NOW1 + timedelta(days=16), winning, force=True)  # type: ignore[arg-type]
    assert "bad" not in st.benched and changes[0]["action"] == "vuelve"
    assert load_benched(tmp_path / "b.json") == frozenset()
    st, changes = run_bench(world(), VOTING, c, NOW1 + timedelta(days=24), never, force=True)
    assert not st.benched and "mínimo" in st.last_report["bad"]


def test_simulacion_fallida_sigue_en_el_banquillo(tmp_path: Path) -> None:
    c = cfg(tmp_path, min_bench_days=0)
    run_bench(world(), VOTING, c, NOW1, never)

    def boom(sid: str, start: datetime, end: datetime) -> list[float]:
        raise ValueError("no hay velas en el periodo pedido")

    st, _ = run_bench(world(), VOTING, c, NOW1 + timedelta(days=7), boom)
    assert "bad" in st.benched and "fallida" in st.benched["bad"].checked


def test_point_in_time_ignora_operaciones_futuras(tmp_path: Path) -> None:
    st, _ = run_bench(world(), VOTING, cfg(tmp_path), T0 - timedelta(days=1), never)
    assert not st.benched


def test_archivo_roto_no_para_nada(tmp_path: Path) -> None:
    path = tmp_path / "b.json"
    path.write_text("{roto", encoding="utf-8")
    assert load_benched(path) == frozenset()
    assert load_benched(tmp_path / "no.json") == frozenset()


def test_config_valida() -> None:
    with pytest.raises(ValueError):
        BenchConfig(min_trades=2)
    with pytest.raises(ValueError):
        BenchConfig.from_dict({"desconocida": 1})
    assert BenchConfig.from_config().enabled  # el ejemplo lo trae encendido


def test_estado_se_guarda_y_se_lee(tmp_path: Path) -> None:
    st, _ = run_bench(world(), VOTING, cfg(tmp_path), NOW1, never)
    again = BenchState.load(tmp_path / "b.json")
    assert set(again.benched) == {"bad"} and again.last_run_at == NOW1
    assert json.loads((tmp_path / "b.json").read_text(encoding="utf-8"))["log"][0]["strategy"] == "bad"


# --- director ------------------------------------------------------------------------------------------------------


def reader() -> FakeReader:
    return FakeReader({AAA: make_bars(AAA, geometric(100.0, 0.01, 300), NOW - timedelta(days=299))})


def test_director_quita_el_voto_de_la_del_banquillo(tmp_path: Path) -> None:
    p = replace(params(), time_exit_enabled=False)
    signals = [sig("trend_v1", AAA, Direction.LONG), sig("mean_reversion_v1", AAA, Direction.SHORT)]
    path = tmp_path / "b.json"
    plain = VotingDirector(reader(), FakeCosts(), p, bench_path=path)  # archivo aún ausente
    assert plain.propose(AAA, signals, [], state(), NOW) is None  # empate
    path.write_text(json.dumps({"benched": {"mean_reversion_v1": {"since": NOW.isoformat(), "reason": "x"}}}))
    d = VotingDirector(reader(), FakeCosts(), p, bench_path=path)
    prop = d.propose(AAA, signals, [], state(), NOW)
    assert prop is not None and prop.direction is Direction.LONG
    assert d.last_benched == ("mean_reversion_v1",)
    assert all(s.strategy_id != "mean_reversion_v1" for s in prop.contributing_signals)


# --- trabajo semanal -------------------------------------------------------------------------------------------------


def test_trabajo_semanal_apagado_o_sin_diario(tmp_path: Path) -> None:
    off = BenchConfig(state_path=tmp_path / "b.json")
    assert run_weekly_bench(journal_path=tmp_path / "j.jsonl", voting=VOTING, simulate=never, now=NOW1, cfg=off) == []
    assert not (tmp_path / "b.json").exists()
    on = cfg(tmp_path)
    assert run_weekly_bench(journal_path=tmp_path / "j.jsonl", voting=VOTING, simulate=never, now=NOW1, cfg=on) == []
    assert (tmp_path / "b.json").exists()


def test_build_strategy_conoce_estrellas_y_aprobables() -> None:
    r = reader()
    for sid in ("trend_v1", "mean_reversion_v1", "momentum_v1", "trend_v2"):
        built = build_strategy(sid, r, [AAA])
        assert built is not None and built.strategy_id == sid
    assert build_strategy("no_existe", r, [AAA]) is None


def test_simulador_de_backtest_con_una_estrategia_sola() -> None:
    from engine.strategy_bench_job import backtest_simulator
    from tests.helpers_engine import T0 as E0
    from tests.helpers_engine import make_bars as engine_bars
    from tests.helpers_engine import memory_reader, random_walk
    from tests.helpers_engine import stock as engine_stock

    universe = [engine_stock(s) for s in ("AAA", "BBB")]
    bars = [
        b
        for i, inst in enumerate(universe)
        for b in engine_bars(inst, random_walk(300, seed=3 + i, drift=0.002 * (1 - 2 * i), vol=0.02))
    ]
    beats: list[int] = []
    simulate = backtest_simulator(memory_reader(bars), universe, 100_000.0, beat=lambda: beats.append(1))
    values = simulate("trend_v1", E0 + timedelta(days=170), E0 + timedelta(days=300))
    assert all(isinstance(v, float) for v in values) and len(beats) == 2
    with pytest.raises(ValueError):
        simulate("no_existe", E0 + timedelta(days=170), E0 + timedelta(days=300))
