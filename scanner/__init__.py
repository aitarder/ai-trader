"""Escáner diario del mercado (bloque C25). Contrato para el motor en tiempo real: ``ScannerSource``."""

from typing import Any

from scanner.daily import (
    DailyScanner,
    ScanResult,
    run_scan,
    score_candidates,
)
from scanner.model import (
    Candidate,
    ScannerConfig,
    ScannerError,
    ScannerPick,
    ScannerSource,
    load_scanner_config,
)


def build_live_source(client: Any = None) -> DailyScanner | None:
    """Enganche con el motor en tiempo real (S29): el escáner del día si ``config/scanner`` lo enciende.

    ``client`` (la conexión del motor) no se usa: el escáner abre la suya, de solo lectura, con otro clientId.
    Con ``enabled: false`` devuelve ``None`` y el motor sigue solo con el universo fijo.
    """
    from scanner.providers import build_scanner

    config = load_scanner_config()
    if not config.enabled:
        return None
    return build_scanner(config)


__all__ = [
    "build_live_source",
    "Candidate",
    "DailyScanner",
    "ScanResult",
    "ScannerConfig",
    "ScannerError",
    "ScannerPick",
    "ScannerSource",
    "load_scanner_config",
    "run_scan",
    "score_candidates",
]
