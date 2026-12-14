"""Backtest de punta a punta con TODAS las piezas reales: estrategias ★, VotingDirector, RiskEngine + CostModel +
KillSwitch y SimBroker, sobre un almacén point-in-time con datos sintéticos."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import Bar, Direction, Instrument, RiskDecision
from data.store import BarStore, ParquetBackend
from engine.backtest import BacktestResult, daily_last, main, run_backtest, summary
from engine.journal import read_journal
from risk.limits import load_risk_limits
from tests.helpers_engine import T0, make_bars, memory_reader, random_walk, stock

UNIVERSE = [stock(s) for s in ("AAA", "BBB", "CCC", "DDD")]
DRIFTS = [0.002, -0.0015, 0.001, 0.0]
N = 420
START = T0 + timedelta(days=170)
END = T0 + timedelta(days=N + 5)
CAPITAL = 100_000.0


def market(n: int = N) -> list[Bar]:
    return [
        b
        for i, inst in enumerate(UNIVERSE)
        for b in make_bars(inst, random_walk(n, seed=11 + i, drift=DRIFTS[i], vol=0.02))
    ]


def backtest(bars: list[Bar], **kwargs: object) -> BacktestResult:
    return run_backtest(
        base_reader=memory_reader(bars),
        universe=UNIVERSE,
        start=START,
        end=END,
        capital=CAPITAL,
        **kwargs,  # type: ignore[arg-type]
    )


@pytest.fixture(scope="module")
def result() -> BacktestResult:
    return backtest(market())


def close_at(bars: list[Bar], instrument: Instrument, at: datetime) -> float:
    known = [b for b in bars if b.instrument == instrument and b.available_at <= at]
    return known[-1].close


def test_el_escenario_opera(result: BacktestResult) -> None:
    assert len(result.fills) >= 8, "sin operaciones el resto de tests no prueba nada"
    assert len({f.instrument for f in result.fills}) >= 2
    assert result.equity_curve[0][0] >= START


def test_cambiar_el_futuro_no_cambia_el_pasado(result: BacktestResult) -> None:
    cut = T0 + timedelta(days=330, hours=12)
    altered = [
        b
        if b.timestamp <= cut
        else replace(b, open=b.open * 0.6, high=b.high * 0.7, low=b.low * 0.5, close=b.close * 0.6)
        for b in market()
    ]
    other = backtest(altered)
    assert [d for d in other.decisions if d.decided_at <= cut] == [d for d in result.decisions if d.decided_at <= cut]
    assert [f for f in other.fills if f.filled_at <= cut] == [f for f in result.fills if f.filled_at <= cut]
    assert [e for e in other.equity_curve if e[0] <= cut] == [e for e in result.equity_curve if e[0] <= cut]
    assert other.equity_curve[-1] != result.equity_curve[-1]


def test_reproducible(result: BacktestResult) -> None:
    again = backtest(market())
    assert again.decisions == result.decisions and again.fills == result.fills
    assert again.equity_curve == result.equity_curve


def test_contabilidad_cuadra(result: BacktestResult) -> None:
    bars = market()
    end = result.equity_curve[-1][0]
    pnl = sum(f.quantity * (close_at(bars, f.instrument, end) - f.price) for f in result.fills)
    costs = sum(f.costs for f in result.fills)
    assert result.equity_curve[-1][1] == pytest.approx(CAPITAL + pnl - costs, rel=1e-9)
    assert costs > 0


def test_limites_de_riesgo_se_cumplen(result: BacktestResult) -> None:
    limits = load_risk_limits()
    bars = market()
    for d in result.decisions:
        v = d.verdict
        p = v.proposal
        if p.direction is Direction.FLAT or v.decision is RiskDecision.BLOCK:
            continue
        price = close_at(bars, p.instrument, d.decided_at)
        assert v.approved_quantity == int(v.approved_quantity)  # acciones: unidades enteras
        assert v.approved_quantity * price * p.stop_distance <= CAPITAL * limits.risk_per_trade + 1e-6
        assert v.approved_quantity * price <= CAPITAL * limits.max_exposure_per_asset + 1e-6
    # Con cortos (decisión #37) una posición puede ser negativa; sin ellos nunca. Exposición bruta ≤ capital (+ gaps).
    positions: dict[Instrument, float] = {}
    for f in sorted(result.fills, key=lambda f: f.filled_at):
        positions[f.instrument] = positions.get(f.instrument, 0.0) + f.quantity
        assert limits.allow_short or positions[f.instrument] >= -1e-9
        gross = sum(abs(q) * close_at(bars, i, f.filled_at + timedelta(hours=1)) for i, q in positions.items())
        assert gross <= CAPITAL * limits.max_gross_exposure * 1.05


def test_cada_fill_es_la_apertura_de_una_vela_posterior_a_la_decision(result: BacktestResult) -> None:
    by_key = {(b.instrument, b.timestamp): b for b in market()}
    sent = list(
        (d.decided_at, d.verdict.proposal.instrument)
        for d in result.decisions
        if d.verdict.decision is not RiskDecision.BLOCK
    )
    for f in result.fills:
        vela = by_key[(f.instrument, f.filled_at)]
        prior = [at for at, inst in sent if inst == f.instrument and at < f.filled_at]
        if f.price != vela.open:
            # Solo puede ser el stop que vive en el broker (decisión #29): dentro del rango de la vela, y la posición
            # viene de una entrada anterior (vende si era larga; con cortos, recompra si era corta).
            assert vela.low <= f.price <= vela.high
        assert prior, "toda ejecución viene de una decisión anterior al cierre de su vela"


def test_stops_solo_cuando_el_cierre_cruza_el_nivel(result: BacktestResult) -> None:
    bars = market()
    stops = [d for d in result.decisions if d.verdict.proposal.reason.startswith("stop:")]
    for d in stops:
        inst = d.verdict.proposal.instrument
        entry = max(
            (f for f in result.fills if f.instrument == inst and f.filled_at < d.decided_at and f.quantity > 0),
            key=lambda f: f.filled_at,
        )
        opener = max(
            (
                x
                for x in result.decisions
                if x.verdict.proposal.instrument == inst
                and x.decided_at < entry.filled_at
                and x.verdict.proposal.direction is Direction.LONG
                and x.verdict.decision is not RiskDecision.BLOCK
            ),
            key=lambda x: x.decided_at,
        )
        level = entry.price * (1 - opener.verdict.proposal.stop_distance)
        assert close_at(bars, inst, d.decided_at) <= level + 1e-9


def test_kill_switch_por_drawdown_frena_las_entradas() -> None:
    """Modo automático antiguo (``kill_switch_auto: true``)."""
    limits = replace(load_risk_limits(), max_total_drawdown=0.002, kill_switch_auto=True)
    res = backtest(market(), limits=limits)
    assert res.kill_switch_active
    first = min(d.decided_at for d in res.decisions if d.verdict.checks.get("drawdown"))
    later = [d for d in res.decisions if d.decided_at > first and d.verdict.proposal.direction is not Direction.FLAT]
    assert later and all(d.verdict.decision is RiskDecision.BLOCK for d in later)
    assert all(d.verdict.checks["kill_switch"] for d in later)


def test_kill_switch_solo_manual_no_salta_por_drawdown() -> None:
    """Decisión #39: con ``kill_switch_auto: false`` el drawdown máximo solo avisa y el bot sigue operando."""
    limits = replace(load_risk_limits(), max_total_drawdown=0.002, kill_switch_auto=False)
    res = backtest(market(), limits=limits)
    assert not res.kill_switch_active
    flagged = [d for d in res.decisions if d.verdict.checks.get("drawdown")]
    assert flagged and not any(d.verdict.checks["kill_switch"] for d in flagged)


