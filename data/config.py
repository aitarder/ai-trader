"""Carga de ``config/data.yaml`` (o del ejemplo si no existe) con validación.

Los parámetros viven en YAML, nunca dentro de la lógica (regla de ``CLAUDE.md``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import yaml

from core.contracts import AssetClass
from core.paths import project_root
from data.sessions import SessionCalendar, SessionClose
from data.splits import DateSplit

REPO_ROOT = project_root()  # S22: la carpeta del repo, o AI_TRADER_HOME si está definida
DEFAULT_CONFIG = REPO_ROOT / "config" / "data.yaml"
EXAMPLE_CONFIG = REPO_ROOT / "config" / "data.example.yaml"


@dataclass(frozen=True, slots=True)
class DataConfig:
    """Configuración completa de ``data/``."""

    store_path: Path
    availability_delay: Mapping[AssetClass, timedelta]
    sessions: SessionCalendar
    max_abs_return: float
    split: DateSplit
    corporate_actions_path: Path | None = None  # CSV de splits/dividendos (C3); None = no configurado
    delisting_return_default: Mapping[str, float] = field(default_factory=dict)  # C17: por bolsa + "default"
    warn_if_universe_is_current: bool = True  # C17
    # C23: margen entre el cierre de una vela de 1 h de bolsa y su ``available_at`` (la última vela del día usa el
    # retraso diario del activo, porque incluye la subasta de cierre).
    intraday_margin: timedelta = timedelta(minutes=5)

    def delay_for(self, asset_class: AssetClass) -> timedelta:
        return self.availability_delay[asset_class]


def _finite_number(value: object, name: str) -> float:
    """Número finito (no bool): ``nan <= 0`` es falso y un NaN pasaría el resto de comprobaciones sin avisar."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{name}: debe ser un número finito, recibido {value!r}")
    return float(value)


