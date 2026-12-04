"""Proveedor sintético determinista para tests y desarrollo offline.

Genera un paseo aleatorio geométrico sobre el calendario real del mercado e inyecta,
de forma controlada, un split y dividendos trimestrales. NO usar para investigar:
cualquier "ventaja" encontrada aquí es ruido por construcción.
"""
from __future__ import annotations

import zlib

import numpy as np
import pandas as pd

from data.calendar import session_closes_utc, sessions
from data.schema import DailyData


class SyntheticProvider:
    name = "synthetic"

    def __init__(self, split_ratio: float = 2.0, dividend: float = 0.5,
                 annual_vol: float = 0.2, seed: int | None = None) -> None:
        self.split_ratio = split_ratio
        self.dividend = dividend
        self.annual_vol = annual_vol
        self.seed = seed

    def fetch_daily(self, symbol: str, start: pd.Timestamp, end: pd.Timestamp,
                    exchange: str = "XNYS") -> DailyData:
        idx = sessions(start, end, exchange)
        n = len(idx)
        seed = self.seed if self.seed is not None else zlib.crc32(symbol.encode())
        rng = np.random.default_rng(seed)
        sigma = self.annual_vol / np.sqrt(252)
        rets = rng.normal(0.0002, sigma, n)
        close = 100 * np.exp(np.cumsum(rets))

        actions: list[dict[str, object]] = []
        split_pos = n // 2 if n > 10 else None
        if split_pos is not None:
            close[split_pos:] /= self.split_ratio  # el precio sin ajustar salta el día ex
            actions.append({"symbol": symbol, "ex_date": idx[split_pos],
                            "kind": "split", "value": self.split_ratio})
        for pos in range(63, n, 63):
            close[pos:] -= self.dividend * (1 if split_pos is None or pos < split_pos
                                            else 1 / self.split_ratio)
            actions.append({"symbol": symbol, "ex_date": idx[pos], "kind": "dividend",
                            "value": self.dividend if split_pos is None or pos < split_pos
                            else self.dividend / self.split_ratio})
        close = np.maximum(close, 1.0)

        spread = np.abs(rng.normal(0, sigma, n)) * close
        open_ = close * (1 + rng.normal(0, sigma / 2, n))
        high = np.maximum(open_, close) + spread
        low = np.minimum(open_, close) - spread
        vol = rng.integers(1_000_000, 5_000_000, n).astype("float64")
        if split_pos is not None:
            vol[split_pos:] *= self.split_ratio

        now = pd.Timestamp.now(tz="UTC")
        session = pd.Series(idx, name="session")
        bars = pd.DataFrame({
            "symbol": pd.Series([symbol] * n, dtype="string"),
            "session": session,
            "open": open_, "high": high, "low": low, "close": close, "volume": vol,
            "available_at": session_closes_utc(session, exchange),
            "source": pd.Series([self.name] * n, dtype="string"),
            "ingested_at": pd.Series([now] * n),
        })
        acts = pd.DataFrame(actions, columns=["symbol", "ex_date", "kind", "value"])
        acts["ex_date"] = pd.to_datetime(acts["ex_date"])
        acts = acts.astype({"symbol": "string", "kind": "string", "value": "float64"})
        return DailyData(bars=bars, actions=acts)
