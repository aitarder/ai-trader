"""Paper doble (S32): perfiles del paper interno e informe semanal presente frente a backtest."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import DecisionRecord, Direction, Fill, RiskDecision, RiskVerdict, TradeProposal
from data.config import load_data_config
from data.store import BarStore, MemoryBackend
from engine.journal import EquityPoint, JsonlJournal, MemoryJournal, Note, read_journal
from engine.paper_twin import PaperTwinError, TwinProfile, build_twin, profiles_from_dict
from engine.weekly_report import compare, main, period_stats, weekly_report
from execution.order_style import ExecutionRecord
from risk.limits import load_risk_limits
from tests.helpers_engine import make_bars, random_walk, step_times, stock

AAA = stock("AAA")
END = datetime(2026, 12, 18, 22, 0, tzinfo=UTC)


def test_profiles_validation() -> None:
    profiles = profiles_from_dict({"profiles": [{"name": "base"}, {"name": "sin-ml", "use_ml": False}]})
    assert [p.name for p in profiles] == ["base", "sin-ml"] and not profiles[1].use_ml
    with pytest.raises(PaperTwinError, match="repetidos"):
        profiles_from_dict({"profiles": [{"name": "a"}, {"name": "a"}]})
    for bad in ("../x", "Mayus", "", "a b"):
        with pytest.raises(PaperTwinError):
            TwinProfile(bad)
    with pytest.raises(PaperTwinError, match="capital"):
        TwinProfile("x", capital=0)


def test_twin_runs_with_the_simulator_in_its_own_folder(tmp_path: Path) -> None:
    bars = make_bars(AAA, random_walk(320, seed=3, drift=0.002))
    store = BarStore(MemoryBackend())
    store.write(bars)
    twins = [
        build_twin(
            TwinProfile(n), store=store, universe=[AAA], data_config=load_data_config(), root=tmp_path, capital=10_000.0
        )
        for n in ("a", "b")
    ]
    for now in step_times(bars)[-15:]:
        for t in twins:
            t.run_once(now)
    for t in twins:
        assert (tmp_path / t.profile.name / "status.json").exists()
        assert (tmp_path / t.profile.name / "engine_state.json").exists()
        assert type(t.engine.broker).__name__ == "SimBroker"
    assert twins[0].folder != twins[1].folder


def test_small_cash_account_profile() -> None:
    """Un perfil de 200 € opera como la cuenta que tendría en IBKR: sin cortos, sin margen y con su tarifa."""
    [small, normal] = profiles_from_dict(
        {
            "profiles": [
                {
                    "name": "chico",
                    "capital": 230,
                    "cash_account": True,
                    "commission_per_share": 0.0035,
                    "commission_min": 0.35,
                },
                {"name": "normal"},
            ]
        }
    )
    base = load_risk_limits()
    limits = small.limits(base)
    assert not limits.allow_short and limits.max_gross_exposure == 1.0
    assert limits.risk_per_trade == base.risk_per_trade and limits.exposure_cap("etf") == base.exposure_cap("etf")
    assert normal.limits(base) == base
    fixed, tiered = normal.costs(), small.costs()
    assert fixed.estimate(AAA, 2, 100.0) - tiered.estimate(AAA, 2, 100.0) == pytest.approx(0.65)  # 1 $ → 0,35 $
    assert fixed.estimate(AAA, 1, 20.0) == pytest.approx(tiered.estimate(AAA, 1, 20.0))  # las dos: 1 % del valor


@pytest.mark.parametrize("bad", [{"commission_min": -1}, {"commission_per_share": "0.0035"}, {"cash_account": "si"}])
def test_small_account_profile_rejects_bad_values(bad: dict[str, object]) -> None:
    with pytest.raises(PaperTwinError):
        profiles_from_dict({"profiles": [{"name": "chico", **bad}]})


def _decision(at: datetime, stop: float = 0.05) -> DecisionRecord:
    p = TradeProposal(AAA, at, Direction.LONG, 0.6, 0.01, stop, (), "x")
    return DecisionRecord(at, RiskVerdict(p, RiskDecision.APPROVE, 10.0, ("ok",), 1.0), "paper")


def _journal(trades: list[tuple[datetime, float, float]]) -> MemoryJournal:
    """Cada operación: compra 10 a ``entry`` y vende 10 a ``exit`` dos horas después; riesgo = 10 × entry × 5 %."""
    j = MemoryJournal()
    for at, entry, exit_ in trades:
        j.decisions.append(_decision(at - timedelta(hours=1)))
        j.fills.append(Fill(AAA, at, 10.0, entry, 0.0))
        j.fills.append(Fill(AAA, at + timedelta(hours=2), -10.0, exit_, 0.0))
    return j


def test_period_stats_counts_r_and_window() -> None:
    week = END - timedelta(days=6)
    j = _journal([(week - timedelta(days=30), 100, 105), (week, 100, 110), (week + timedelta(days=2), 100, 95)])
    st = period_stats(j, END - timedelta(days=7), END)
    assert st.trades == 2 and st.win_rate == 0.5
    assert st.avg_r == pytest.approx((2.0 - 1.0) / 2)  # +100/50 y −50/50
    assert st.net_pnl == pytest.approx(50.0)
    assert period_stats(j, None, END).trades == 3


def test_execution_savings_are_read_from_notes() -> None:
    j = MemoryJournal()
    rec = ExecutionRecord(END - timedelta(days=1), AAA, 1, 10.0, "limit", 100.0, 99.9)
    j.notes.append(Note(rec.at, f"ejecución: {rec.to_note()}", AAA))
    st = period_stats(j, END - timedelta(days=7), END)
    assert st.execution["ordenes"] == 1 and st.execution["ahorro_total"] == pytest.approx(1.0)


def test_compare_warns_when_present_is_worse() -> None:
    week = END - timedelta(days=6)
    bt = period_stats(_journal([(week - timedelta(days=7 * i), 100, 110) for i in range(1, 30)]), None, END)
    bad = period_stats(
        _journal([(week + timedelta(hours=3 * i), 100, 96) for i in range(6)]), week - timedelta(days=1), END
    )
    warnings = compare(bad, bt)
    assert any("peor de lo esperado" in w for w in warnings)
    assert any("operaciones/semana" in w for w in warnings)
    few = period_stats(_journal([(week, 100, 96)]), week - timedelta(days=1), END)
    assert compare(few, bt) == ["solo 1 operación cerrada: aún no se puede comparar"]
    assert compare(few, None) == ["sin backtest de referencia"]


def test_report_text_and_cli(tmp_path: Path) -> None:
    week = END - timedelta(days=6)
    j = _journal([(week, 100, 110)])
    j.equity += [
        EquityPoint(week, 1000.0, 1000.0, 1000.0, 0.0, False),
        EquityPoint(END - timedelta(hours=1), 1100.0, 1100.0, 1000.0, 0.0, False),
    ]
    text, data = weekly_report({"ibkr": j}, None, END)
    assert "| ibkr | 1 | 100% | +2.00 |" in text and "+10.00%" in text
    assert data["fuentes"]["ibkr"]["trades"] == 1
    path = tmp_path / "j.jsonl"
    disk = JsonlJournal(path, durable=False)
    for f in j.fills:
        disk.record_fill(f, "paper")
    disk.close()
    assert len(read_journal(path).fills) == 2
    assert main(["--fuente", f"ibkr={path}", "--hasta", "2026-12-18", "--salida", str(tmp_path / "r")]) == 0
    assert (tmp_path / "r" / "semanal-2026-12-18.md").exists()
