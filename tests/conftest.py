from pathlib import Path

import pandas as pd
import pytest

from data.providers import SyntheticProvider
from data.schema import DailyData
from data.store import ParquetStore


@pytest.fixture
def synth() -> DailyData:
    return SyntheticProvider().fetch_daily("TEST", pd.Timestamp("2018-01-01"),
                                           pd.Timestamp("2021-12-31"))


@pytest.fixture
def store(tmp_path: Path) -> ParquetStore:
    return ParquetStore(tmp_path / "lake")
