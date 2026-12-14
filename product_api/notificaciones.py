"""Notificaciones en el móvil (bloque S28): operaciones, alertas y errores del motor, aunque la app esté cerrada.

En el ordenador ya avisa la app (``app/src/lib/notify.ts``) mientras está abierta. Para el móvil se usa **ntfy**
(gratis y de código abierto): la API manda cada aviso a un «tema» privado y la app ntfy del móvil lo enseña como
notificación. Se configura en el ``.env`` del servidor:

- ``NTFY_TEMA``: nombre del tema, largo y difícil de adivinar (quien lo sepa puede leer los avisos). Vacío = apagado.
- ``NTFY_SERVIDOR``: por defecto ``https://ntfy.sh``; puede ser uno propio.
- ``NTFY_TOKEN``: opcional, si el servidor ntfy pide usuario.

Qué se avisa (lo que deja el motor en su diario): ejecuciones (operaciones), decisiones bloqueadas por ``risk/``,
kill-switch y avisos del motor que hablan de errores o paradas. Cada aviso se manda una sola vez: el punto por el que
va se guarda en ``engine_state/notificaciones.json``. Los avisos nunca incluyen claves ni tokens; solo símbolo,
cantidad, precio y motivo. Un fallo de red nunca para nada: se reintenta en la siguiente vuelta.
"""

from __future__ import annotations

import base64
import json
import os
import threading
import urllib.request
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException

ERROR_WORDS = ("error", "parado", "detenido", "kill-switch", "no se pudo", "sin conexión", "descuadre", "fallo")
MAX_PER_ROUND = 10  # si se acumulan muchos (p. ej. tras horas apagado), se manda un resumen en vez de cien avisos


@dataclass(frozen=True, slots=True)
class NtfyConfig:
    topic: str = ""
    server: str = "https://ntfy.sh"
    token: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.topic.strip())

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> NtfyConfig:
        topic = env.get("NTFY_TEMA", "").strip()
        if topic and (len(topic) < 12 or not all(c.isalnum() or c in "-_" for c in topic)):
            raise ValueError("NTFY_TEMA: al menos 12 letras, números, - o _ (que no se pueda adivinar)")
        server = (env.get("NTFY_SERVIDOR") or "https://ntfy.sh").strip().rstrip("/")
        if not server.startswith("https://"):
            raise ValueError("NTFY_SERVIDOR debe empezar por https://")
        return cls(topic, server, env.get("NTFY_TOKEN", "").strip())


@dataclass(frozen=True, slots=True)
class Message:
    key: str  # identificador estable para no repetir
    title: str
    body: str
    priority: str = "default"  # ntfy: min, low, default, high, urgent
    tags: str = ""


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
            out.append(
                Message(
                    f"fill:{at}:{symbol}:{qty}",
                    f"Operación: {side} {symbol}",
                    f"{_fmt(abs(qty))} a {_fmt(e.get('price'))} · costes {_fmt(e.get('costs'))}",
                    tags="moneybag",
                )
            )
        elif kind == "decision":
            verdict = e.get("verdict") or {}
            if verdict.get("decision") == "block" and (verdict.get("proposal") or {}).get("direction") != "flat":
                reasons = "; ".join(str(r) for r in verdict.get("reasons") or []) or "sin motivo"
                out.append(Message(f"block:{at}:{symbol}", f"Bloqueada por riesgo: {symbol}", reasons, "low", "shield"))
        elif kind == "note":
            text = str(e.get("mensaje") or "")
            if any(word in text.lower() for word in ERROR_WORDS):
                out.append(Message(f"note:{at}:{text[:40]}", "Aviso del motor", text[:400], "high", "warning"))
    return out


TAG_CATEGORY = {"moneybag": "operaciones", "shield": "bloqueos", "warning": "errores"}  # S40: qué recibir


class Notifier:
    """Manda los avisos nuevos. ``entries`` lee el diario; ``send`` es la llamada a ntfy (falsa en los tests)."""

    def __init__(
        self,
        config: NtfyConfig,
        entries: Callable[[], Sequence[Mapping[str, Any]]],
        cursor_path: Path,
        send: Callable[[NtfyConfig, Message], None] | None = None,
        allowed: Callable[[], Collection[str]] | None = None,
    ) -> None:
        self.allowed = allowed  # S40: categorías que el usuario quiere recibir (None = todas)
        self.config = config
        self.entries = entries
        self.cursor_path = cursor_path
        self.send = send or send_ntfy
        self.last_error: str | None = None

    def _seen(self) -> set[str]:
        try:
            data = json.loads(self.cursor_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        return set(data.get("enviados", [])) if isinstance(data, dict) else set()

    def _save(self, seen: set[str]) -> None:
        self.cursor_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.cursor_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"enviados": sorted(seen)[-2000:]}), encoding="utf-8")
        os.replace(tmp, self.cursor_path)

    def prime(self) -> None:
        """Marca como vistos los avisos que ya había: al encenderlo no llega el historial entero."""
        if not self.cursor_path.exists():
            self._save({m.key for m in messages_from_entries(self.entries())})

    def run_once(self) -> int:
        """Manda lo nuevo y devuelve cuántos avisos salieron. Nunca lanza."""
        if not self.config.enabled:
            return 0
        try:
            seen = self._seen()
            all_new = [m for m in messages_from_entries(self.entries()) if m.key not in seen]
            ok = None if self.allowed is None else set(self.allowed())
            new = [m for m in all_new if ok is None or TAG_CATEGORY.get(m.tags, "") in ("", *ok)]
            if len(new) > MAX_PER_ROUND:
                summary = Message(
                    "resumen",
                    "AI Trader: avisos acumulados",
                    f"{len(new)} avisos nuevos ({sum(m.title.startswith('Operación') for m in new)} operaciones). "
                    "Detalle en el Diario de la app.",
                    "default",
                    "bell",
                )
                self.send(self.config, summary)
            else:
                for m in new:
                    self.send(self.config, m)
            seen.update(m.key for m in all_new)
            self._save(seen)
            self.last_error = None
            return len(new) if len(new) <= MAX_PER_ROUND else 1
        except Exception as exc:  # red caída, ntfy no responde...: se reintenta en la siguiente vuelta
            self.last_error = f"{type(exc).__name__}: {exc}"
            return 0

    def start(self, every_seconds: float = 30.0) -> threading.Event:
        """Bucle en segundo plano (hilo daemon). Devuelve el evento que lo para."""
        stop = threading.Event()
        self.prime()

        def loop() -> None:
            while not stop.wait(every_seconds):
                self.run_once()

        threading.Thread(target=loop, name="notificaciones", daemon=True).start()
        return stop


def send_ntfy(config: NtfyConfig, message: Message) -> None:
    # Las cabeceras HTTP solo admiten latin-1: el título va en UTF-8 codificado (RFC 2047), que ntfy entiende.
    title = "=?UTF-8?B?" + base64.b64encode(message.title.encode()).decode() + "?="
    headers = {"Title": title, "Priority": message.priority}
    if message.tags:
        headers["Tags"] = message.tags
    if config.token:
        headers["Authorization"] = f"Bearer {config.token}"
    req = urllib.request.Request(
        f"{config.server}/{config.topic}", data=message.body.encode(), headers=headers, method="POST"
    )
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
