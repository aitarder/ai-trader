"""Notificaciones en el móvil (bloque S28): operaciones, alertas y errores del motor, aunque la app esté cerrada.

En el ordenador ya avisa la app (``app/src/lib/notify.ts``) mientras está abierta. Para el móvil se usa **ntfy**
(gratis y de código abierto): la API manda cada aviso a un «tema» privado y la app ntfy del móvil lo enseña como
notificación. Se configura en el ``.env`` del servidor:

- ``NTFY_TEMA``: nombre del tema, largo y difícil de adivinar (quien lo sepa puede leer los avisos). Vacío = apagado.
- ``NTFY_SERVIDOR``: por defecto ``https://ntfy.sh``; puede ser uno propio.
- ``NTFY_TOKEN``: opcional, si el servidor ntfy pide usuario.
- ``NTFY_NOMBRE``: título con el que llega cada aviso (por defecto «Jordan Belfort», el nombre del bot); el
  asunto concreto va en la primera línea del texto.
- ``NTFY_SILENCIO``: horas sin avisos de lunes a viernes, p. ej. ``08:00-14:30`` (clase). Lo que pase en ese rato se
  guarda y llega en un solo aviso al terminar. Vacío = sin silencio. ``NTFY_ZONA``: zona horaria (``Atlantic/Canary``).

Qué se avisa (lo que deja el motor en su diario): ejecuciones (operaciones), decisiones bloqueadas por ``risk/``,
kill-switch, avisos del motor que hablan de errores o paradas y el informe diario tras el cierre. Las decisiones
bloqueadas van juntas: la primera sale al momento y las siguientes en un solo resumen como mucho cada
:data:`BLOCK_SUMMARY_MINUTES` minutos, para no gastar el cupo diario de ntfy.sh (250 avisos, compartido con el
vigilante de la Surface). Los fallos al bajar datos (:data:`DATA_NOTES`, casi siempre Yahoo) van igual: el primero
sale al momento y los demás, sea cual sea el valor, en un solo aviso como mucho cada :data:`DATA_SUMMARY_MINUTES`
minutos. Cada aviso se manda
una sola vez: el punto por el que va se guarda en ``engine_state/notificaciones.json`` (solo cuenta el último día del
diario; lo anterior ya salió o caducó). Los avisos nunca incluyen
claves ni tokens; solo símbolo, cantidad, precio y motivo. Un fallo de red nunca para nada: se reintenta
en la siguiente vuelta.

Salud del bot (avisos urgentes): además del diario, se vigila el estado de los procesos que lleva la app (motor e
IB Gateway, ``bot_local``). Avisa cuando uno se para y necesita una persona, cuando se relanza una y otra vez, cuando
el motor lleva más de :data:`WAIT_ALERT_MINUTES` minutos esperando a IBKR, y otra vez cuando vuelve a estar en marcha.

Latido (la Surface apagada no puede avisar de que está apagada): cada :data:`HEARTBEAT_MINUTES` minutos se deja en
ntfy un aviso PROGRAMADO para dentro de :data:`SILENT_ALERT_MINUTES` minutos que sustituye al anterior (mismo
identificador de secuencia). Mientras el ordenador funciona nunca sale; si se apaga, hiberna o pierde internet, nadie
lo sustituye y ntfy lo entrega solo. Gasta 48 avisos al día del cupo. Si caería en horas de silencio, se programa
para cuando acaban. Solo late el ordenador que lleva el bot («este ordenador es el bot»).

El tema se relee en cada vuelta (``config_source``): si se pone desde la app, empieza a avisar sin reiniciar.
"""

from __future__ import annotations

import base64
import json
import re
import threading
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException

from core.files import read_text, write_text
from engine.narrator import count
from product_api.velas import frame_label

