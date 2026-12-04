import numpy as np
import pandas as pd

from data.adjust import adjust
from data.schema import DailyData
from data.store import ParquetStore


def test_roundtrip_and_duckdb(store: ParquetStore, synth: DailyData) -> None:
    store.write(synth)
    back = store.load("TEST")
    assert len(back) == len(synth.bars)
    np.testing.assert_allclose(back["close"], synth.bars["close"])
    n = store.query("select count(*) as n from bars where symbol='TEST'")["n"].iloc[0]
    assert n == len(synth.bars)
    assert set(store.query("select distinct kind from actions")["kind"]) == {"split", "dividend"}


def test_revisions_are_logged_not_silent(store: ParquetStore, synth: DailyData) -> None:
    store.write(synth)
    revised = synth.bars.copy()
    new_close = float(revised["close"].iloc[10]) * 1.01
    revised.at[10, "close"] = new_close
    revised.at[10, "high"] = max(float(revised["high"].iloc[10]), new_close)
    revs = store.write(DailyData(revised, synth.actions))
    assert len(revs) == 1
    assert list((store.root / "revisions" / "symbol=TEST").glob("*.parquet"))


def test_adjusted_returns_have_no_split_jump(synth: DailyData) -> None:
    adj = adjust(synth.bars, synth.actions)
    raw_ret = synth.bars["close"].pct_change().abs().max()
    adj_ret = adj["adj_close"].pct_change().abs().max()
    assert raw_ret > 0.4        # el split se ve en bruto
    assert adj_ret < 0.1        # y desaparece ajustado
    # la última barra no se toca: el ajuste es hacia atrás
    assert adj["adj_close"].iloc[-1] == synth.bars["close"].iloc[-1]


def test_dividend_adjustment_formula() -> None:
    s = pd.to_datetime(["2020-01-02", "2020-01-03", "2020-01-06"])
    bars = pd.DataFrame({"session": s, "open": 100.0, "high": 100.0, "low": 100.0,
                         "close": [100.0, 100.0, 98.0], "volume": 1.0})
    acts = pd.DataFrame({"symbol": ["X"], "ex_date": [s[2]], "kind": ["dividend"], "value": [2.0]})
    adj = adjust(bars, acts)
    # retorno total el día ex = 0 (precio cae exactamente el dividendo)
    assert abs(adj["adj_close"].iloc[2] / adj["adj_close"].iloc[1] - 1) < 1e-12


def test_as_of_blocks_future_bars(store: ParquetStore, synth: DailyData) -> None:
    store.write(synth)
    cutoff = pd.Timestamp("2019-06-14 20:00", tz="UTC")  # tras el cierre del 14-jun
    df = store.load("TEST", as_of=cutoff)
    assert df["session"].max() == pd.Timestamp("2019-06-14")
    early = store.load("TEST", as_of=pd.Timestamp("2019-06-14 15:00", tz="UTC"))
    assert early["session"].max() == pd.Timestamp("2019-06-13")  # sesión aún abierta


def test_as_of_adjustment_ignores_future_split(store: ParquetStore, synth: DailyData) -> None:
    store.write(synth)
    split_date = synth.actions.loc[synth.actions["kind"] == "split", "ex_date"].iloc[0]
    before = split_date - pd.Timedelta(days=30)
    pit = store.load("TEST", end=str(before.date()), adjusted=True,
                     as_of=pd.Timestamp(before, tz="UTC") + pd.Timedelta(hours=23))
    # sin conocer el split futuro, el precio ajustado no debe dividirse por 2
    assert np.isclose(pit["adj_close"].iloc[-1], pit["close"].iloc[-1])
