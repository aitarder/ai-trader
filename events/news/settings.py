"""Sección ``news_v1`` de ``config/events.example.yaml`` (PROVISIONAL). Exige todas las claves y rechaza las demás."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from core.config import load_config

_KEYS = {
    "shadow",
    "model_id",
    "anonymize_entities",
    "publish_margin_hours",
    "max_age_hours",
    "max_tokens",
    "store_path",
    "anthropic_key_env",
    "finnhub_key_env",
}


@dataclass(frozen=True, slots=True)
class NewsSettings:
    shadow: bool
    model_id: str
    anonymize_entities: bool
    publish_margin: timedelta
    max_age: timedelta
    max_tokens: int
    store_path: Path
    anthropic_key_env: str
    finnhub_key_env: str


def load_news_settings(raw: dict[str, Any] | None = None) -> NewsSettings:
    section = load_config("events").get("news_v1") if raw is None else raw
    if not isinstance(section, dict):
        raise ValueError("config/events: falta la sección news_v1")
    if set(section) != _KEYS:
        missing, extra = sorted(_KEYS - set(section)), sorted(set(section) - _KEYS)
        raise ValueError(f"news_v1: claves incorrectas (faltan {missing}, sobran {extra})")

    def number(key: str, *, integer: bool = False) -> float:
        value = section[key]
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or value <= 0
            or (integer and value != int(value))
        ):
            raise ValueError(f"news_v1.{key} debe ser un número positivo{' entero' if integer else ''}")
        return float(value)

    for key in ("shadow", "anonymize_entities"):
        if not isinstance(section[key], bool):
            raise ValueError(f"news_v1.{key} debe ser true o false")
    for key in ("model_id", "store_path", "anthropic_key_env", "finnhub_key_env"):
        if not isinstance(section[key], str) or not section[key].strip():
            raise ValueError(f"news_v1.{key} debe ser un texto")
    return NewsSettings(
        shadow=section["shadow"],
        model_id=section["model_id"],
        anonymize_entities=section["anonymize_entities"],
        publish_margin=timedelta(hours=number("publish_margin_hours")),
        max_age=timedelta(hours=number("max_age_hours")),
        max_tokens=int(number("max_tokens", integer=True)),
        store_path=Path(section["store_path"]),
        anthropic_key_env=section["anthropic_key_env"],
        finnhub_key_env=section["finnhub_key_env"],
    )