ERROR_WORDS = ("error", "parado", "detenido", "kill-switch", "no se pudo", "sin conexión", "descuadre", "fallo")
# Al principio de palabra: «disparador» lleva dentro «parado» y cada disparo de los precios en directo (0.3.25)
# salía como «Aviso del motor» urgente, decenas por hora, hasta gastar el cupo de ntfy (23-12).
_ERROR_RE = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(w) for w in ERROR_WORDS) + ")", re.IGNORECASE)
MAX_PER_ROUND = 10  # si se acumulan muchos (p. ej. tras horas apagado), se manda un resumen en vez de cien avisos
WAIT_ALERT_MINUTES = 10.0  # el motor esperando a IBKR más de esto = IBKR caído o IB Gateway sin abrir
DEFAULT_NAME = "Jordan Belfort"
DAILY_REPORT_PREFIX = "informe diario: "  # = engine.daily_report.NOTE_PREFIX (la API no importa el motor)
QUIET_NOTES = ("descarte del director: ", "noticias: ")  # notas del motor que nunca son un aviso para el móvil
REPORT_KEY = "informe:"  # el resumen del día va siempre suelto (nunca dentro de «avisos acumulados»)
REPORT_MAX_CHARS = 3500  # ntfy admite 4 KB por aviso
RELAUNCH_ALERT_FROM = 3  # relanzamientos seguidos a partir de los que se avisa (luego, uno cada 10)
WINDOW_HOURS = 24.0  # solo cuenta el último día del diario (con su propia hora): lo anterior ya salió o caducó
RATE_LIMIT_PAUSE_MINUTES = 15.0  # ntfy responde 429 (cupo diario de ntfy.sh o ráfaga): se espera sin insistir
# Bloqueos de risk/: como mucho un aviso cada tanto. El 23-12 salieron 62 sueltos (uno por propuesta frenada por el
# tope por sentido, en cada paso) y, con los disparadores, gastaron el cupo de ntfy a las 18:46 UTC.
BLOCK_SUMMARY_MINUTES = 60.0
# Fallos al bajar datos, por tipo. Cuando Yahoo falla a ratos, en cada paso caen valores distintos: el texto cambia, no
# cuenta como repetido y salía un aviso por paso. El de «no se pudo bajar ninguna vela nueva» (``engine.bar_watch``) no
# está aquí a propósito: sale una vez por corte, dice que el bot ha dejado de decidir y va suelto.
DATA_NOTES = {
    "datos: no se pudo actualizar ": "Velas",
    "análisis en directo: error ": "Precios en directo",
    "resultados: no se pudo saber ": "Fechas de resultados",
}
DATA_SUMMARY_MINUTES = 60.0
DATA_TITLE = "Fallo al bajar datos"
HEARTBEAT_MINUTES = 30.0
SILENT_ALERT_MINUTES = 90.0  # tres latidos: un corte corto de internet o un cambio de versión no dan falsa alarma
HEARTBEAT_ID = "latido-ordenador"
BLOCK_KEY = "block:"
BLOCK_TITLE = "Bloqueada por riesgo: "
# Notas que el motor repite en cada intento mientras dura el fallo: la misma, como mucho una vez cada tanto. Con el
# Gateway caído salía una cada 5 min (cada 30 s si fallaba el análisis en directo) y gastaban el cupo de ntfy. Las demás
# salen siempre: si un stop se pierde, vuelve y se pierde otra vez, el segundo aviso es igual al primero y hace falta.
REPEATED_NOTES = (
    "error en el paso: ",
    "análisis en directo: error ",
    "datos: no se pudo actualizar ",
    "kill-switch: sin precio válido ",
)
REPEAT_MINUTES = 60.0


@dataclass(frozen=True, slots=True)
class NtfyConfig:
    topic: str = ""
    server: str = "https://ntfy.sh"
    token: str = ""
    quiet: tuple[time, time] | None = None  # silencio de lunes a viernes (hora local de ``zone``)
    zone: str = "Atlantic/Canary"
    name: str = DEFAULT_NAME  # título de todos los avisos en el móvil

    @property
    def enabled(self) -> bool:
        return bool(self.topic.strip())

    def is_quiet(self, now: datetime) -> bool:
        """¿Estamos en las horas de silencio (lunes a viernes)?"""
        if self.quiet is None:
            return False
        local = now.astimezone(ZoneInfo(self.zone))
        start, end = self.quiet
        return local.weekday() < 5 and start <= local.time() < end

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> NtfyConfig:
        topic = env.get("NTFY_TEMA", "").strip()
        if topic and (len(topic) < 12 or not all(c.isalnum() or c in "-_" for c in topic)):
            raise ValueError("NTFY_TEMA: al menos 12 letras, números, - o _ (que no se pueda adivinar)")
        server = (env.get("NTFY_SERVIDOR") or "https://ntfy.sh").strip().rstrip("/")
        if not server.startswith("https://"):
            raise ValueError("NTFY_SERVIDOR debe empezar por https://")
        zone = (env.get("NTFY_ZONA") or "Atlantic/Canary").strip()
        try:
            ZoneInfo(zone)
        except Exception as exc:
            raise ValueError(f"NTFY_ZONA: zona horaria desconocida ({zone})") from exc
        return cls(
            topic,
            server,
            env.get("NTFY_TOKEN", "").strip(),
            _parse_quiet(env.get("NTFY_SILENCIO", "")),
            zone,
            (env.get("NTFY_NOMBRE") or DEFAULT_NAME).strip()[:60],
        )


