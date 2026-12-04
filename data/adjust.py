"""Ajuste de precios por splits y dividendos, calculado al leer.

Método estándar "back-adjustment" (equivalente al de CRSP/Yahoo):
- split de ratio r con ex_date t: precios anteriores a t se dividen por r,
  volumen anterior se multiplica por r.
- dividendo D con ex_date t: precios anteriores a t se multiplican por
  (1 - D / close_{t-1}).  Esto hace que los retornos ajustados sean retornos totales.

Advertencia de sesgo: el nivel de precio ajustado de fechas antiguas depende de
eventos futuros. Usarlo SOLO para retornos; nunca para reglas basadas en nivel
absoluto (p. ej. "precio < 5$") ni para tamaño de posición. Para eso, precios sin ajustar.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from data.schema import PRICE_COLUMNS


def adjustment_factors(bars: pd.DataFrame, actions: pd.DataFrame) -> pd.DataFrame:
    """Devuelve factores multiplicativos de precio y volumen por sesión (un símbolo)."""
    b = bars.sort_values("session").reset_index(drop=True)
    price_f = np.ones(len(b))
    vol_f = np.ones(len(b))
    sessions = b["session"].to_numpy()
    closes = b["close"].to_numpy(dtype=float)
    for _, a in actions.sort_values("ex_date").iterrows():
        pos = int(np.searchsorted(sessions, np.datetime64(a["ex_date"]), side="left"))
        if pos == 0:
            continue  # evento anterior a la historia disponible: no afecta
        if a["kind"] == "split":
            price_f[:pos] /= float(a["value"])
            vol_f[:pos] *= float(a["value"])
        else:
            prev_close = closes[pos - 1]
            # el dividendo está en unidades del precio sin ajustar del día previo
            ratio = 1.0 - float(a["value"]) / prev_close
            if ratio <= 0:
                raise ValueError(f"dividendo {a['value']} >= cierre previo {prev_close}")
            price_f[:pos] *= ratio
    return pd.DataFrame({"session": b["session"], "price_factor": price_f, "volume_factor": vol_f})


def adjust(bars: pd.DataFrame, actions: pd.DataFrame) -> pd.DataFrame:
    """Barras con columnas adicionales adj_open/high/low/close y adj_volume."""
    f = adjustment_factors(bars, actions)
    out = bars.sort_values("session").reset_index(drop=True).merge(f, on="session")
    for c in PRICE_COLUMNS:
        out[f"adj_{c}"] = out[c] * out["price_factor"]
    out["adj_volume"] = out["volume"] * out["volume_factor"]
    return out.drop(columns=["price_factor", "volume_factor"])
