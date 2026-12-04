"""Esquema canónico de la capa de datos.

Barras diarias (una fila por símbolo y sesión):
    symbol, session (date, fecha de sesión local del mercado), open, high, low, close,
    volume, available_at (timestamp UTC del cierre de la sesión), source, ingested_at.

Acciones corporativas:
    symbol, ex_date (date), kind ("split" | "dividend"), value
    - split: ratio (2.0 = 2 por 1)
    - dividend: importe en efectivo por acción
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

BAR_COLUMNS: tuple[str, ...] = (
    "symbol", "session", "open", "high", "low", "close", "volume",
    "available_at", "source", "ingested_at",
)
ACTION_COLUMNS: tuple[str, ...] = ("symbol", "ex_date", "kind", "value")
PRICE_COLUMNS: tuple[str, ...] = ("open", "high", "low", "close")


class SchemaError(ValueError):
    """Los datos no cumplen el esquema canónico."""


@dataclass(frozen=True)
class DailyData:
    """Datos diarios sin ajustar de un símbolo + sus acciones corporativas."""

    bars: pd.DataFrame
    actions: pd.DataFrame

    def __post_init__(self) -> None:
        validate_bars(self.bars)
        validate_actions(self.actions)


def empty_actions() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "symbol": pd.Series(dtype="string"),
            "ex_date": pd.Series(dtype="datetime64[ns]"),
            "kind": pd.Series(dtype="string"),
            "value": pd.Series(dtype="float64"),
        }
    )


def validate_bars(df: pd.DataFrame) -> None:
    missing = set(BAR_COLUMNS) - set(df.columns)
    if missing:
        raise SchemaError(f"faltan columnas en barras: {sorted(missing)}")
    if df.empty:
        return
    if not pd.api.types.is_datetime64_any_dtype(df["session"]):
        raise SchemaError("'session' debe ser datetime64 (fecha de sesión, sin hora)")
    if getattr(df["session"].dt, "tz", None) is not None:
        raise SchemaError("'session' es una fecha de calendario local: no debe llevar zona")
    if (df["session"] != df["session"].dt.normalize()).any():
        raise SchemaError("'session' no debe contener componente horario")
    at = df["available_at"]
    if not (isinstance(at.dtype, pd.DatetimeTZDtype) and str(at.dt.tz) == "UTC"):
        raise SchemaError("'available_at' debe ser timestamp con zona UTC")
    if df.duplicated(["symbol", "session"]).any():
        raise SchemaError("barras duplicadas (symbol, session)")


def validate_actions(df: pd.DataFrame) -> None:
    missing = set(ACTION_COLUMNS) - set(df.columns)
    if missing:
        raise SchemaError(f"faltan columnas en acciones corporativas: {sorted(missing)}")
    if df.empty:
        return
    bad = set(df["kind"].unique()) - {"split", "dividend"}
    if bad:
        raise SchemaError(f"tipos de acción desconocidos: {bad}")
    if (df["value"] <= 0).any():
        raise SchemaError("valores de split/dividendo deben ser > 0")
