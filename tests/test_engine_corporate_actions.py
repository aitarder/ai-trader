"""Motor completo con acciones corporativas (C3): estrategias con precios ajustados, broker con precios reales.

Idea del test principal: el mercado B es el mercado A con un split 4×1 en AAA y un contra-split 1×10 en DDD (los
precios reales cambian de escala de golpe). Con las acciones corporativas, el motor debe tomar EXACTAMENTE las mismas
decisiones en B que en A (las estrategias, el director y el Monte Carlo no dependen de la escala) y la equity debe ser
casi la misma (solo cambia el redondeo a acciones enteras). Sin ellas, el split parece un desplome.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from core.contracts import Bar, Direction, Instrument, RiskDecision
from data.corporate_actions import ActionKind, CorporateAction, MemoryCorporateActions
from data.store import BarStore, MemoryBackend, ParquetBackend, PointInTimeReader
from engine.backtest import BacktestResult, PreloadedReader, main, run_backtest, suspicious_jumps
from engine.clock import GuardedReader
from portfolio.params import load_params
from tests.helpers_engine import T0, make_bars, memory_reader, random_walk, stock

UNIVERSE = [stock(s) for s in ("AAA", "BBB", "CCC", "DDD")]
DRIFTS = [0.002, -0.0015, 0.001, 0.0]
N = 420
START = T0 + timedelta(days=170)
END = T0 + timedelta(days=N + 5)
CAPITAL = 1_000_000.0
AAA, CCC, DDD = UNIVERSE[0], UNIVERSE[2], UNIVERSE[3]
# índice de la primera vela "ex" y ratio; elegidos con posiciones abiertas que atraviesan el split
SPLITS = {AAA: (230, 4.0), CCC: (260, 3.0), DDD: (350, 0.1)}


class ZeroCosts:
    """Sin costes: así la escala del precio no cambia nada (con comisión por acción sí cambiaría un poco)."""

    def estimate(self, instrument: Instrument, quantity: float, price: float) -> float:
        return 0.0


def market_a() -> list[Bar]:
    return [
        b
        for i, inst in enumerate(UNIVERSE)
        for b in make_bars(inst, random_walk(N, seed=11 + i, drift=DRIFTS[i], vol=0.02))
    ]


def market_b() -> list[Bar]:
    """El mismo mercado con precios reales que cambian de escala en el ex-date (volumen al revés)."""
    out: list[Bar] = []
    for b in market_a():
        split = SPLITS.get(b.instrument)
        if split is not None and b.timestamp >= T0 + timedelta(days=split[0]):
            r = split[1]
            b = replace(b, open=b.open / r, high=b.high / r, low=b.low / r, close=b.close / r, volume=b.volume * r)
        out.append(b)
    return out


def actions(*, available: datetime | None = None) -> MemoryCorporateActions:
    out = []
    for inst, (i, ratio) in SPLITS.items():
        effective = T0 + timedelta(days=i) - timedelta(hours=12)
        out.append(CorporateAction(inst, ActionKind.SPLIT, effective, available or effective, ratio))
    return MemoryCorporateActions(out)


def backtest(bars: list[Bar], source: MemoryCorporateActions | None = None) -> BacktestResult:
    return run_backtest(
        base_reader=memory_reader(bars),
        universe=UNIVERSE,
        start=START,
        end=END,
        capital=CAPITAL,
        costs=ZeroCosts(),
        broker_stops=False,  # aquí se miden los splits (con stop vivo: test_backtest_and_sim_stops)
        actions=source,
        # Sin salida por tiempo (S9): este escenario mide los splits con posiciones abiertas; cerrar antes por tiempo
        # deja DDD fuera antes de su contrasplit y la compra posterior se redondea distinto (no es lo que se prueba).
        # S43: se fijan los valores de stop anteriores (2×ATR, mínimo 0,5 %) para que el escenario de splits siga igual
        director_params=replace(load_params(), time_exit_enabled=False, atr_multiple=2.0, stop_min=0.005),
    )


def decisions(result: BacktestResult) -> list[tuple[datetime, str, Direction, bool]]:
    return [
        (
            d.decided_at,
            d.verdict.proposal.instrument.symbol,
            d.verdict.proposal.direction,
            d.verdict.decision is RiskDecision.BLOCK,
        )
        for d in result.decisions
    ]


@pytest.fixture(scope="module")
def plain() -> BacktestResult:
    return backtest(market_a())


@pytest.fixture(scope="module")
def adjusted() -> BacktestResult:
    return backtest(market_b(), actions())


def test_scenario_holds_positions_through_the_splits(plain: BacktestResult, adjusted: BacktestResult) -> None:
    """Sin posiciones abiertas al llegar el split el resto de tests no probaría nada."""
    for inst, (i, _) in SPLITS.items():
        ex_day = T0 + timedelta(days=i)
        held = sum(f.quantity for f in plain.fills if f.instrument == inst and f.filled_at < ex_day)
        assert held > 0, f"{inst.symbol}: no hay posición abierta al llegar el split"
    # El simulador convierte la posición: en AAA (4×1) la venta posterior al split es de 4 veces lo comprado.
    ex_aaa = T0 + timedelta(days=SPLITS[AAA][0])
    bought = sum(f.quantity for f in adjusted.fills if f.instrument == AAA and f.filled_at < ex_aaa)
    sold = sum(f.quantity for f in adjusted.fills if f.instrument == AAA and f.filled_at > ex_aaa)
    assert bought > 0 and sold == -4 * bought


def test_same_decisions_as_unsplit_market(plain: BacktestResult, adjusted: BacktestResult) -> None:
    assert decisions(adjusted) == decisions(plain)


def test_equity_matches_unsplit_market(plain: BacktestResult, adjusted: BacktestResult) -> None:
    a = dict(plain.equity_curve)
    b = dict(adjusted.equity_curve)
    assert a.keys() == b.keys()
    worst = max(abs(b[t] / a[t] - 1) for t in a)
    assert worst < 2e-3, f"diferencia máxima de equity {worst:.4%} (solo debería ser redondeo)"


def test_split_never_triggers_a_stop_or_kill_switch(plain: BacktestResult, adjusted: BacktestResult) -> None:
    """Cualquier stop del motor junto a un split también ocurre en el mercado sin split: el split no lo provoca."""
    assert not adjusted.kill_switch_active

    def stops_near_splits(result: BacktestResult) -> list[tuple[datetime, str]]:
        found = []
        for inst, (i, _) in SPLITS.items():
            around = T0 + timedelta(days=i)
            found += [
                (d.decided_at, inst.symbol)
                for d in result.decisions
                if d.verdict.proposal.instrument == inst
                and d.verdict.proposal.reason.startswith("stop:")
                and abs(d.decided_at - around) < timedelta(days=3)
            ]
        return found

    assert stops_near_splits(adjusted) == stops_near_splits(plain)


def test_fills_are_at_real_prices(adjusted: BacktestResult) -> None:
    raw = {(b.instrument, b.timestamp): b for b in market_b()}
    for fill in adjusted.fills:
        assert fill.price == raw[(fill.instrument, fill.filled_at)].open


def test_without_actions_the_split_looks_like_a_crash(plain: BacktestResult) -> None:
    broken = backtest(market_b())
    assert decisions(broken) != decisions(plain)
    jumps = suspicious_jumps(memory_reader(market_b()), UNIVERSE, END, 0.4)
    assert any(j.startswith("AAA") for j in jumps) and any(j.startswith("DDD") for j in jumps)


def test_actions_explain_the_jumps() -> None:
    store = BarStore(MemoryBackend())
    store.write(market_b())
    reader = PointInTimeReader(store, adjusted=True, actions=actions())
    assert suspicious_jumps(reader, UNIVERSE, END, 0.4) == []


def test_announced_split_does_not_leak_into_the_past(adjusted: BacktestResult) -> None:
    """Conocer el split desde el primer día no cambia nada hasta que ocurre (ni después)."""
    early = backtest(market_b(), actions(available=T0))
    assert decisions(early) == decisions(adjusted)
    assert early.equity_curve == adjusted.equity_curve


def test_future_split_does_not_change_the_past(plain: BacktestResult) -> None:
    """Un split que aún no ha ocurrido no puede cambiar ninguna decisión anterior (point-in-time)."""
    first_ex = T0 + timedelta(days=min(i for i, _ in SPLITS.values())) - timedelta(hours=12)
    with_future = backtest(market_b(), actions())
    before = [d for d in decisions(with_future) if d[0] < first_ex]
    assert before == [d for d in decisions(plain) if d[0] < first_ex]
    assert [e for e in with_future.equity_curve if e[0] < first_ex] == [
        e for e in plain.equity_curve if e[0] < first_ex
    ]


def test_preloaded_reader_refuses_adjusted_reader() -> None:
    store = BarStore(MemoryBackend())
    store.write(market_b())
    adjusted_reader = PointInTimeReader(store, adjusted=True, actions=actions())
    with pytest.raises(ValueError, match="SIN ajustar"):
        PreloadedReader(adjusted_reader, UNIVERSE, END)
    with pytest.raises(ValueError, match="SIN ajustar"):
        PreloadedReader(GuardedReader(adjusted_reader), UNIVERSE, END)
    assert GuardedReader(adjusted_reader).adjusted and not GuardedReader(PointInTimeReader(store)).adjusted


def test_adjusted_broker_reader_is_refused() -> None:
    store = BarStore(MemoryBackend())
    store.write(market_b())
    with pytest.raises(ValueError, match="SIN ajustar"):
        run_backtest(
            base_reader=PointInTimeReader(store),
            universe=UNIVERSE,
            start=START,
            end=END,
            capital=CAPITAL,
            costs=ZeroCosts(),
            broker_stops=False,  # aquí se miden los splits (con stop vivo: test_backtest_and_sim_stops)
            broker_reader=PointInTimeReader(store, adjusted=True, actions=actions()),
        )


def test_cli_uses_actions_csv(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store_dir = tmp_path / "store"
    BarStore(ParquetBackend(store_dir)).write(market_b())
    csv_path = tmp_path / "acciones.csv"
    rows = ["symbol,ex_date,kind,value"]
    for inst, (i, ratio) in SPLITS.items():
        rows.append(f"{inst.symbol},{(T0 + timedelta(days=i)).date().isoformat()},split,{ratio}")
    csv_path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    base = ["--desde", START.date().isoformat(), "--store", str(store_dir)]

    assert main([*base, "--salida", str(tmp_path / "con"), "--acciones", str(csv_path)]) == 0
    err = capsys.readouterr().err
    assert "AVISO" not in err and str(csv_path) in err

    assert main([*base, "--salida", str(tmp_path / "sin"), "--acciones", str(tmp_path / "no_existe.csv")]) == 2
    bad = tmp_path / "mal.csv"
    bad.write_text("symbol,ex_date,kind,value\nZZZ,2024-05-01,split,2\n", encoding="utf-8")
    assert main([*base, "--salida", str(tmp_path / "mal"), "--acciones", str(bad)]) == 2
    assert "ZZZ" in capsys.readouterr().err


def test_other_market_publishing_between_ex_date_and_next_bar() -> None:
    """Un activo de otro mercado publica entre el ex-date (≈09:00 UTC aquí) y la vela del ex-date (21:00 UTC):
    hay pasos del motor en ese hueco. La cuenta no puede saltar ×ratio ni activar el kill-switch."""
    eu = stock("EEE")
    eu_bars = make_bars(eu, random_walk(N, seed=99, vol=0.01), start=T0 - timedelta(hours=8))  # cierra 13:00 UTC
    universe = [*UNIVERSE, eu]

    def run(bars: list[Bar], source: MemoryCorporateActions | None) -> BacktestResult:
        return run_backtest(
            base_reader=memory_reader(bars + eu_bars),
            universe=universe,
            start=START,
            end=END,
            capital=CAPITAL,
            costs=ZeroCosts(),
            broker_stops=False,  # aquí se miden los splits (con stop vivo: test_backtest_and_sim_stops)
            actions=source,
        )

    plain_mixed, adjusted_mixed = run(market_a(), None), run(market_b(), actions())
    in_window = [
        t
        for t, _ in adjusted_mixed.equity_curve
        for i, _ in SPLITS.values()
        if T0 + timedelta(days=i) - timedelta(hours=12) <= t < T0 + timedelta(days=i) + timedelta(hours=1)
    ]
    assert in_window, "el escenario debe tener pasos entre el ex-date y la vela del ex-date"
    assert not adjusted_mixed.kill_switch_active
    assert decisions(adjusted_mixed) == decisions(plain_mixed)
    a, b = dict(plain_mixed.equity_curve), dict(adjusted_mixed.equity_curve)
    assert a.keys() == b.keys()
    assert max(abs(b[t] / a[t] - 1) for t in a) < 2e-3
