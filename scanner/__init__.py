"""Escáner diario del mercado (bloque C25). Contrato para el motor en tiempo real: ``ScannerSource``."""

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

__all__ = [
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
