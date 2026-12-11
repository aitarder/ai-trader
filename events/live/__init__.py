"""Noticias en directo, calendario y informes (bloque C29). Amplía ``events/`` sin tocar ``news/``,
``earnings`` ni ``regime``.

- ``rules``: clasificador por reglas (importancia y sentido) y ``FallbackClassifier``.
- ``important``: ``important_news`` / ``ImportantNewsSource`` (el evento «noticia importante» que usa S34).
- ``poller``: ``poll_once`` / ``run_polling`` (consulta cada pocos minutos).
- ``calendar``: ``EventCalendar`` (macro + resultados): no abrir antes del evento y bajar riesgo ese día.
- ``briefing``: informes de apertura y cierre (solo explican).
"""

from events.live.briefing import CLOSE, OPEN, BriefingData, build_briefing, due_report, generate_briefing, render_plain
from events.live.calendar import (
    CalendarEventSource,
    EntryCheck,
    EventCalendar,
    FinnhubEarningsCalendar,
    ScheduledEvent,
    macro_events,
)
from events.live.important import AssetReaction, ImportantNews, ImportantNewsSource, important_news
from events.live.poller import poll_once, run_polling
from events.live.rules import FallbackClassifier, RuleClassifier
from events.live.settings import LiveSettings, load_live_settings

__all__ = [
    "CLOSE",
    "OPEN",
    "AssetReaction",
    "BriefingData",
    "CalendarEventSource",
    "EntryCheck",
    "EventCalendar",
    "FallbackClassifier",
    "FinnhubEarningsCalendar",
    "ImportantNews",
    "ImportantNewsSource",
    "LiveSettings",
    "RuleClassifier",
    "ScheduledEvent",
    "build_briefing",
    "due_report",
    "generate_briefing",
    "important_news",
    "load_live_settings",
    "macro_events",
    "poll_once",
    "render_plain",
    "run_polling",
]
