"""C28: validación continua de estrategias + hooks del director (C27 filtro meta-label, C28 multiplicadores)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import AssetClass, Direction, Instrument
from portfolio.director import VotingDirector
from portfolio.meta_label import MetaDecision, MetaSample
from portfolio.strategy_selection import (
    SelectionConfig,
    SelectionState,
    load_multipliers,
    run_selection,
    strategy_returns,
)
from tests.helpers_portfolio import NOW, FakeCosts, params, sig, state
from tests.helpers_strategies import FakeReader, geometric, make_bars, stock

SPY = Instrument("SPY", AssetClass.ETF)
T0 = datetime(2024, 1, 2, 21, tzinfo=UTC)
AAA = stock("AAA")


def sample(i: int, r: float, votes: dict[str, float]) -> MetaSample:
    at = T0 + timedelta(days=i)
    return MetaSample(SPY, at, at + timedelta(hours=5), Direction.LONG, {}, votes, r, r > 0)


def world(n: int = 30, good: float = 1.0, bad: float = -1.0) -> list[MetaSample]:
    """``good`` siempre en el lado ganador, ``bad`` en el perdedor (R con algo de variación)."""
    out = []
    for i in range(n):
        wiggle = 0.1 * (i % 3)
        out.append(sample(i, good + wiggle, {"good": 1.0}))
        out.append(sample(i, bad + wiggle, {"bad": 1.0}))
    return out


def cfg(tmp: Path, **kw: object) -> SelectionConfig:
    return SelectionConfig(state_path=tmp / "w.json", enabled=True, **kw)  # type: ignore[arg-type]


NOW1 = T0 + timedelta(days=60)


def test_sube_a_la_que_gana_y_baja_a_la_que_pierde_con_motivo(tmp_path: Path) -> None:
    st, changes = run_selection(world(), {"good", "bad"}, cfg(tmp_path), NOW1)
    assert st.strategies["good"].multiplier == 1.25 and st.strategies["bad"].multiplier == 0.75
    assert {c["strategy"] for c in changes} == {"good", "bad"} and all(c["reason"] for c in changes)
    assert load_multipliers(tmp_path / "w.json") == {"good": 1.25, "bad": 0.75}
    saved = json.loads((tmp_path / "w.json").read_text(encoding="utf-8"))
    assert len(saved["log"]) == 2


def test_no_toca_antes_de_tiempo_y_si_toca_por_n_operaciones(tmp_path: Path) -> None:
    c = cfg(tmp_path, every_n_trades=10, cooldown_days=0)
    run_selection(world(), {"good", "bad"}, c, NOW1)
    _, none = run_selection(world(), {"good", "bad"}, c, NOW1 + timedelta(days=2))
    assert none == []
    _, changes = run_selection(world(), {"good", "bad"}, replace(c, every_n_trades=0), NOW1 + timedelta(days=8))
    assert any(ch["strategy"] == "good" for ch in changes)


def test_nunca_activa_una_no_aprobada(tmp_path: Path) -> None:
    st, changes = run_selection(world(), {"bad"}, cfg(tmp_path), NOW1)  # "good" gana pero no está aprobada
    assert st.strategies["good"].multiplier == 1.0 and "no ha aprobado" in st.strategies["good"].reason
    assert all(c["strategy"] != "good" for c in changes)
    # una apagada (0) no se reactiva aunque gane
    st2 = SelectionState(tmp_path / "z.json")
    from portfolio.strategy_selection import StrategyRecord

    st2.strategies["good"] = StrategyRecord(0.0)
    st2, _ = run_selection(world(), {"good"}, cfg(tmp_path), NOW1, state=st2)
    assert st2.strategies["good"].multiplier == 0.0


def test_limites_y_enfriamiento(tmp_path: Path) -> None:
    c = cfg(tmp_path, cooldown_days=7)
    st, _ = run_selection(world(), {"good", "bad"}, c, NOW1)
    st, changes = run_selection(world(), {"good", "bad"}, c, NOW1 + timedelta(days=7, hours=-1), state=st, force=True)
    assert changes == [] and "enfriamiento" in st.strategies["good"].reason
    now = NOW1
    for _ in range(12):  # muchas semanas seguidas: tope y suelo
        now += timedelta(days=8)
        st, _ = run_selection(world(), {"good", "bad"}, c, now, state=st)
    assert st.strategies["good"].multiplier == 1.5 and st.strategies["bad"].multiplier == 0.25


def test_histeresis_banda_intermedia_no_cambia(tmp_path: Path) -> None:
    mixed = [sample(i, 0.3 if i % 2 else -0.25, {"mid": 1.0}) for i in range(40)]
    st, changes = run_selection(mixed, {"mid"}, cfg(tmp_path), NOW1)
    assert changes == [] and "banda" in st.strategies["mid"].reason


def test_pocas_operaciones_no_cambian_nada(tmp_path: Path) -> None:
    st, changes = run_selection(world(5), {"good", "bad"}, cfg(tmp_path), NOW1)
    assert changes == [] and "mínimo" in st.strategies["good"].reason


def test_sin_fuga_de_futuro(tmp_path: Path) -> None:
    base = world()
    future = [sample(100 + i, -50.0, {"good": 1.0}) for i in range(40)]  # cierran después de NOW1
    a, _ = run_selection(base, {"good", "bad"}, cfg(tmp_path / "a"), NOW1)
    b, _ = run_selection(base + future, {"good", "bad"}, cfg(tmp_path / "b"), NOW1)
    assert a.strategies["good"] == b.strategies["good"]
    assert strategy_returns(base + future, NOW1) == strategy_returns(base, NOW1)


def test_archivo_roto_o_ausente_no_para_el_motor(tmp_path: Path) -> None:
    assert load_multipliers(tmp_path / "no.json") == {}
    (tmp_path / "bad.json").write_text("{no json", encoding="utf-8")
    assert load_multipliers(tmp_path / "bad.json") == {}


def test_config_ejemplo_valida() -> None:
    assert not SelectionConfig.from_config().enabled
    with pytest.raises(ValueError):
        SelectionConfig(demote_t=2.0, promote_t=1.0)


# --- hooks del director ------------------------------------------------------------------------------------------


def reader() -> FakeReader:
    return FakeReader({AAA: make_bars(AAA, geometric(100.0, 0.01, 300), NOW - timedelta(days=299))})


class DenyFilter:
    """Objeto falso con la interfaz de ``MetaFilter.evaluate``."""

    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed

    def evaluate(self, proposal: object) -> MetaDecision:
        return MetaDecision(NOW, "AAA", self.allowed, 0.3, 0.5, 1, "sin entrada: meta-label v1: p=0.300 < umbral 0.50")


def test_director_con_filtro_apagado_no_cambia() -> None:
    p = replace(params(), time_exit_enabled=False)
    signals = [sig("trend_v1", AAA, Direction.LONG), sig("momentum_v1", AAA, Direction.LONG)]
    base = VotingDirector(reader(), FakeCosts(), p).propose(AAA, signals, [], state(), NOW)
    assert base is not None


def test_director_descarta_con_motivo_si_el_filtro_dice_no() -> None:
    p = replace(params(), time_exit_enabled=False)
    signals = [sig("trend_v1", AAA, Direction.LONG), sig("momentum_v1", AAA, Direction.LONG)]
    d = VotingDirector(reader(), FakeCosts(), p, meta_filter=DenyFilter(False))  # type: ignore[arg-type]
    assert d.propose(AAA, signals, [], state(), NOW) is None
    assert d.last_skip_reason is not None and "meta-label" in d.last_skip_reason
    assert len(d.meta_log) == 1 and not d.meta_log[0].allowed
    ok = VotingDirector(reader(), FakeCosts(), p, meta_filter=DenyFilter(True))  # type: ignore[arg-type]
    prop = ok.propose(AAA, signals, [], state(), NOW)
    assert prop is not None and "meta-label" in prop.reason


def test_director_lee_multiplicadores_del_archivo(tmp_path: Path) -> None:
    p = replace(params(), time_exit_enabled=False)
    signals = [sig("trend_v1", AAA, Direction.LONG), sig("mean_reversion_v1", AAA, Direction.SHORT)]
    path = tmp_path / "w.json"
    plain = VotingDirector(reader(), FakeCosts(), p, strategy_state_path=path)  # archivo aún ausente
    assert plain.propose(AAA, signals, [], state(), NOW) is None  # empate
    path.write_text(json.dumps({"multipliers": {"trend_v1": 1.5, "mean_reversion_v1": 0.25}}), encoding="utf-8")
    d = VotingDirector(reader(), FakeCosts(), p, strategy_state_path=path)
    prop = d.propose(AAA, signals, [], state(), NOW)
    assert prop is not None and prop.direction is Direction.LONG