def _parse_quiet(text: str) -> tuple[time, time] | None:
    text = text.strip()
    if not text:
        return None
    try:
        start, end = (time.fromisoformat(part.strip()) for part in text.split("-"))
    except ValueError as exc:
        raise ValueError("NTFY_SILENCIO: escribe las horas así: 08:00-14:30") from exc
    if not start < end:
        raise ValueError("NTFY_SILENCIO: la hora de inicio debe ser anterior a la de fin")
    return start, end


@dataclass(frozen=True, slots=True)
class Message:
    key: str  # identificador estable para no repetir
    title: str
    body: str
    priority: str = "default"  # ntfy: min, low, default, high, urgent
    tags: str = ""
    at: str = ""  # hora ISO del hecho (diario o cambio de salud); marca qué avisos siguen dentro de la ventana
    deliver_at: datetime | None = None  # entrega programada en ntfy (None = ya); solo la usa el latido
    sequence: str = ""  # ntfy sustituye el aviso programado que tenga el mismo identificador


def _fmt(x: object) -> str:
    return f"{x:,.4g}" if isinstance(x, int | float) else str(x)


def messages_from_entries(entries: Iterable[Mapping[str, Any]]) -> list[Message]:
    """Avisos a partir de entradas del diario (el formato de ``/diario``), del más antiguo al más reciente."""
    out: list[Message] = []
    for e in sorted(entries, key=lambda x: str(x.get("at"))):
        kind, at, symbol = e.get("tipo"), str(e.get("at")), e.get("simbolo") or ""
        if kind == "fill":
            qty = float(e.get("quantity") or 0.0)
            side = "Compra" if qty > 0 else "Venta"
            frame = frame_label(e.get("velas"))
            out.append(
                Message(
                    f"fill:{at}:{symbol}:{qty}",
                    f"Operación: {side} {symbol}",
                    f"{_fmt(abs(qty))} a {_fmt(e.get('price'))} · costes {_fmt(e.get('costs'))}"
                    + (f" · velas de {frame}" if frame else ""),
                    tags="moneybag",
                    at=at,
                )
            )
        elif kind == "decision":
            verdict = e.get("verdict") or {}
            if verdict.get("decision") == "block" and (verdict.get("proposal") or {}).get("direction") != "flat":
                reasons = "; ".join(str(r) for r in verdict.get("reasons") or []) or "sin motivo"
                out.append(Message(f"{BLOCK_KEY}{at}:{symbol}", f"{BLOCK_TITLE}{symbol}", reasons, "low", "shield", at))
        elif kind == "note":
            text = str(e.get("mensaje") or "")
            if text.startswith(DAILY_REPORT_PREFIX):  # informe diario tras el cierre (engine.daily_report)
                # 1.ª línea: titular; resto (si lo hay): resumen para el móvil con el porqué de cada operación.
                headline, _, phone = text.removeprefix(DAILY_REPORT_PREFIX).partition("\n")
                body = (phone.strip() or headline)[:REPORT_MAX_CHARS]
                out.append(Message(f"{REPORT_KEY}{at}", "Resumen del día", body, "default", "bar_chart", at))
            elif text.startswith(QUIET_NOTES):
                continue  # descartes normales (van al informe diario) y noticias en sombra (no operan): no al móvil
            elif _ERROR_RE.search(text):
                body = text if not symbol or symbol in text else f"{symbol}: {text}"
                out.append(Message(f"note:{at}:{text[:40]}", "Aviso del motor", body[:400], "high", "warning", at))
    return out


_PROC_NAMES = {"motor": "El motor", "gateway": "IB Gateway"}


def _minutes_since(iso: object, now: datetime) -> float:
    try:
        start = datetime.fromisoformat(str(iso))
    except ValueError:
        return 0.0
    if start.tzinfo is None:
        start = start.replace(tzinfo=UTC)
    return (now - start).total_seconds() / 60.0


