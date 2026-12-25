"""``low_volatility_v1``: compra las acciones más tranquilas, solo con velas de 1 día y con el último cierre de mes."""

from __future__ import annotations

from datetime import timedelta

import pytest

from core.contracts import AssetClass, Bar, Direction, Instrument, LookAheadError, Signal
from engine.strategy_roster import BUILDERS
from strategies.low_volatility import LowVolatilityStrategy, month_end
from tests.helpers_strategies import T0, FakeReader, make_bars, stock

PARAMS = {"vol_window": 20, "top_fraction": 0.2, "min_universe": 5}
STOCKS = [stock(f"S{k}") for k in range(10)]  # S0 la más tranquila, S9 la que más se mueve


def _closes(swing: float, n: int = 45) -> list[float]:
    return [100 * (1 + (swing if i % 2 else 0.0)) for i in range(n)]


BARS = {s: make_bars(s, _closes(0.002 * (k + 1))) for k, s in enumerate(STOCKS)}


def _vote(inst: Instrument, bars: dict[Instrument, list[Bar]] = BARS, **params: float) -> Signal:
    strategy = LowVolatilityStrategy(FakeReader(bars), list(bars), PARAMS | params)
    return strategy.on_bars(inst, bars[inst], bars[inst][-1].available_at)


def test_compra_las_mas_tranquilas_y_el_resto_se_abstiene() -> None:
    signals = [_vote(s) for s in STOCKS]
    assert [s.direction for s in signals] == [Direction.LONG] * 2 + [Direction.FLAT] * 8
    assert signals[0].strength == 1.0 and signals[1].strength == 0.5
    assert all(s.confidence == 0 for s in signals[2:])  # abstención: no pesa en la votación
    assert "puesto 1 de 10" in signals[0].reason


def test_el_voto_no_cambia_hasta_el_siguiente_cierre_de_mes() -> None:
    end = month_end(BARS[STOCKS[0]])
    assert end is not None and end.month == 1
    wild = {s: list(b) for s, b in BARS.items()}
    # S0 se vuelve loca en febrero: sigue dentro hasta que cierre el mes.
    wild[STOCKS[0]] = [
        b if b.timestamp <= end else Bar(b.instrument, b.timestamp, b.available_at, 100.0, 200.0, 50.0, c, 1.0)
        for b, c in zip(BARS[STOCKS[0]], [60.0 + 80 * (i % 2) for i in range(45)], strict=True)
    ]
    assert _vote(STOCKS[0], wild).direction is Direction.LONG


def test_un_etf_ni_vota_ni_cuenta() -> None:
    etf = Instrument("BOND", AssetClass.ETF)
    bars = BARS | {etf: make_bars(etf, _closes(0.0001))}
    assert _vote(etf, bars).direction is Direction.FLAT
    assert "puesto 1 de 10" in _vote(STOCKS[0], bars).reason


def test_sin_velas_diarias_sin_historia_o_con_pocas_acciones_no_vota() -> None:
    hourly = {
        s: [
            Bar(s, at := T0 + timedelta(hours=i), at, b.open, b.high, b.low, b.close, b.volume)
            for i, b in enumerate(make_bars(s, _closes(0.002, 800)))
        ]
        for s in STOCKS
    }
    assert "velas de 1 día" in _vote(STOCKS[0], hourly).reason
    assert "historia" in _vote(STOCKS[0], vol_window=40).reason
    few = {s: BARS[s] for s in STOCKS[:4]}
    assert "mínimo 5" in _vote(STOCKS[0], few).reason


def test_el_universo_se_lee_una_vez_por_instante() -> None:
    calls: list[Instrument] = []

    class Counting(FakeReader):
        def latest(self, instrument, *, as_of, count):  # type: ignore[no-untyped-def]
            calls.append(instrument)
            return super().latest(instrument, as_of=as_of, count=count)

    strategy = LowVolatilityStrategy(Counting(BARS), STOCKS, PARAMS)
    for n in (44, 45):
        for s in STOCKS:
            strategy.on_bars(s, BARS[s][:n], BARS[s][n - 1].available_at)
    assert len(calls) == 2 * len(STOCKS)


def test_velas_futuras_de_otra_accion_dan_error() -> None:
    strategy = LowVolatilityStrategy(FakeReader(BARS, leak_future=True), STOCKS, PARAMS)
    own = BARS[STOCKS[0]][:40]
    with pytest.raises(LookAheadError):
        strategy.on_bars(STOCKS[0], own, own[-1].available_at)


def test_parametros_invalidos_y_montaje() -> None:
    with pytest.raises(ValueError, match="top_fraction"):
        LowVolatilityStrategy(FakeReader({}), [], {"top_fraction": 0.6})
    assert BUILDERS["low_volatility_v1"](FakeReader({}), [], None).strategy_id == "low_volatility_v1"
