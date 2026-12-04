import pandas as pd

from data.quality import Issue, QualityReport, Severity, check
from data.schema import DailyData


def _checks(rep: QualityReport) -> dict[str, Issue]:
    return {i.check: i for i in rep.issues}


def test_clean_synthetic_passes(synth: DailyData) -> None:
    rep = check(synth.bars, synth.actions)
    assert rep.ok, rep.summary()


def test_detects_gaps(synth: DailyData) -> None:
    bars = synth.bars.drop(index=[100, 101, 102, 103, 104])
    rep = check(bars, synth.actions)
    assert _checks(rep)["missing_sessions"].severity is Severity.ERROR


def test_detects_unreported_split(synth: DailyData) -> None:
    acts = synth.actions[synth.actions["kind"] != "split"]
    rep = check(synth.bars, acts)
    i = _checks(rep)["unexplained_jump"]
    assert i.severity is Severity.ERROR and "split" in i.message


def test_detects_ohlc_and_negative(synth: DailyData) -> None:
    bars = synth.bars.copy()
    bars.at[5, "high"] = float(bars["low"].iloc[5]) - 1
    bars.at[6, "close"] = -1.0
    c = _checks(check(bars, synth.actions))
    assert "ohlc_inconsistent" in c and "invalid_price" in c


def test_detects_weekend_bar_timezone_bug(synth: DailyData) -> None:
    bars = synth.bars.copy()
    # simula el bug clásico: convertir a UTC y quedarse con la fecha → día desplazado
    bars.at[3, "session"] = pd.Timestamp("2018-01-06")  # sábado
    assert "non_session_bars" in _checks(check(bars, synth.actions))


def test_detects_future_and_stale(synth: DailyData) -> None:
    bars = synth.bars.copy()
    frozen = float(bars["close"].iloc[200])
    for col in ("open", "high", "low", "close"):
        bars[col] = bars[col].where(~bars.index.isin(range(200, 211)), frozen)
    rep = check(bars, synth.actions, now=pd.Timestamp("2020-01-01", tz="UTC"))
    c = _checks(rep)
    assert "stale_prices" in c and "future_bars" in c
