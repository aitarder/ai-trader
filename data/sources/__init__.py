"""Fuentes de datos: cada una convierte el formato de su proveedor a ``RawBar`` (fechada por el cierre, en UTC).

- ``CsvSource``: archivos locales (pruebas y datos comprados).
- ``YahooSource``: acciones, ETF e índices diarios (``pip install -e ".[sources]"``).
- ``CcxtSource``: cripto en exchanges vía CCXT (``pip install -e ".[sources]"``).

Las librerías externas se importan solo al descargar, para que el resto del sistema funcione sin ellas.
"""

from data.sources.base import DataSource
from data.sources.ccxt_source import CcxtSource, ccxt_rows_to_raw
from data.sources.csv_source import CsvSource
from data.sources.yahoo import YahooSource, daily_rows_to_raw

__all__ = ["CcxtSource", "CsvSource", "DataSource", "YahooSource", "ccxt_rows_to_raw", "daily_rows_to_raw"]
