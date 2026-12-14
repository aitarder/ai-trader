"""Universo multiactivo (bloque C26): bonos, oro, materias primas, inmuebles, países y acciones europeas.

Se configura en ``config/multiasset.example.yaml``. Al cargarse se comprueba que cada activo encendido tenga
sesión (``config/data``: ``session_close``) y, si no cotiza en USD, costes de su bolsa (``config/risk_limits``:
``costs.exchanges``): nunca se le aplican por error los de EE. UU.

Dos niveles:

- **Vigilados** (``watched``): todo lo encendido. Se descargan datos y se pueden mirar en las pantallas.
- **Operables** (``operable``): solo los vigilados que han pasado la validación (walk-forward). La aprobación se
  guarda con su motivo en ``approved_path`` (JSON) con :func:`approve`; quitarla con :func:`revoke`.

Las clases de ``locked_classes`` (cripto por la decisión #34; futuros micro y divisas hasta decidir) no se pueden
encender: el archivo da error. Solo lectura de datos; este módulo no envía órdenes.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from core.config import load_config
from core.contracts import AssetClass, Instrument
from data.exchanges import canonical_exchange


class MultiAssetError(ValueError):
    """Configuración del universo multiactivo inválida."""


@dataclass(frozen=True, slots=True)
class AssetEntry:
    """Un activo del universo con su grupo y el ticker de datos gratis."""

    instrument: Instrument
    group: str
    yahoo: str  # ticker de Yahoo (igual al símbolo si no se indica)


@dataclass(frozen=True, slots=True)
class MultiAssetUniverse:
    """Universo cargado y comprobado. ``approved`` son los símbolos que han pasado la validación."""

    entries: tuple[AssetEntry, ...]
    approved_path: Path
    disabled_groups: tuple[str, ...] = ()
    approved: frozenset[str] = field(default_factory=frozenset)

    def watched(self) -> list[Instrument]:
        """Todos los activos encendidos (se miran; no se operan si no están aprobados)."""
        return [e.instrument for e in self.entries]

    def operable(self) -> list[Instrument]:
        """Solo los encendidos que ya pasaron la validación."""
        return [e.instrument for e in self.entries if e.instrument.symbol in self.approved]

    def is_operable(self, symbol: str) -> bool:
        """``True`` si ``symbol`` está encendido y aprobado."""
        return symbol in self.approved and any(e.instrument.symbol == symbol for e in self.entries)

    def entry(self, symbol: str) -> AssetEntry | None:
        """El activo con ese símbolo, o ``None``."""
        return next((e for e in self.entries if e.instrument.symbol == symbol), None)


def _str_list(value: Any, where: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise MultiAssetError(f"{where}: debe ser una lista de textos")
    return [v.strip() for v in value]


def _asset_class(value: Any, where: str) -> AssetClass:
    try:
        return AssetClass(str(value).strip().lower())
    except ValueError as exc:
        raise MultiAssetError(f"{where}: clase de activo no válida {value!r}") from exc


def _group_entries(name: str, raw: Mapping[str, Any]) -> list[AssetEntry]:
    where = f"multiasset.groups.{name}"
    asset = _asset_class(raw.get("asset"), f"{where}.asset")
    default_exchange = raw.get("exchange")
    default_currency = str(raw.get("currency", "USD"))
    rows: list[Mapping[str, Any]] = [{"symbol": s} for s in _str_list(raw.get("symbols"), f"{where}.symbols")]
    extra = raw.get("instruments") or []
    if not isinstance(extra, list) or not all(isinstance(r, Mapping) for r in extra):
        raise MultiAssetError(f"{where}.instruments: debe ser una lista de diccionarios")
    rows.extend(extra)
    if not rows:
        raise MultiAssetError(f"{where}: no tiene activos")
    out: list[AssetEntry] = []
    for i, row in enumerate(rows):
        symbol = str(row.get("symbol", "")).strip()
        if not symbol:
            raise MultiAssetError(f"{where}[{i}]: falta symbol")
        exchange = canonical_exchange(row.get("exchange", default_exchange))
        currency = str(row.get("currency", default_currency)).strip().upper()
        inst = Instrument(symbol, asset, currency, exchange)
        out.append(AssetEntry(inst, name, str(row.get("yahoo", symbol)).strip() or symbol))
    return out


def _check_markets(
    entries: Iterable[AssetEntry], sessions: Mapping[str, Any], cost_exchanges: Mapping[str, Any]
) -> None:
    """Cada activo con sesión conocida y, fuera de USD, con costes de su bolsa."""
    cost_keys = {canonical_exchange(k) for k in cost_exchanges}
    for e in entries:
        inst = e.instrument
        if inst.asset_class not in (AssetClass.STOCK, AssetClass.ETF, AssetClass.INDEX):
            continue
        if inst.exchange is not None and inst.exchange not in sessions:
            raise MultiAssetError(f"{inst.symbol}: la bolsa {inst.exchange} no tiene sesión en config/data")
        if inst.currency != "USD":
            if inst.exchange is None:
                raise MultiAssetError(f"{inst.symbol}: activo en {inst.currency} sin bolsa")
            if inst.exchange not in cost_keys:
                raise MultiAssetError(
                    f"{inst.symbol}: la bolsa {inst.exchange} no tiene costes en config/risk_limits (costs.exchanges)"
                )


def load_approved(path: Path) -> frozenset[str]:
    """Símbolos aprobados por la validación (archivo ausente = ninguno)."""
    if not path.exists():
        return frozenset()
    data = json.loads(path.read_text(encoding="utf-8"))
    approved = data.get("approved", {}) if isinstance(data, dict) else {}
    if not isinstance(approved, dict):
        raise MultiAssetError(f"{path}: 'approved' debe ser un diccionario símbolo -> motivo")
    return frozenset(str(k) for k in approved)


def _write_approved(path: Path, approved: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps({"approved": dict(approved)}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_raw(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    approved = data.get("approved", {}) if isinstance(data, dict) else {}
    return dict(approved) if isinstance(approved, dict) else {}


def approve(path: Path, symbol: str, reason: str, when: datetime) -> None:
    """Marca ``symbol`` como aprobado por la validación, con su motivo (p. ej. «walk-forward OK, Sharpe def. 0,9»)."""
    if not reason.strip():
        raise MultiAssetError("approve: hace falta un motivo")
    current = _read_raw(path)
    current[symbol] = {"reason": reason.strip(), "at": when.isoformat()}
    _write_approved(path, current)


def revoke(path: Path, symbol: str) -> None:
    """Quita la aprobación de ``symbol`` (vuelve a solo vigilado)."""
    current = _read_raw(path)
    if current.pop(symbol, None) is not None:
        _write_approved(path, current)


def build_universe(
    raw: Mapping[str, Any],
    *,
    sessions: Mapping[str, Any],
    cost_exchanges: Mapping[str, Any],
    approved: frozenset[str] | None = None,
) -> MultiAssetUniverse:
    """Universo a partir del diccionario de la config (comprueba clases bloqueadas, sesiones y costes)."""
    locked = {_asset_class(c, "multiasset.locked_classes") for c in _str_list(raw.get("locked_classes"), "locked")}
    groups = raw.get("groups") or {}
    if not isinstance(groups, Mapping):
        raise MultiAssetError("multiasset.groups: debe ser un diccionario")
    entries: list[AssetEntry] = []
    disabled: list[str] = []
    for name, group in groups.items():
        if not isinstance(group, Mapping):
            raise MultiAssetError(f"multiasset.groups.{name}: debe ser un diccionario")
        group_entries = _group_entries(str(name), group)
        if not bool(group.get("enabled", False)):
            disabled.append(str(name))
            continue
        if group_entries[0].instrument.asset_class in locked:
            raise MultiAssetError(
                f"multiasset.groups.{name}: la clase {group_entries[0].instrument.asset_class} está bloqueada "
                "(locked_classes); encenderla necesita una decisión de los dos en docs/DECISIONES.md"
            )
        entries.extend(group_entries)
    seen: set[str] = set()
    for e in entries:
        if e.instrument.symbol in seen:
            raise MultiAssetError(f"multiasset: {e.instrument.symbol} aparece dos veces")
        seen.add(e.instrument.symbol)
    _check_markets(entries, sessions, cost_exchanges)
    approved_path = Path(str(raw.get("approved_path", "engine_state/assets_approved.json")))
    ok = approved if approved is not None else load_approved(approved_path)
    return MultiAssetUniverse(tuple(entries), approved_path, tuple(disabled), ok)


def load_multiasset() -> MultiAssetUniverse:
    """Universo de ``config/multiasset(.example).yaml`` comprobado contra ``data`` y ``risk_limits``."""
    raw = load_config("multiasset")
    sessions = load_config("data").get("session_close", {}) or {}
    costs = (load_config("risk_limits").get("costs", {}) or {}).get("exchanges", {}) or {}
    return build_universe(raw, sessions=sessions, cost_exchanges=costs)


__all__ = [
    "AssetEntry",
    "MultiAssetError",
    "MultiAssetUniverse",
    "approve",
    "build_universe",
    "load_approved",
    "load_multiasset",
    "revoke",
]
