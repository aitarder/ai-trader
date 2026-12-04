"""Capa de datos: ingesta, almacenamiento, calidad y particionado temporal.

Principios:
- Se guardan precios **sin ajustar** + acciones corporativas por separado; el ajuste
  se calcula al leer. Así una revisión posterior del proveedor no reescribe la historia
  en silencio (sesgo point-in-time).
- Cada barra lleva ``available_at`` (UTC): el instante a partir del cual el dato existía.
  Ninguna decisión simulada puede usar una barra antes de ese instante.
"""
from data.schema import ACTION_COLUMNS, BAR_COLUMNS, DailyData

__all__ = ["ACTION_COLUMNS", "BAR_COLUMNS", "DailyData"]