def health_messages(health: Mapping[str, Mapping[str, Any]], now: datetime, alerted: dict[str, bool]) -> list[Message]:
    """Avisos urgentes a partir del estado de los procesos vigilados (``Supervisor.status()``).

    ``alerted`` guarda qué procesos tienen un aviso de problema pendiente, para mandar «vuelve a estar en marcha»
    una sola vez cuando se recuperan. Las claves llevan el instante del cambio de estado: cada problema avisa una vez.
    """
    out: list[Message] = []
    for proc, st in health.items():
        name = _PROC_NAMES.get(proc, proc)
        state, since = str(st.get("estado") or ""), str(st.get("desde") or "")
        detail = str(st.get("detalle") or "")[:300]
        # Seguidos: el total desde que se abrió la app no vale (tras días abierta, cada relanzamiento suelto avisaría).
        launches = int(st.get("caidas_seguidas", st.get("lanzamientos")) or 0)
        if state == "necesita_persona":
            out.append(
                Message(
                    f"salud:{proc}:persona:{since}",
                    f"{name} parado: necesita que lo mires",
                    detail,
                    "urgent",
                    "rotating_light",
                    since,
                )
            )
            alerted[proc] = True
        elif state == "relanzando" and launches >= RELAUNCH_ALERT_FROM:
            out.append(
                Message(
                    f"salud:{proc}:relanza:{launches // 10}",
                    f"{name} se cae y se relanza",
                    f"Lleva {launches} arranques seguidos. {detail}",
                    "high",
                    "rotating_light",
                    since,
                )
            )
            alerted[proc] = True
        elif state == "esperando" and (waited := _minutes_since(since, now)) >= WAIT_ALERT_MINUTES:
            out.append(
                Message(
                    f"salud:{proc}:espera:{since}",
                    f"{name} lleva {waited:.0f} min sin poder arrancar",
                    detail or "Esperando a IBKR.",
                    "high",
                    "rotating_light",
                    since,
                )
            )
            alerted[proc] = True
        elif state == "en_marcha" and alerted.pop(proc, False):
            out.append(
                Message(
                    f"salud:{proc}:ok:{since}",
                    f"{name} vuelve a estar en marcha",
                    "Todo en orden de nuevo.",
                    "default",
                    "white_check_mark",
                    since,
                )
            )
    return out


def _parse_at(text: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)


def _horizon(messages: Iterable[Message]) -> datetime | None:
    """Inicio de la ventana: :data:`WINDOW_HOURS` antes del aviso más reciente del diario (su hora, no la del reloj)."""
    moments = [t for m in messages if (t := _parse_at(m.at)) is not None]
    return max(moments) - timedelta(hours=WINDOW_HOURS) if moments else None


def _in_window(message: Message, horizon: datetime | None) -> bool:
    moment = _parse_at(message.at)
    return horizon is None or moment is None or moment >= horizon


def _repeated(message: Message) -> bool:
    return message.key.removeprefix(f"note:{message.at}:").startswith(REPEATED_NOTES)


def _is_data(message: Message) -> bool:
    return message.key.removeprefix(f"note:{message.at}:").startswith(tuple(DATA_NOTES))


def _rejected_for_good(exc: Exception) -> bool:
    """ntfy rechaza ese aviso en concreto (4xx que no es 429): reintentarlo no sirve y atascaría a los demás."""
    return isinstance(exc, urllib.error.HTTPError) and 400 <= exc.code < 500 and exc.code != 429


def _rate_limited(exc: Exception) -> bool:
    return isinstance(exc, urllib.error.HTTPError) and exc.code == 429


def held_summary(held: Sequence[Message]) -> Message:
    """Un solo aviso con lo que pasó durante el silencio (lo urgente primero)."""
    order = {"urgent": 0, "high": 1, "default": 2, "low": 3, "min": 4}
    ranked = sorted(held, key=lambda m: order.get(m.priority, 2))
    lines = [f"• {m.title}" for m in ranked[:12]]
    if len(ranked) > 12:
        lines.append(f"… y {len(ranked) - 12} más (detalle en el Diario de la app).")
    top = min((order.get(m.priority, 2) for m in held), default=2)
    return Message(
        f"silencio:{held[-1].key}",
        f"AI Trader: {count(len(held), 'aviso', 'avisos')} mientras estabas en clase",
        "\n".join(lines),
        "high" if top <= 1 else "default",
        "school",
    )