def _section(raw: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = raw.get(key)
    if not isinstance(value, Mapping):
        raise ValueError(f"config de datos: falta la sección '{key}'")
    return value


def _utc_day(value: object, name: str) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError(f"splits.{name}: usa solo la fecha (AAAA-MM-DD) o una fecha con zona horaria")
        return value.astimezone(UTC)
    if isinstance(value, date):
        return datetime.combine(value, time(0), tzinfo=UTC)
    if isinstance(value, str):
        return datetime.combine(date.fromisoformat(value), time(0), tzinfo=UTC)
    raise ValueError(f"splits.{name}: fecha no válida ({value!r})")


def _session(raw: object, name: str) -> SessionClose:
    if not isinstance(raw, Mapping) or "timezone" not in raw or "time" not in raw:
        raise ValueError(f"session_close.{name}: necesita 'timezone' y 'time'")
    opening = raw.get("open")
    return SessionClose(
        str(raw["timezone"]),
        time.fromisoformat(str(raw["time"])),
        None if opening is None else time.fromisoformat(str(opening)),
    )


def parse_data_config(raw: Mapping[str, Any], *, base_dir: Path = REPO_ROOT) -> DataConfig:
    """Convierte el diccionario del YAML en ``DataConfig`` validada."""
    delays_raw = _section(raw, "availability_delay_minutes")
    delays: dict[AssetClass, timedelta] = {}
    for asset_class in AssetClass:
        name = f"availability_delay_minutes.{asset_class.value}"
        if asset_class.value not in delays_raw:
            raise ValueError(f"{name}: falta")
        minutes = _finite_number(delays_raw[asset_class.value], name)
        if minutes < 0:
            raise ValueError(f"{name}: no puede ser negativo")
        delays[asset_class] = timedelta(minutes=minutes)

    sessions_raw = _section(raw, "session_close")
    if "default" not in sessions_raw:
        raise ValueError("session_close: falta 'default'")
    sessions = SessionCalendar(
        default=_session(sessions_raw["default"], "default"),
        by_exchange={str(k): _session(v, str(k)) for k, v in sessions_raw.items() if k != "default"},
    )

    cleaning = _section(raw, "cleaning")
    max_abs_return = _finite_number(cleaning.get("max_abs_return", 0), "cleaning.max_abs_return")
    if max_abs_return <= 0:
        raise ValueError("cleaning.max_abs_return debe ser positivo")

    splits = _section(raw, "splits")
    embargo_days = splits.get("embargo_days", 0)
    if isinstance(embargo_days, bool) or not isinstance(embargo_days, int) or embargo_days < 0:
        raise ValueError(f"splits.embargo_days: debe ser un entero >= 0, recibido {embargo_days!r}")
    split = DateSplit(
        train_start=_utc_day(splits.get("train_start"), "train_start"),
        train_end=_utc_day(splits.get("train_end"), "train_end"),
        validation_end=_utc_day(splits.get("validation_end"), "validation_end"),
        oos_end=_utc_day(splits.get("oos_end"), "oos_end"),
        embargo=timedelta(days=embargo_days),
    )

    store_path = Path(str(raw.get("store_path", "data_store/bars")))
    if not store_path.is_absolute():
        store_path = base_dir / store_path

    actions_raw = raw.get("corporate_actions_path")
    actions_path: Path | None = None
    if actions_raw is not None:
        if not isinstance(actions_raw, str) or not actions_raw.strip():
            raise ValueError("corporate_actions_path debe ser una ruta (texto)")
        actions_path = Path(actions_raw)
        if not actions_path.is_absolute():
            actions_path = base_dir / actions_path

    delisting_default: dict[str, float] = {}
    surv_raw = raw.get("survivorship")
    warn_current = True
    if surv_raw is not None:
        if not isinstance(surv_raw, Mapping):
            raise ValueError("survivorship: debe ser una sección")
        defaults_raw = surv_raw.get("delisting_return_default", {})
        if not isinstance(defaults_raw, Mapping):
            raise ValueError("survivorship.delisting_return_default: debe ser un diccionario por bolsa")
        for exchange, value in defaults_raw.items():
            name = f"survivorship.delisting_return_default.{exchange}"
            number = _finite_number(value, name)
            if not -1 <= number <= 0:
                raise ValueError(f"{name}: debe estar entre -1 y 0, recibido {number}")
            delisting_default[str(exchange)] = number
        if delisting_default and "default" not in delisting_default:
            raise ValueError("survivorship.delisting_return_default: falta 'default'")
        warn_value = surv_raw.get("warn_if_universe_is_current", True)
        if not isinstance(warn_value, bool):
            raise ValueError("survivorship.warn_if_universe_is_current debe ser true o false")
        warn_current = warn_value

    intraday_margin = timedelta(minutes=5)
    intraday_raw = raw.get("intraday")
    if intraday_raw is not None:
        if not isinstance(intraday_raw, Mapping):
            raise ValueError("intraday: debe ser una sección")
        minutes = _finite_number(
            intraday_raw.get("availability_margin_minutes", 5), "intraday.availability_margin_minutes"
        )
        if minutes < 0:
            raise ValueError("intraday.availability_margin_minutes: no puede ser negativo")
        intraday_margin = timedelta(minutes=minutes)

    return DataConfig(
        store_path=store_path,
        availability_delay=delays,
        sessions=sessions,
        max_abs_return=max_abs_return,
        split=split,
        corporate_actions_path=actions_path,
        delisting_return_default=delisting_default,
        warn_if_universe_is_current=warn_current,
        intraday_margin=intraday_margin,
    )


def load_data_config(path: Path | None = None) -> DataConfig:
    """Lee ``config/data.yaml``; si no existe, ``config/data.example.yaml``."""
    if path is None:
        path = DEFAULT_CONFIG if DEFAULT_CONFIG.exists() else EXAMPLE_CONFIG
    with path.open(encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    if not isinstance(raw, Mapping):
        raise ValueError(f"{path}: el archivo de configuración debe ser un diccionario YAML")
    return parse_data_config(raw)
