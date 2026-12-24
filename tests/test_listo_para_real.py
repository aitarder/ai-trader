"""S44: «¿listo para dinero real?»: fórmulas PSR/MinTRL, criterios y bloqueo del interruptor de S33."""

from __future__ import annotations

import math
import os
import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import NormalDist

import pytest

from core.contracts import (
    DecisionRecord,
    Direction,
    Fill,
    RiskDecision,
    RiskVerdict,
    TradeProposal,
)
from engine.journal import EquityPoint, JsonlJournal, MemoryJournal, Note
from execution.real_mode import RealMode, RealModeConfig, RealModeError
from tests.helpers_execution import SPY
from tools.listo_para_real import (
    PlanConfig,
    Report,
    _backtest_drawdown,
    check_default,
    daily_returns,
    evaluate,
    is_ready,
    min_track_record_length,
    profit_factor,
    render,
    to_dict,
)
from validation.deflated_sharpe import probabilistic_sharpe_ratio

N = NormalDist()
NOW = datetime(2026, 12, 15, 12, 0, tzinfo=UTC)
START = NOW - timedelta(days=120)


def test_el_backtest_de_referencia_vale_tambien_si_se_lanzo_desde_la_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La app los guarda en ``runs/api-<id>``: solo se miraban los de consola (``runs/backtest-*``), así que quien usa
    solo la app no podía cumplir nunca el criterio de la caída máxima."""
    monkeypatch.chdir(tmp_path)
    assert _backtest_drawdown(None) is None
    for age, (name, low) in enumerate([("api-1f", 80.0), ("backtest-2026", 90.0), ("otra-cosa", 10.0)]):
        journal = JsonlJournal(tmp_path / "runs" / name / "journal.jsonl", durable=False)
        for k, equity in enumerate((100.0, low, 95.0)):
            at = START + timedelta(days=k)
            journal.record_equity(EquityPoint(at, equity, equity, 100.0, 0.0, False), "backtest")
        journal.close()
        os.utime(tmp_path / "runs" / name / "journal.jsonl", (1000 - age, 1000 - age))
    assert _backtest_drawdown(None) == pytest.approx(0.20)  # el más reciente de los dos: el de la app
    os.utime(tmp_path / "runs" / "backtest-2026" / "journal.jsonl", (2000, 2000))
    assert _backtest_drawdown(None) == pytest.approx(0.10)


def test_psr_valor_conocido() -> None:
    # SR=0,2 por periodo, T=101, normal (γ3=0, γ4=3): z = 0,2·sqrt(100)/sqrt(1+0,5·0,04)
    z = 0.2 * 10 / math.sqrt(1.02)
    assert probabilistic_sharpe_ratio(0.2, 0.0, 101, 0.0, 3.0) == pytest.approx(N.cdf(z))
    assert N.cdf(z) == pytest.approx(0.9762, abs=1e-3)


def test_mintrl_valor_conocido_y_coherente_con_psr() -> None:
    # SR=0,1, referencia 0, normal, α=0,05: 1 + 1,005·(1,6449/0,1)² ≈ 272,9
    n = min_track_record_length(0.1, 0.0, 0.0, 3.0, alpha=0.05)
    assert n == pytest.approx(1 + 1.005 * (N.inv_cdf(0.95) / 0.1) ** 2)
    assert n == pytest.approx(272.9, abs=0.1)
    # con T = MinTRL, el PSR vale justo 1 − α
    assert probabilistic_sharpe_ratio(0.1, 0.0, round(n), 0.0, 3.0) == pytest.approx(0.95, abs=2e-3)
    # asimetría negativa y colas gordas exigen más historial
    assert min_track_record_length(0.1, 0.0, -1.0, 6.0) > n


def test_mintrl_casos_limite() -> None:
    assert min_track_record_length(-0.1, 0.0, 0.0, 3.0) == math.inf
    assert math.isnan(min_track_record_length(math.nan, 0.0, 0.0, 3.0))
    with pytest.raises(ValueError):
        min_track_record_length(0.1, 0.0, 0.0, 3.0, alpha=1.5)


def test_factor_de_beneficio() -> None:
    assert profit_factor([3, -1, 3, -2]) == pytest.approx(2.0)
    assert profit_factor([1, 2]) == math.inf
    assert math.isnan(profit_factor([]))
    assert profit_factor([-1, -2]) == 0.0


def test_retornos_diarios_usa_el_ultimo_valor_de_cada_dia() -> None:
    d = datetime(2026, 1, 1, tzinfo=UTC)
    pts = [(d, 100.0), (d + timedelta(hours=5), 110.0), (d + timedelta(days=1, hours=1), 121.0)]
    assert daily_returns(pts) == pytest.approx([0.1])


def _journal(
    *,
    days: int = 120,
    trades: int = 150,
    drift: float = 0.002,
    kill_recent: bool = False,
    cost_mult: float = 1.0,
    all_lose: bool = False,
) -> MemoryJournal:
    rng = random.Random(7)
    j = MemoryJournal()
    equity = 10_000.0
    start = NOW - timedelta(days=days)
    for i in range(days):
        equity *= 1 + drift + rng.gauss(0, 0.004)
        j.equity.append(
            EquityPoint(start + timedelta(days=i), equity, equity, 10_000.0, 0.0, kill_recent and i == days - 3)
        )
    for k in range(trades):
        t = start + timedelta(hours=k * 10)
        win = k % 3 != 0 and not all_lose  # 2 de cada 3 ganan (+2 / -1,5 por acción)
        j.fills.append(Fill(SPY, t, 10.0, 100.0, 1.0 * cost_mult))
        j.fills.append(Fill(SPY, t + timedelta(hours=1), -10.0, 102.0 if win else 98.5, 1.0 * cost_mult))
        proposal = TradeProposal(SPY, t, Direction.LONG, 0.6, 0.01, 0.05, (), "test")
        verdict = RiskVerdict(proposal, RiskDecision.APPROVE, 10.0, ("ok",), 2.0)
        j.decisions.append(DecisionRecord(t, verdict, "paper"))
    return j


def _eval(j: MemoryJournal, bt_dd: float | None = 0.05) -> Report:
    return evaluate(j, source="paper IBKR", now=NOW, plan=PlanConfig(), backtest_drawdown=bt_dd)


def test_todo_verde_con_un_paper_bueno() -> None:
    rep = _eval(_journal())
    assert rep.listo, [(c.key, c.valor, c.falta) for c in rep.criterios if not c.ok]
    assert is_ready([rep])
    assert "✓" in render([rep])


def test_cada_criterio_puede_fallar_por_separado() -> None:
    def bad(rep: Report) -> set[str]:
        return {c.key for c in rep.criterios if not c.ok}

    assert "dias" in bad(_eval(_journal(days=60, trades=150)))
    assert "operaciones" in bad(_eval(_journal(trades=20)))
    assert "psr" in bad(_eval(_journal(drift=-0.0005)))
    assert "factor_beneficio" in bad(_eval(_journal(all_lose=True)))
    assert "drawdown" in bad(_eval(_journal(), bt_dd=0.001))
    assert "drawdown" in bad(_eval(_journal(), bt_dd=None))  # sin backtest: no se da por bueno
    assert "costes" in bad(_eval(_journal(cost_mult=3.0)))
    assert "incidentes" in bad(_eval(_journal(kill_recent=True)))
    j = _journal()
    j.notes.append(Note(NOW - timedelta(days=2), "Error de conexión con IB"))
    assert "incidentes" in bad(_eval(j))


def test_sin_diario_no_esta_listo() -> None:
    assert not is_ready([])
    assert to_dict([])["listo"] is False


def test_json_serializable() -> None:
    import json

    json.dumps(to_dict([_eval(_journal())]))


# --- bloqueo del interruptor de S33

NOT_READY = lambda: (False, "listo_para_real no da todo ✓")  # noqa: E731
READY = lambda: (True, "ok")  # noqa: E731
CFG = RealModeConfig(enabled=True, account="U1234567", approved_strategies=("trend_v1",))


def _confirmed(tmp: Path, readiness: Callable[[], tuple[bool, str]]) -> RealMode:
    r = RealMode(CFG, tmp, readiness=readiness)
    r.confirm("carlos", NOW)
    r.confirm("sebas", NOW)
    return r


def test_el_interruptor_no_abre_si_no_esta_listo(tmp_path: Path) -> None:
    gate = _confirmed(tmp_path, NOT_READY).gate(NOW)
    assert not gate.open and any("listo_para_real" in m for m in gate.reasons)


def test_abre_cuando_esta_listo(tmp_path: Path) -> None:
    assert _confirmed(tmp_path, READY).gate(NOW).open


def test_anulacion_necesita_a_los_dos_con_motivo_y_queda_registrada(tmp_path: Path) -> None:
    r = _confirmed(tmp_path, NOT_READY)
    with pytest.raises(RealModeError):
        r.override_ready("carlos", NOW, "corto")
    with pytest.raises(RealModeError):
        r.override_ready("intruso", NOW, "motivo suficientemente largo")
    r.override_ready("carlos", NOW, "decidimos asumir el riesgo con poco capital")
    assert not r.gate(NOW).open  # uno solo no basta
    r.override_ready("sebas", NOW, "de acuerdo, capital inicial pequeño")
    assert r.gate(NOW).open
    assert sum("ANULA" in h["que"] for h in r.history()) == 2
    assert not r.gate(NOW + timedelta(hours=25)).open  # caduca (y la confirmación también)
    r.switch_off("sebas", NOW, "prueba")
    assert not r.gate(NOW).open


def test_si_falla_la_comprobacion_se_queda_cerrado(tmp_path: Path) -> None:
    def boom() -> tuple[bool, str]:
        raise OSError("disco")

    gate = _confirmed(tmp_path, boom).gate(NOW)
    assert not gate.open


def test_por_defecto_sin_diario_esta_cerrado(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)  # sin engine_state: no hay paper
    ok, _ = check_default()
    assert ok is False
    r = RealMode(CFG, tmp_path)
    r.confirm("carlos", NOW)
    r.confirm("sebas", NOW)
    assert not r.gate(NOW).open


def test_el_ejemplo_se_entrega_con_el_plan() -> None:
    cfg = RealModeConfig.from_config()
    assert cfg.require_ready is True and cfg.enabled is False
    assert cfg.max_loss == pytest.approx(0.10 * cfg.start_capital)
    assert PlanConfig.from_config().min_trades == 100
