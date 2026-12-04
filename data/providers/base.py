"""Interfaz de proveedor de datos diarios."""
from __future__ import annotations

from typing import Protocol, runtime_checkable

import pandas as pd

from data.schema import DailyData


class ProviderError(RuntimeError):
    """Fallo al obtener datos del proveedor (red, ticker inexistente, respuesta vacía)."""


@runtime_checkable
class DataProvider(Protocol):
    """Contrato: devolver barras SIN AJUSTAR + acciones corporativas, esquema canónico.

    El proveedor es responsable de convertir sus marcas de tiempo a fecha de sesión
    local del mercado y de rellenar ``available_at`` con el cierre de la sesión en UTC.
    """

    name: str

    def fetch_daily(self, symbol: str, start: pd.Timestamp, end: pd.Timestamp,
                    exchange: str = "XNYS") -> DailyData: ...
