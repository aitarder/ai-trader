"""Proveedor Yahoo Finance vía ``yfinance`` (gratuito, NO oficial).

Riesgos conocidos (por eso va detrás de una interfaz intercambiable):
- API no documentada: puede cambiar o limitar peticiones sin aviso.
- Solo cubre tickers que existen HOY → sesgo de supervivencia si el universo
  incluye acciones individuales. Mitigado en fase 1 con ETFs longevos.
- Yahoo revisa datos retroactivamente; guardamos ``ingested_at`` para auditar.
- Sus precios "Close" ya vienen ajustados por splits. Pedimos ``auto_adjust=False``
  y deshacemos el ajuste de splits para guardar precios realmente sin ajustar.
"""
from __future__ import annotations

import pandas as pd

from data.calendar import session_closes_utc
from data.providers.base import ProviderError
from data.schema import DailyData


class YahooProvider:
    name = "yahoo"

    def fetch_daily(self, symbol: str, start: pd.Timestamp, end: pd.Timestamp,
                    exchange: str = "XNYS") -> DailyData:
        try:
            import yfinance as yf
        except ImportError as e:  # pragma: no cover
            raise ProviderError("instala el extra: pip install -e '.[yahoo]'") from e

        try:
            t = yf.Ticker(symbol)
            hist = t.history(start=pd.Timestamp(start).date(),
                             end=(pd.Timestamp(end) + pd.Timedelta(days=1)).date(),
                             interval="1d", auto_adjust=False, actions=True)
        except Exception as e:  # red, rate-limit, cambios de API
            raise ProviderError(f"{symbol}: fallo al descargar de Yahoo: {e}") from e
        if hist is None or hist.empty:
            raise ProviderError(f"{symbol}: respuesta vacía (¿ticker inexistente o deslistado?)")
        return self._to_canonical(symbol, hist, exchange)

    def _to_canonical(self, symbol: str, hist: pd.DataFrame, exchange: str) -> DailyData:
        idx = pd.DatetimeIndex(hist.index)
        # Yahoo devuelve medianoche en hora local del mercado → fecha de sesión local.
        if idx.tz is not None:
            idx = idx.tz_localize(None)
        session = pd.Series(idx.normalize(), name="session")

        splits = hist.get("Stock Splits", pd.Series(0.0, index=hist.index)).fillna(0.0)
        divs = hist.get("Dividends", pd.Series(0.0, index=hist.index)).fillna(0.0)
        split_vals = splits.to_numpy(dtype=float)

        # Yahoo ajusta OHLC y volumen por splits posteriores. Factor acumulado hacia atrás:
        # para cada fecha, producto de ratios de splits con ex_date estrictamente posterior.
        factor = pd.Series(1.0, index=range(len(hist)))
        cum = 1.0
        for i in range(len(hist) - 1, -1, -1):
            factor.iloc[i] = cum
            if split_vals[i] > 0:
                cum *= split_vals[i]
        f = factor.to_numpy()

        n = len(hist)
        bars = pd.DataFrame({
            "symbol": pd.Series([symbol] * n, dtype="string"),
            "session": session,
            "open": hist["Open"].to_numpy(dtype=float) * f,
            "high": hist["High"].to_numpy(dtype=float) * f,
            "low": hist["Low"].to_numpy(dtype=float) * f,
            "close": hist["Close"].to_numpy(dtype=float) * f,
            "volume": hist["Volume"].to_numpy(dtype=float) / f,
            "available_at": session_closes_utc(session, exchange),
            "source": pd.Series([self.name] * n, dtype="string"),
            "ingested_at": pd.Series([pd.Timestamp.now(tz="UTC")] * n),
        })
        rows: list[dict[str, object]] = []
        div_vals = divs.to_numpy(dtype=float)
        for i in range(n):
            if split_vals[i] > 0:
                rows.append({"symbol": symbol, "ex_date": session.iloc[i],
                             "kind": "split", "value": split_vals[i]})
            if div_vals[i] > 0:
                # dividendo también viene ajustado por splits posteriores
                rows.append({"symbol": symbol, "ex_date": session.iloc[i],
                             "kind": "dividend", "value": div_vals[i] * f[i]})
        acts = pd.DataFrame(rows, columns=["symbol", "ex_date", "kind", "value"])
        acts["ex_date"] = pd.to_datetime(acts["ex_date"])
        acts = acts.astype({"symbol": "string", "kind": "string", "value": "float64"})
        return DailyData(bars=bars, actions=acts)