def test_lector_de_ejecucion_separado() -> None:
    """El broker puede leer otro lector (sin ajustar) y el motor le marca el reloj también."""
    bars = market()
    res = backtest(bars, broker_reader=memory_reader(bars))
    base = backtest(bars)
    assert res.fills == base.fills


def test_daily_last() -> None:
    a = T0
    curve = [(a, 1.0), (a + timedelta(hours=1), 2.0), (a + timedelta(days=1), 3.0)]
    assert daily_last(curve) == [(a + timedelta(hours=1), 2.0), (a + timedelta(days=1), 3.0)]


def test_cli_de_punta_a_punta(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store_dir = tmp_path / "store"
    BarStore(ParquetBackend(store_dir)).write(market(260))
    out = tmp_path / "run"
    args = ["--desde", (T0 + timedelta(days=160)).date().isoformat(), "--store", str(store_dir), "--salida", str(out)]
    assert main(args) == 0
    text = capsys.readouterr().out
    assert "Backtest" in text and "Drawdown máximo" in text
    assert "Validación: " in text  # informe de validation/ (C4), no solo el resumen
    journal = read_journal(out / "journal.jsonl")
    assert journal.equity and (out / "equity.csv").exists() and (out / "engine_state.json").exists()
    with pytest.raises(FileExistsError):
        main(args)  # nunca se pisa un resultado anterior
    assert main([*args[:4], "--salida", str(tmp_path / "x"), "--simbolos", "ZZZ"]) == 2
    assert main(["--desde", "2020-01-01", "--store", str(tmp_path / "vacio")]) == 2
    assert "pendiente" not in summary(
        run_backtest(
            base_reader=memory_reader(market(200)),
            universe=UNIVERSE,
            start=START - timedelta(days=20),
            end=END,
            capital=CAPITAL,
        )
    )


def test_cli_errores_del_usuario_sin_traceback_ni_carpeta(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Revisión: fechas al revés, capital no positivo o sin velas en el periodo → código 2 y mensaje claro."""
    store_dir = tmp_path / "store"
    BarStore(ParquetBackend(store_dir)).write(market(60))
    base = ["--store", str(store_dir)]
    out = tmp_path / "run"
    assert main(["--desde", "2025-01-02", "--hasta", "2025-01-01", "--salida", str(out), *base]) == 2
    assert main(["--desde", "2024-06-01", "--capital", "-5", "--salida", str(out), *base]) == 2
    assert main(["--desde", "2024-06-01", "--capital", "nan", "--salida", str(out), *base]) == 2
    assert not out.exists()
    assert main(["--desde", "2030-01-01", "--salida", str(out), *base]) == 2
    err = capsys.readouterr().err
    assert "--hasta" in err and "--capital" in err and "No se pudo lanzar" in err


def test_resumen_de_menos_de_un_dia_con_ganancia_no_desborda() -> None:
    """Revisión: con ``.days`` un periodo de horas daba 0 años y ``x ** 1e9`` lanzaba ``OverflowError``."""
    start = datetime(2024, 1, 2, 14, tzinfo=UTC)
    result = BacktestResult(
        start=start,
        end=start + timedelta(hours=8),
        initial_equity=10_000.0,
        equity_curve=[(start + timedelta(hours=8), 10_050.0)],
        daily_equity=[(start + timedelta(hours=8), 10_050.0)],
        fills=[],
        decisions=[],
        kill_switch_active=False,
        output_dir=None,
    )
    assert "10,050.00" in summary(result)


def test_resumen_con_un_tramo_de_una_hora_y_ganancia_del_10_no_desborda() -> None:
    """Revisión (hilo de validación): +10 % en una hora anualizado es 1,1 ** 8766: desborda; se muestra la final."""
    start = datetime(2024, 1, 2, 14, tzinfo=UTC)
    end = start + timedelta(hours=1)
    result = BacktestResult(
        start=start,
        end=end,
        initial_equity=10_000.0,
        equity_curve=[(end, 11_000.0)],
        daily_equity=[(end, 11_000.0)],
        fills=[],
        decisions=[],
        kill_switch_active=False,
        output_dir=None,
    )
    assert "Equity final 11,000.00" in summary(result)


def test_run_backtest_usa_las_estrategias_pasadas() -> None:
    from core.interfaces import BarReader
    from engine.backtest import default_strategies
    from strategies.base_strategy import BaseStrategy

    bars = market()
    llamadas: list[int] = []

    def solo_la_primera(reader: BarReader, universe: Sequence[Instrument]) -> list[BaseStrategy]:
        llamadas.append(len(universe))
        return default_strategies(reader, universe)[:1]

    solo = backtest(bars, strategies=solo_la_primera)
    assert llamadas == [len(UNIVERSE)]
    por_defecto = backtest(bars)
    assert solo.daily_equity != por_defecto.daily_equity  # con una estrategia en vez de tres, otro resultado

    # lista ya construida (con el mismo lector que verá el motor no hace falta aquí: solo se comprueba que se usa)
    reader = memory_reader(bars)
    lista = backtest(bars, strategies=default_strategies(reader, UNIVERSE)[:1])
    assert lista.fills is not None


def test_run_backtest_estrategias_explicitas_iguales_a_las_de_siempre(result: BacktestResult) -> None:
    from engine.backtest import default_strategies

    explicit = backtest(market(), strategies=default_strategies)
    assert explicit.daily_equity == result.daily_equity
