"""Tipos y configuración del escáner diario (bloque C25).

``ScannerSource`` es lo que usa el motor en tiempo real (S29): ``today(now)`` devuelve la lista del día, cada activo
con su puntuación y su motivo. Todo es point-in-time: un candidato con datos de DESPUÉS de ``now`` lanza
``LookAheadError``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from core.config import load_config
from core.contracts import AssetClass, Instrument

PICK_SCAN = "scan"  # elegido en el escaneo de la mañana
PICK_ROTATION = "rotation"  # entró en una rotación intradía
PICK_HELD = "held"  # se mantiene porque hay posición abierta
PICK_STALE = "stale"  # lista del escaneo anterior (hoy no se pudo escanear)


class ScannerError(ValueError):
    """Configuración o datos del escáner inválidos."""


@dataclass(frozen=True, slots=True)
class Candidate:
    """Un valor revisado, con los datos que conocíamos en ``as_of`` (cierre del día anterior, nunca el de hoy)."""

    instrument: Instrument
    as_of: datetime  # UTC: hasta cuándo llegan los datos usados
    price: float
    avg_dollar_volume: float  # volumen medio diario en dólares (ventana de la config)
    volume_ratio: float  # volumen de la última sesión / volumen medio
    momentum: float  # retorno de la ventana de momentum (con signo)
    atr_pct: float  # rango medio verdadero / precio
    gap_pct: float  # hueco de apertura de la última sesión (con signo); si IBKR da el de hoy, ese
    spread_pct: float | None = None  # (ask-bid)/medio si se conoce; None = desconocido


@dataclass(frozen=True, slots=True)
class ScannerPick:
    """Un activo elegido para el día: puntuación (0-1) y motivo legible."""

    instrument: Instrument
    score: float
    reason: str
    kind: str = PICK_SCAN
    rank: int = 0
    factors: Mapping[str, float] = field(default_factory=dict)

    def to_json(self) -> dict[str, Any]:
        i = self.instrument
        return {
            "symbol": i.symbol,
            "asset_class": str(i.asset_class),
            "currency": i.currency,
            "exchange": i.exchange,
            "score": round(self.score, 4),
            "rank": self.rank,
            "kind": self.kind,
            "reason": self.reason,
            "factors": {k: round(v, 4) for k, v in self.factors.items()},
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ScannerPick:
        inst = Instrument(
            str(data["symbol"]),
            AssetClass(str(data["asset_class"])),
            str(data.get("currency", "USD")),
            None if data.get("exchange") is None else str(data["exchange"]),
        )
        factors = {str(k): float(v) for k, v in dict(data.get("factors", {})).items()}
        return cls(
            inst,
            float(data["score"]),
            str(data.get("reason", "")),
            str(data.get("kind", PICK_SCAN)),
            int(data.get("rank", 0)),
            factors,
        )


class ScannerSource(Protocol):
    """Contrato con el motor en tiempo real (S29).

    ``today(now)``: lista de activos del día (``now`` con zona horaria), de mejor a peor puntuación, nunca más de
    ``max_picks``. Si hoy aún no se escaneó, escanea; si ya se hizo (o se reinició el motor), devuelve la misma lista
    guardada, más las rotaciones intradía si están encendidas. No lanza por fallos de datos: devuelve la última lista
    buena (``kind == "stale"`` si es de otro día) o ``[]``, y el motor la vuelve a pedir cada media hora.
    """

    def today(self, now: datetime) -> list[ScannerPick]: ...


def _num(data: Mapping[str, Any], key: str, default: float, where: str, *, minimum: float = 0.0) -> float:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value) or value < minimum:
        raise ScannerError(f"{where}.{key}: debe ser un número >= {minimum}, recibido {value!r}")
    return float(value)


_DEF_CODES = ("TOP_PERC_GAIN", "TOP_PERC_LOSE", "HOT_BY_VOLUME", "MOST_ACTIVE")
_DEF_KINDS = ("STK", "ETF.EQ.US")
_DEF_LOCATION = "STK.US.MAJOR"


@dataclass(frozen=True, slots=True)
class ScannerConfig:
    enabled: bool = False
    max_picks: int = 90
    max_lines: int = 100  # líneas de datos gratis de IBKR
    reserved_lines: int = 10  # sitio para índices de referencia, posiciones fuera de lista, etc.
    rotation_enabled: bool = False
    rotation_every_hours: float = 3.0
    rotation_max_swaps: int = 10
    rotation_margin: float = 0.15  # un nuevo entra solo si puntúa 15 % más que el peor actual
    min_price: float = 5.0
    min_dollar_volume: float = 20_000_000.0
    max_spread_pct: float = 0.005
    avg_window_days: int = 20
    momentum_days: int = 20
    target_atr_pct: float = 0.025  # volatilidad "útil": ni muerta ni descontrolada
    weights: Mapping[str, float] = field(
        default_factory=lambda: {"momentum": 0.30, "volatility": 0.20, "gap": 0.20, "rel_volume": 0.30}
    )
    ibkr_enabled: bool = True
    ibkr_scan_codes: tuple[str, ...] = _DEF_CODES
    ibkr_instruments: tuple[str, ...] = _DEF_KINDS
    ibkr_location: str = _DEF_LOCATION
    ibkr_rows: int = 50
    stocks: tuple[str, ...] = ()
    etfs: tuple[str, ...] = ()
    state_path: Path = Path("engine_state/scanner.json")
    log_path: Path = Path("engine_state/scanner_log.jsonl")

    @property
    def cap(self) -> int:
        """Máximo real de activos de la lista (deja ``reserved_lines`` libres dentro de ``max_lines``)."""
        return min(self.max_picks, self.max_lines - self.reserved_lines)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> ScannerConfig:
        liq = raw.get("liquidity", {}) or {}
        rot = raw.get("rotation", {}) or {}
        ib = raw.get("ibkr", {}) or {}
        fb = raw.get("fallback", {}) or {}
        weights = {"momentum": 0.30, "volatility": 0.20, "gap": 0.20, "rel_volume": 0.30}
        weights.update({str(k): float(v) for k, v in (raw.get("weights") or {}).items()})
        if set(weights) != {"momentum", "volatility", "gap", "rel_volume"} or any(
            not math.isfinite(w) or w < 0 for w in weights.values()
        ):
            raise ScannerError("scanner.weights: claves momentum, volatility, gap, rel_volume con pesos >= 0")
        if sum(weights.values()) <= 0:
            raise ScannerError("scanner.weights: la suma debe ser > 0")
        max_lines = int(_num(raw, "max_lines", 100, "scanner", minimum=1))
        reserved = int(_num(raw, "reserved_lines", 10, "scanner"))
        max_picks = int(_num(raw, "max_picks", 90, "scanner", minimum=1))
        if max_picks > max_lines - reserved:
            raise ScannerError(
                f"scanner: max_picks ({max_picks}) + reserved_lines ({reserved}) pasa de max_lines ({max_lines})"
            )
        total = sum(weights.values())
        return cls(
            enabled=bool(raw.get("enabled", False)),
            max_picks=max_picks,
            max_lines=max_lines,
            reserved_lines=reserved,
            rotation_enabled=bool(rot.get("enabled", False)),
            rotation_every_hours=_num(rot, "every_hours", 3.0, "scanner.rotation", minimum=0.25),
            rotation_max_swaps=int(_num(rot, "max_swaps", 10, "scanner.rotation")),
            rotation_margin=_num(rot, "margin", 0.15, "scanner.rotation"),
            min_price=_num(liq, "min_price", 5.0, "scanner.liquidity"),
            min_dollar_volume=_num(liq, "min_dollar_volume", 20_000_000.0, "scanner.liquidity"),
            max_spread_pct=_num(liq, "max_spread_pct", 0.005, "scanner.liquidity"),
            avg_window_days=int(_num(raw, "avg_window_days", 20, "scanner", minimum=5)),
            momentum_days=int(_num(raw, "momentum_days", 20, "scanner", minimum=2)),
            target_atr_pct=_num(raw, "target_atr_pct", 0.025, "scanner", minimum=0.001),
            weights={k: v / total for k, v in weights.items()},
            ibkr_enabled=bool(ib.get("enabled", True)),
            ibkr_scan_codes=tuple(str(c) for c in ib.get("scan_codes", _DEF_CODES)),
            ibkr_instruments=tuple(str(c) for c in ib.get("instruments", _DEF_KINDS)),
            ibkr_location=str(ib.get("location", _DEF_LOCATION)),
            ibkr_rows=int(_num(ib, "rows_per_scan", 50, "scanner.ibkr", minimum=1)),
            stocks=_symbols(fb.get("stocks"), "scanner.fallback.stocks"),
            etfs=_symbols(fb.get("etfs"), "scanner.fallback.etfs"),
            state_path=Path(str(raw.get("state_path", "engine_state/scanner.json"))),
            log_path=Path(str(raw.get("log_path", "engine_state/scanner_log.jsonl"))),
        )


def _symbols(raw: Any, where: str) -> tuple[str, ...]:
    """Lista de símbolos en mayúsculas, sin repetidos y en su orden.

    YAML lee ``ON``, ``NO``, ``YES``... sin comillas como verdadero/falso: un ``True`` aquí es un ticker mal escrito
    (p. ej. ON Semiconductor) y se avisa en vez de buscar en Yahoo el símbolo «TRUE».
    """
    out: list[str] = []
    seen: set[str] = set()
    for item in raw or []:
        if isinstance(item, bool) or not isinstance(item, str | int | float):
            raise ScannerError(f'{where}: {item!r} no es un símbolo (pon entre comillas tickers como "ON")')
        symbol = str(item).strip().upper()
        if symbol and symbol not in seen:
            seen.add(symbol)
            out.append(symbol)
    return tuple(out)


def load_scanner_config() -> ScannerConfig:
    """Lee ``config/scanner.yaml`` (o el ejemplo)."""
    return ScannerConfig.from_dict(load_config("scanner"))
