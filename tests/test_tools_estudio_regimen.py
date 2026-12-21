"""tools/estudio_regimen.py y engine/market_type_feed.py: estudio por tipo de mercado y velas diarias de contexto."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from core.contracts import Bar, Direction, Instrument
from data.config import EXAMPLE_CONFIG, load_data_config
from data.store import BarStore, ParquetBackend
from engine.market_type_feed import DailyContextReader
from events.fear import VIX
from events.regime import SPY, load_market_type_params
from portfolio.params import load_params
from tests.helpers_events import us_business_days, vix_bars
from tests.helpers_portfolio import sig
from tests.helpers_strategies import stock
from tools.estudio_regimen import Moment, evaluate, fixed_table, main, market_labels

N = 700


def daily(instrument: Instrument, days: list[date], closes: list[float]) -> list[Bar]:
    out: list[Bar] = []
    prev = closes[0]
    for d, c in zip(days, closes, strict=True):
        ts = datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
        out.append(
            Bar(instrument, ts, ts + timedelta(minutes=20), prev, max(prev, c) * 1.01, min(prev, c) * 0.99, c, 1e6)
        )
        prev = c
    return out


def wave(n: int, base: float, drift: float, amp: float, period: int) -> list[float]:
    return [base * (1 + drift) ** i * (1 + amp * math.sin(2 * math.pi * i / period)) for i in range(n)]


def make_store(root: Path) -> None:
    days = us_business_days(date(2018, 1, 2), N)
    store = BarStore(ParquetBackend(root))
    store.write(daily(SPY, days, wave(N, 300, 0.0004, 0.03, 60)))
    store.write(vix_bars(days, [15 + 5 * math.sin(i / 20) for i in range(N)]))
    store.write(daily(stock("AAA"), days, wave(N, 50, 0.0006, 0.05, 40)))
    store.write(daily(stock("BBB"), days, wave(N, 80, -0.0002, 0.04, 25)))


def test_etiquetas_point_in_time() -> None:
    days = us_business_days(date(2018, 1, 2), N)
    spy = daily(SPY, days, wave(N, 300, 0.0004, 0.03, 60))
    vix = vix_bars(days, [15.0] * N)
    labels = market_labels(spy, vix, load_market_type_params())
    assert labels and set(labels.values()) <= {"tendencia", "lateral", "panico"}
    cut = 400
    early = market_labels(spy[:cut], vix[:cut], load_market_type_params())
    assert all(labels[d] == lab for d, lab in early.items())  # añadir futuro no cambia el pasado


def test_evaluar_con_pesos() -> None:
    aaa = stock("AAA")
    signals = (sig("trend_v1", aaa, Direction.LONG), sig("mean_reversion_v1", aaa, Direction.SHORT))
    moment = Moment("AAA", date(2021, 1, 4), "lateral", 0.02, 0.003, signals)
    params = load_params()
    favour_trend = evaluate([moment], {"lateral": {"trend_v1": 3.0, "mean_reversion_v1": 0.2}}, params, "t")
    favour_mr = evaluate([moment], {"lateral": {"trend_v1": 0.2, "mean_reversion_v1": 3.0}}, params, "m")
    assert favour_trend.trades == 1 and favour_trend.mean_bps > 0  # largo y el precio sube
    assert favour_mr.trades == 1 and favour_mr.mean_bps < 0
    assert evaluate([moment], {}, params, "x", allow_short=False).trades <= 1
    assert fixed_table()["lateral"]["mean_reversion_v1"] == 1.5 and fixed_table()["lateral"]["trend_v1"] == 0.5
    outcome = {o.strategy_id: o.net_return for o in moment.outcomes()}
    assert math.isclose(outcome["trend_v1"], 0.017) and math.isclose(outcome["mean_reversion_v1"], -0.023)


def test_estudio_completo(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    make_store(tmp_path / "almacen")
    out = tmp_path / "informe.md"
    args = ["--store", str(tmp_path / "almacen"), "--entreno-hasta", "2019-12-31", "--min-votos", "5"]
    assert main([*args, "--estrategias", "trend_v1", "mean_reversion_v1", "--salida", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert "## Fuera de muestra" in text and "iguales (ahora)" in text and "aprendidos" in text
    assert "weights:" in text and "AAA, BBB" in text
    assert "SPY" not in text.split("activos:")[1].split("\n")[0]  # el mercado no entra en el universo


class FakeSource:
    name = "falsa"

    def __init__(self, bars: dict[str, list[Bar]]) -> None:
        self.bars = bars
        self.calls = 0

    def fetch(self, instrument: Instrument, start: datetime, end: datetime) -> list:  # type: ignore[type-arg]
        from data.models import RawBar

        self.calls += 1
        if instrument.symbol == "^VIX":
            raise RuntimeError("sin red")
        return [
            RawBar(b.timestamp, b.open, b.high, b.low, b.close, b.volume)
            for b in self.bars[instrument.symbol]
            if start <= b.timestamp <= end
        ]


def test_lector_de_contexto_se_pone_al_dia_y_no_rompe(tmp_path: Path, capsys) -> None:  # type: ignore[no-untyped-def]
    days = us_business_days(date(2026, 1, 2), 30)
    spy = daily(SPY, days, wave(30, 600, 0.001, 0.01, 10))
    source = FakeSource({"SPY": spy})
    config = load_data_config(EXAMPLE_CONFIG)
    now = datetime(2026, 3, 1, tzinfo=UTC)
    feed = DailyContextReader(tmp_path, (SPY, VIX), config, lambda spec, cfg: source, clock=lambda: now)
    got = feed.latest(SPY, as_of=now, count=500)
    assert len(got) == 30 and all(b.available_at <= now for b in got)
    assert feed.latest(VIX, as_of=now, count=10) == []  # el VIX falló: se avisa y se sigue
    assert "no se pudo poner al día ^VIX" in capsys.readouterr().err
    calls = source.calls
    feed.latest(SPY, as_of=now, count=5)
    assert source.calls == calls  # no vuelve a descargar hasta refresh_hours
    early = feed.latest(SPY, as_of=got[9].available_at, count=500)
    assert len(early) == 10  # point-in-time
    broken = DailyContextReader(tmp_path / "x", (SPY,), config, _no_source, clock=lambda: now)
    assert broken.latest(SPY, as_of=now, count=5) == []
    assert "sin fuente" in capsys.readouterr().err


def _no_source(spec: str, cfg: object) -> FakeSource:
    raise RuntimeError("falta yfinance")
