"""Convierte una respuesta simulada de yfinance (sin red) al esquema canónico."""
import numpy as np
import pandas as pd

from data.providers.yahoo import YahooProvider
from data.quality import check


def test_undoes_yahoo_split_adjustment() -> None:
    idx = pd.DatetimeIndex(["2020-08-27", "2020-08-28", "2020-08-31", "2020-09-01"],
                           tz="America/New_York")
    # Yahoo ya divide por 4 los precios previos al split 4:1 del 31-ago
    hist = pd.DataFrame({
        "Open": [125.0, 126.0, 127.0, 132.0], "High": [126.0, 127.0, 131.0, 134.0],
        "Low": [124.0, 125.0, 126.0, 130.0], "Close": [125.0, 126.0, 129.0, 133.0],
        "Volume": [4e8, 4e8, 2e8, 1.5e8], "Dividends": [0.0, 0.0, 0.0, 0.0],
        "Stock Splits": [0.0, 0.0, 4.0, 0.0],
    }, index=idx)
    d = YahooProvider()._to_canonical("AAPL", hist, "XNYS")
    np.testing.assert_allclose(d.bars["close"], [500.0, 504.0, 129.0, 133.0])
    np.testing.assert_allclose(d.bars["volume"], [1e8, 1e8, 2e8, 1.5e8])
    assert d.bars["session"].iloc[0] == pd.Timestamp("2020-08-27")
    assert str(d.bars["available_at"].dt.tz) == "UTC"
    assert check(d.bars, d.actions).ok
