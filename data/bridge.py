"""Puente entre los DataFrames de ``data/`` y el contrato común ``core.contracts.Bar``.

Por qué existe: internamente ``data/`` trabaja con DataFrames (rápido para miles de barras), pero los
demás módulos (strategies, validation, risk, backtest) hablan con los tipos de ``core/contracts.py``.
Este es el único sitio donde se convierte de uno a otro, así nadie duplica tipos.

Regla point-in-time: si se pide convertir una barra que aún no estaba disponible en ``as_of``,
se lanza ``LookAheadError`` en lugar de filtrarla en silencio (leer el futuro debe dar error).
"""

from __future__ import annotations

from datetime import datetime

import pandas as pd

from core.contracts import Bar, Instrument, LookAheadError


def to_contract_bars(df: pd.DataFrame, instrument: Instrument, as_of: datetime) -> list[Bar]:
    """Convierte barras SIN AJUSTAR del store en ``Bar`` del contrato común.

    ``timestamp`` y ``available_at`` son el cierre real de la sesión en UTC (velas diarias: se conocen
    al cierre). Usa precios sin ajustar: los ajustados dependen de eventos futuros y solo sirven
    para calcular retornos (ver ``data/adjust.py``).
    """
    if as_of.tzinfo is None:
        raise ValueError("as_of debe llevar zona horaria (UTC)")
    cutoff = pd.Timestamp(as_of).tz_convert("UTC")
    future = df[df["available_at"] > cutoff]
    if len(future):
        first = pd.Timestamp(future["session"].min()).date()
        raise LookAheadError(f"{len(future)} barras aún no disponibles en {cutoff} (primera sesión {first})")
    ordered = df.sort_values("session")
    closes_at = pd.DatetimeIndex(ordered["available_at"]).to_pydatetime()
    ohlcv = ordered[["open", "high", "low", "close", "volume"]].to_numpy(dtype=float)
    return [
        Bar(
            instrument=instrument,
            timestamp=closed_at,
            available_at=closed_at,
            open=float(o),
            high=float(h),
            low=float(lo),
            close=float(c),
            volume=float(v),
        )
        for closed_at, (o, h, lo, c, v) in zip(closes_at, ohlcv, strict=True)
    ]
