"""Sección ``live_v1`` de ``config/events.example.yaml`` (PROVISIONAL). Exige todas las claves y rechaza las demás."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from core.config import load_config

_TOP = {
    "poll_minutes",
    "important_min_importance",
    "important_max_age_minutes",
    "rules_confidence",
    "calendar",
    "briefing",
}
_CAL = {
    "min_importance",
    "no_open_hours_before",
    "no_open_minutes_after",
    "risk_multiplier_event_day",
    "earnings_lookahead_days",
    "macro_applies_to_crypto",
    "macro_events",
}
_BRIEF = {
    "model_id",
    "max_tokens",
    "open_report_minutes_before_open",
    "close_report_minutes_after_close",
    "max_news",
}


@dataclass(frozen=True, slots=True)
class MacroEventSpec:
    name: str
    at: datetime
    importance: float


@dataclass(frozen=True, slots=True)
class CalendarSettings:
    min_importance: float
    no_open_before: timedelta
    no_open_after: timedelta
    risk_multiplier_event_day: float
    earnings_lookahead: timedelta
    macro_applies_to_crypto: bool
    macro_events: tuple[MacroEventSpec, ...]


@dataclass(frozen=True, slots=True)
class BriefingSettings:
    model_id: str
    max_tokens: int
    open_report_before_open: timedelta
    close_report_after_close: timedelta
    max_news: int


@dataclass(frozen=True, slots=True)
class LiveSettings:
    poll: timedelta
    important_min_importance: float
    important_max_age: timedelta
    rules_confidence: float
    calendar: CalendarSettings
    briefing: BriefingSettings


def _check_keys(name: str, section: Any, keys: set[str]) -> dict[str, Any]:
    if not isinstance(section, dict):
        raise ValueError(f"config/events: falta la sección {name}")
    if set(section) != keys:
        raise ValueError(
            f"{name}: claves incorrectas (faltan {sorted(keys - set(section))}, sobran {sorted(set(section) - keys)})"
        )
    return section


def _num(
    section: dict[str, Any], name: str, key: str, *, low: float = 0.0, high: float | None = None, strict: bool = True
) -> float:
    value = section[key]
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError(f"{name}.{key} debe ser un número")
    below = value <= low if strict else value < low
    if below or (high is not None and value > high):
        raise ValueError(f"{name}.{key} fuera de rango")
    return float(value)


def _parse_macro(raw: Any) -> tuple[MacroEventSpec, ...]:
    if not isinstance(raw, list):
        raise ValueError("calendar.macro_events debe ser una lista")
    out: list[MacroEventSpec] = []
    for row in raw:
        if not isinstance(row, dict) or set(row) != {"name", "at", "importance"}:
            raise ValueError("cada macro_events necesita exactamente name, at e importance")
        name, at, importance = row["name"], row["at"], row["importance"]
        if not isinstance(name, str) or not name.strip():
            raise ValueError("macro_events.name debe ser un texto")
        if isinstance(at, datetime):
            when = at
        elif isinstance(at, str):
            try:
                when = datetime.fromisoformat(at.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"macro_events.at ilegible: {at!r}") from exc
        else:
            raise ValueError("macro_events.at debe ser una fecha ISO 8601")
        if when.tzinfo is None:
            raise ValueError("macro_events.at debe llevar zona horaria (usa Z para UTC)")
        if isinstance(importance, bool) or not isinstance(importance, int | float) or not 0 < importance <= 1:
            raise ValueError("macro_events.importance debe estar en (0, 1]")
        out.append(MacroEventSpec(name.strip(), when.astimezone(UTC), float(importance)))
    return tuple(sorted(out, key=lambda e: e.at))


def load_live_settings(raw: dict[str, Any] | None = None) -> LiveSettings:
    section = _check_keys("live_v1", load_config("events").get("live_v1") if raw is None else raw, _TOP)
    cal = _check_keys("live_v1.calendar", section["calendar"], _CAL)
    brief = _check_keys("live_v1.briefing", section["briefing"], _BRIEF)
    if not isinstance(cal["macro_applies_to_crypto"], bool):
        raise ValueError("calendar.macro_applies_to_crypto debe ser true o false")
    if not isinstance(brief["model_id"], str) or not brief["model_id"].strip():
        raise ValueError("briefing.model_id debe ser un texto")
    return LiveSettings(
        poll=timedelta(minutes=_num(section, "live_v1", "poll_minutes")),
        important_min_importance=_num(section, "live_v1", "important_min_importance", high=1.0),
        important_max_age=timedelta(minutes=_num(section, "live_v1", "important_max_age_minutes")),
        rules_confidence=_num(section, "live_v1", "rules_confidence", high=1.0),
        calendar=CalendarSettings(
            min_importance=_num(cal, "calendar", "min_importance", high=1.0, strict=False),
            no_open_before=timedelta(hours=_num(cal, "calendar", "no_open_hours_before", strict=False)),
            no_open_after=timedelta(minutes=_num(cal, "calendar", "no_open_minutes_after", strict=False)),
            risk_multiplier_event_day=_num(cal, "calendar", "risk_multiplier_event_day", high=1.0),
            earnings_lookahead=timedelta(days=_num(cal, "calendar", "earnings_lookahead_days")),
            macro_applies_to_crypto=cal["macro_applies_to_crypto"],
            macro_events=_parse_macro(cal["macro_events"]),
        ),
        briefing=BriefingSettings(
            model_id=brief["model_id"],
            max_tokens=int(_num(brief, "briefing", "max_tokens")),
            open_report_before_open=timedelta(
                minutes=_num(brief, "briefing", "open_report_minutes_before_open", strict=False)
            ),
            close_report_after_close=timedelta(
                minutes=_num(brief, "briefing", "close_report_minutes_after_close", strict=False)
            ),
            max_news=int(_num(brief, "briefing", "max_news")),
        ),
    )