def blocks_summary(blocks: Sequence[Message]) -> Message:
    """Un solo aviso con las entradas que ``risk/`` frenó, agrupadas por motivo (el más repetido primero)."""
    if len(blocks) == 1:
        return blocks[0]
    groups: dict[str, list[str]] = {}
    for m in blocks:
        groups.setdefault(m.body, []).append(m.title.removeprefix(BLOCK_TITLE))
    ranked = sorted(groups.items(), key=lambda item: -len(item[1]))
    lines = []
    for reason, symbols in ranked[:6]:
        names = list(dict.fromkeys(symbols))
        shown = ", ".join(names[:6]) + (f" y {len(names) - 6} más" if len(names) > 6 else "")
        lines.append(f"• {len(symbols)} × {reason[:160]} ({shown})")
    if len(ranked) > 6:
        lines.append(f"… y {sum(len(s) for _, s in ranked[6:])} más (detalle en el Diario de la app).")
    return Message(
        f"bloqueos:{blocks[-1].key}",
        f"Entradas frenadas por riesgo: {len(blocks)}",
        "\n".join(lines),
        "low",
        "shield",
        blocks[-1].at,
    )


def data_summary(failures: Sequence[Message]) -> Message:
    """Un solo aviso con los fallos al bajar datos: cuántos hubo de cada tipo y el último de cada uno."""
    groups: dict[str, list[Message]] = {}
    for m in failures:
        kind = next((name for prefix, name in DATA_NOTES.items() if m.body.startswith(prefix)), "Otros")
        groups.setdefault(kind, []).append(m)
    lines = [
        f"• {kind}: {ms[-1].body[:300]}" if len(ms) == 1 else f"• {kind}: {len(ms)} fallos. Último: {ms[-1].body[:300]}"
        for kind, ms in groups.items()
    ]
    title = DATA_TITLE if len(failures) == 1 else f"{DATA_TITLE}: {len(failures)} avisos juntos"
    return Message(f"fallos:{failures[-1].key}", title, "\n".join(lines), "high", "warning", failures[-1].at)


def heartbeat_message(config: NtfyConfig, now: datetime) -> Message:
    """Aviso programado que solo llega si el ordenador deja de renovarlo."""
    when = now + timedelta(minutes=SILENT_ALERT_MINUTES)
    if config.quiet is not None and config.is_quiet(when):
        end = datetime.combine(when.astimezone(ZoneInfo(config.zone)).date(), config.quiet[1], ZoneInfo(config.zone))
        when = end.astimezone(UTC)
    last = now.astimezone(ZoneInfo(config.zone))
    return Message(
        HEARTBEAT_ID,
        "El ordenador del bot no da señal",
        f"Última señal: {last:%d-%m a las %H:%M}. Puede estar apagado, sin batería o sin internet, o con la app "
        "cerrada. Los stops puestos en IBKR siguen activos.",
        "urgent",
        "rotating_light",
        deliver_at=when,
        sequence=HEARTBEAT_ID,
    )


TAG_CATEGORY = {  # S40: qué recibir
    "moneybag": "operaciones",
    "shield": "bloqueos",
    "warning": "errores",
    "rotating_light": "errores",
    "white_check_mark": "errores",
}


