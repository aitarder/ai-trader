"""El puente data/ → core.contracts.Bar respeta point-in-time."""

from datetime import UTC, datetime

import pandas as pd
import pytest

from core.contracts import AssetClass, Instrument, LookAheadError
from data.bridge import to_contract_bars
from data.schema import DailyData
from data.store import ParquetStore

TEST = Instrument("TEST", AssetClass.ETF)


def test_converts_visible_bars(store: ParquetStore, synth: DailyData) -> None:
    store.write(synth)
    as_of = datetime(2019, 6, 14, 21, 0, tzinfo=UTC)
    df = store.load("TEST", as_of=pd.Timestamp(as_of))
    bars = to_contract_bars(df, TEST, as_of)
    assert len(bars) == len(df)
    assert bars[-1].available_at <= as_of
    assert all(a.timestamp < b.timestamp for a, b in zip(bars, bars[1:], strict=False))


def test_future_bars_raise(synth: DailyData) -> None:
    with pytest.raises(LookAheadError):
        to_contract_bars(synth.bars, TEST, datetime(2019, 1, 1, tzinfo=UTC))


def test_naive_as_of_rejected(synth: DailyData) -> None:
    with pytest.raises(ValueError):
        to_contract_bars(synth.bars, TEST, datetime(2030, 1, 1))
