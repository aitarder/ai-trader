"""Proveedores de datos intercambiables bajo una interfaz común."""
from data.providers.base import DataProvider, ProviderError
from data.providers.synthetic import SyntheticProvider

__all__ = ["DataProvider", "ProviderError", "SyntheticProvider", "get_provider"]


def get_provider(name: str) -> DataProvider:
    if name == "synthetic":
        return SyntheticProvider()
    if name == "yahoo":
        from data.providers.yahoo import YahooProvider

        return YahooProvider()
    raise ValueError(f"proveedor desconocido: {name}")