class Notifier:
    """Manda los avisos nuevos. ``entries`` lee el diario; ``send`` es la llamada a ntfy (falsa en los tests)."""

    def __init__(
        self,
        config: NtfyConfig,
        entries: Callable[[], Sequence[Mapping[str, Any]]],
        cursor_path: Path,
        send: Callable[[NtfyConfig, Message], None] | None = None,
        allowed: Callable[[], Collection[str]] | None = None,
        *,
        config_source: Callable[[], NtfyConfig] | None = None,
        health: Callable[[], Mapping[str, Mapping[str, Any]]] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.allowed = allowed  # S40: categorías que el usuario quiere recibir (None = todas)
        self.config = config
        self.config_source = config_source  # relee el tema en cada vuelta (puesto desde la app sin reiniciar)
        self.health = health  # estado del motor e IB Gateway (lo pone la app al crear bot_local)
        self.clock = clock or (lambda: datetime.now(UTC))
        self._alerted: dict[str, bool] = {}
        self._was_enabled = config.enabled
        self.entries = entries
        self.cursor_path = cursor_path
        self.send = send or send_ntfy
        self.last_error: str | None = None
        self._paused_until: datetime | None = None  # tras un 429 de ntfy no se insiste hasta esta hora
        self._last_beat: datetime | None = None
        # Bloqueos guardados para el próximo resumen y hora del último aviso de bloqueos (se guardan en el cursor).
        self._blocks: list[Message] = []
        self._blocks_sent_at: datetime | None = None
        # Lo mismo para los fallos al bajar datos.
        self._data: list[Message] = []
        self._data_sent_at: datetime | None = None
        self._told: dict[str, datetime] = {}  # texto de cada nota que se repite → cuándo salió por última vez

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(read_text(self.cursor_path))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _seen(self) -> set[str]:
        return set(self._load().get("enviados", []))

    def _held(self, field: str = "pendientes") -> list[Message]:
        """Avisos guardados durante el silencio, o bloqueos para el próximo resumen (sobreviven a un reinicio)."""
        out: list[Message] = []
        for m in self._load().get(field, []):
            try:
                out.append(
                    Message(
                        str(m["key"]),
                        str(m["title"]),
                        str(m["body"]),
                        str(m["priority"]),
                        str(m["tags"]),
                        str(m.get("at") or ""),
                    )
                )
            except (KeyError, TypeError):
                continue
        return out

    def _save(self, seen: Collection[str], held: Sequence[Message] = ()) -> None:
        """Guarda lo ya enviado y lo pendiente. ``seen`` llega ya recortado a lo que aún puede volver a salir.

        Antes se guardaban las 2.000 últimas claves en orden alfabético: con muchas notas («note:...»), las de
        operaciones y bloqueos («block:», «fill:») se perdían siempre y se volvían a mandar cada 30 s hasta gastar el
        cupo diario de ntfy.sh (250 avisos), y entonces ya no salía ningún aviso, tampoco los de salud.
        """

        def rows(messages: Sequence[Message]) -> list[dict[str, str]]:
            return [
                {"key": m.key, "title": m.title, "body": m.body, "priority": m.priority, "tags": m.tags, "at": m.at}
                for m in messages
            ]

        data: dict[str, Any] = {"enviados": sorted(seen), "pendientes": rows(held)[-200:]}
        if self._blocks:
            data["bloqueos"] = rows(self._blocks)[-500:]
        if self._blocks_sent_at is not None:
            data["bloqueos_enviado"] = self._blocks_sent_at.isoformat()
        if self._data:
            data["fallos_datos"] = rows(self._data)[-500:]
        if self._data_sent_at is not None:
            data["fallos_datos_enviado"] = self._data_sent_at.isoformat()
        write_text(self.cursor_path, json.dumps(data))

    def prime(self) -> None:
        """Marca como vistos los avisos que ya había: al encenderlo no llega el historial entero."""
        if not self.cursor_path.exists():
            every = messages_from_entries(self.entries())
            horizon = _horizon(every)
            self._save({m.key for m in every if _in_window(m, horizon)})

    def _without_repeats(self, messages: Iterable[Message], now: datetime) -> list[Message]:
        """Quita las :data:`REPEATED_NOTES` iguales a otra de esta vuelta o de los últimos :data:`REPEAT_MINUTES`."""
        self._told = {text: at for text, at in self._told.items() if now - at < timedelta(minutes=REPEAT_MINUTES)}
        told = set(self._told)
        out = []
        for m in messages:
            if _repeated(m):
                if m.body in told:
                    continue
                told.add(m.body)
            out.append(m)
        return out

    def _remember(self, messages: Iterable[Message], now: datetime) -> None:
        self._told.update({m.body: now for m in messages if _repeated(m)})

    def _refresh_config(self) -> None:
        if self.config_source is None:
            return
        try:
            self.config = self.config_source()
        except Exception as exc:  # tema mal escrito o llavero sin responder: se sigue con el anterior
            self.last_error = f"{type(exc).__name__}: {exc}"

    def beat(self) -> bool:
        """Renueva el latido si toca. ``True`` si se mandó. Nunca lanza: si falla, se reintenta en la próxima vuelta."""
        now = self.clock()
        if not self.config.enabled or (self._paused_until is not None and now < self._paused_until):
            return False
        if self._last_beat is not None and now - self._last_beat < timedelta(minutes=HEARTBEAT_MINUTES):
            return False
        try:
            if self.allowed is not None and TAG_CATEGORY["rotating_light"] not in self.allowed():
                return False  # S40: no quiere avisos de errores
            if self.health is None or not self.health():
                return False  # no es el ordenador del bot: con el mismo tema, taparía que el otro se ha apagado
            self.send(self.config, heartbeat_message(self.config, now))
        except Exception as exc:
            self.last_error = f"latido: {type(exc).__name__}: {exc}"
            if _rate_limited(exc):
                self._paused_until = now + timedelta(minutes=RATE_LIMIT_PAUSE_MINUTES)
            return False
        self._last_beat = now
        return True

    def run_once(self) -> int:
        """Manda lo nuevo y devuelve cuántos avisos salieron. Nunca lanza.

        Cada aviso se apunta como enviado en cuanto sale: si ntfy falla a mitad de vuelta, la siguiente sigue por el
        primero que no salió y no repite los demás. Si ntfy responde 429 (cupo agotado), se para
        :data:`RATE_LIMIT_PAUSE_MINUTES` minutos. Un aviso que ntfy rechaza para siempre (otro 4xx) se salta.
        """
        self._refresh_config()
        if not self.config.enabled:
            self._was_enabled = False
            return 0
        now = self.clock()
        if self._paused_until is not None and now < self._paused_until:
            return 0
        sent = 0
        skipped: str | None = None
        try:
            seen = self._seen()
            every = messages_from_entries(self.entries())
            horizon = _horizon(every)
            self._blocks = [m for m in self._held("bloqueos") if m.at and _in_window(m, horizon)]
            self._blocks_sent_at = _parse_at(str(self._load().get("bloqueos_enviado") or ""))
            self._data = [m for m in self._held("fallos_datos") if m.at and _in_window(m, horizon)]
            self._data_sent_at = _parse_at(str(self._load().get("fallos_datos_enviado") or ""))
            recent = [m for m in every if _in_window(m, horizon)]
            if not self._was_enabled:  # recién encendido: el diario anterior no se manda, la salud sí
                seen.update(m.key for m in recent)
                self._was_enabled = True
            journal = [m for m in recent if m.key not in seen]
            status = self.health() if self.health is not None else {}
            health_now = health_messages(status, now, self._alerted)
            alerts = [m for m in health_now if m.key not in seen]
            # solo se recuerdan las claves que aún pueden volver a salir (diario reciente y salud de ahora)
            live = {m.key for m in recent} | {m.key for m in health_now}
            all_new = journal + alerts
            ok = None if self.allowed is None else set(self.allowed())
            wanted = [m for m in journal if ok is None or TAG_CATEGORY.get(m.tags, "") in ("", *ok)]
            wanted = self._without_repeats(wanted, now)
            urgent = [m for m in alerts if ok is None or TAG_CATEGORY.get(m.tags, "") in ("", *ok)]
            urgent += [m for m in wanted if m.key.startswith(REPORT_KEY)]
            wanted = [m for m in wanted if not m.key.startswith(REPORT_KEY)]
            # lo guardado en clase sin hora (versiones viejas) o de hace más de un día ya no se manda
            held = [m for m in self._held() if m.at and _in_window(m, horizon)]
            if self.config.is_quiet(now):  # horas de clase: se guarda todo y se manda al terminar
                seen.update(m.key for m in all_new)
                self._save(seen & live, [*held, *urgent, *wanted])
                self._remember(wanted, now)
                self.last_error = None
                return 0

            def deliver(message: Message, keys: Iterable[str], still_held: Sequence[Message] = ()) -> None:
                nonlocal sent, skipped
                try:
                    self.send(self.config, message)
                    sent += 1
                except Exception as exc:
                    if not _rejected_for_good(exc):
                        raise
                    skipped = f"aviso rechazado por ntfy y saltado: {type(exc).__name__}: {exc}"
                seen.update(keys)
                self._save(seen & live, still_held)  # apuntado al momento: un fallo después no lo repite
                self._remember((message,), now)

            # Bloqueos: se apartan (vistos ya) y salen juntos, como mucho uno cada BLOCK_SUMMARY_MINUTES minutos.
            blocks = [m for m in wanted if m.key.startswith(BLOCK_KEY)]
            wanted = [m for m in wanted if not m.key.startswith(BLOCK_KEY)]
            seen.update(m.key for m in blocks)
            self._blocks = [*self._blocks, *blocks]
            # Fallos al bajar datos: igual, en un solo aviso aunque cada uno sea de un valor distinto.
            failures = [m for m in wanted if _is_data(m)]
            wanted = [m for m in wanted if not _is_data(m)]
            seen.update(m.key for m in failures)
            self._remember(failures, now)
            self._data = [*self._data, *failures]
            if held:
                held_failures = [m for m in held if _is_data(m)]
                together = [data_summary(held_failures)] if held_failures else []
                deliver(held_summary([*(m for m in held if not _is_data(m)), *together]), ())
            for m in urgent:  # la salud y el resumen del día van siempre sueltos: nunca se esconden en un resumen
                deliver(m, (m.key,))
            last = self._blocks_sent_at
            if self._blocks and (last is None or now - last >= timedelta(minutes=BLOCK_SUMMARY_MINUTES)):
                summary = blocks_summary(self._blocks)
                self._blocks, self._blocks_sent_at = [], now
                deliver(summary, ())
            last = self._data_sent_at
            if self._data and (last is None or now - last >= timedelta(minutes=DATA_SUMMARY_MINUTES)):
                summary = data_summary(self._data)
                self._data, self._data_sent_at = [], now
                deliver(summary, ())
            if len(wanted) > MAX_PER_ROUND:
                summary = Message(
                    "resumen",
                    "AI Trader: avisos acumulados",
                    f"{len(wanted)} avisos nuevos ({sum(m.title.startswith('Operación') for m in wanted)} "
                    "operaciones). Detalle en el Diario de la app.",
                    "default",
                    "bell",
                )
                deliver(summary, [m.key for m in wanted])
            else:
                for m in wanted:
                    deliver(m, (m.key,))
            seen.update(m.key for m in all_new)
            self._save(seen & live)
            self.last_error = skipped
            return sent
        except Exception as exc:  # red caída, ntfy no responde...: se reintenta en la siguiente vuelta
            self.last_error = f"{type(exc).__name__}: {exc}"
            if _rate_limited(exc):
                self._paused_until = now + timedelta(minutes=RATE_LIMIT_PAUSE_MINUTES)
            return sent

    def start(self, every_seconds: float = 30.0) -> threading.Event:
        """Bucle en segundo plano (hilo daemon). Devuelve el evento que lo para."""
        stop = threading.Event()
        self.prime()

        def loop() -> None:
            while not stop.wait(every_seconds):
                self.run_once()
                self.beat()

        threading.Thread(target=loop, name="notificaciones", daemon=True).start()
        return stop


def send_ntfy(config: NtfyConfig, message: Message) -> None:
    # Las cabeceras HTTP solo admiten latin-1: el título va en UTF-8 codificado (RFC 2047), que ntfy entiende.
    title = "=?UTF-8?B?" + base64.b64encode(config.name.encode()).decode() + "?="
    body = f"{message.title}\n{message.body}"
    headers = {"Title": title, "Priority": message.priority}
    if message.tags:
        headers["Tags"] = message.tags
    if message.deliver_at is not None:
        headers["Delay"] = str(int(message.deliver_at.timestamp()))
    if config.token:
        headers["Authorization"] = f"Bearer {config.token}"
    url = f"{config.server}/{config.topic}" + (f"/{message.sequence}" if message.sequence else "")
    req = urllib.request.Request(url, data=body.encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=10):  # noqa: S310 - servidor https de la configuración
        pass


def add_routes(app: FastAPI, deps: Sequence[Any], notifier: Notifier) -> None:
    """``GET /notificaciones`` (estado) y ``POST /notificaciones/prueba`` (manda un aviso de prueba)."""
    guard = list(deps)

    @app.get("/notificaciones", dependencies=guard)
    def estado() -> dict[str, Any]:
        cfg = notifier.config
        return {
            "movil": cfg.enabled,
            "servidor": cfg.server if cfg.enabled else None,
            "tema": cfg.topic if cfg.enabled else None,
            "ultimo_error": notifier.last_error,
            "ayuda": None
            if cfg.enabled
            else "Para recibir avisos en el móvil: instala la app ntfy, pon NTFY_TEMA en el .env del servidor "
            "(un nombre largo y secreto) y suscríbete a ese tema en el móvil.",
        }

    @app.post("/notificaciones/prueba", dependencies=guard)
    def prueba() -> dict[str, Any]:
        if not notifier.config.enabled:
            raise HTTPException(409, "Las notificaciones al móvil están apagadas (falta NTFY_TEMA en el .env).")
        try:
            notifier.send(notifier.config, Message("prueba", "AI Trader: prueba", "Si ves esto, los avisos llegan."))
        except Exception as exc:
            raise HTTPException(502, f"ntfy no aceptó el aviso: {type(exc).__name__}") from exc
        return {"enviado": True}
