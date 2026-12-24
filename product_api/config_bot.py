"""Configuración del bot desde la app (S40): leer y cambiar ajustes sin tocar archivos.

Todo es NUEVO y aditivo: el ``.env`` y los ``config/*.yaml`` de siempre siguen funcionando igual.

- **Lista blanca.** Solo se pueden cambiar los campos de :data:`CAMPOS` (interruptores y números con rango). Nada
  más: ni rutas, ni costes, ni secretos. Los secretos (claves, contraseña, token, tema de avisos) NUNCA van a un
  YAML: se guardan en el llavero con los endpoints de S26 (``/conexiones/secretos``).
- **Copias locales.** El bot lee ``config/<nombre>.yaml`` si existe y, si no, el ``.example``. Al guardar el primer
  cambio de un archivo se crea la copia local desde el ``.example`` (con sus comentarios) en la carpeta de datos
  (``AI_TRADER_HOME`` o el repositorio) y se edita solo la línea del valor.
- **Validación antes de guardar** con los cargadores reales (``RiskLimits.from_dict``, ``params_from_dict``,
  ``ScannerConfig.from_dict``, ``LiveAnalysisConfig``, ``build_universe``...). Si algo no cuadra, no se escribe nada
  (ni de los demás archivos del mismo cambio).
- **Copia de seguridad** del archivo anterior en ``config/copias/`` y **registro**: cada cambio queda en
  ``config_bot_cambios.jsonl`` (quién, cuándo, antes y después) y, con el modo equipo, en la actividad.
- Los cambios de riesgo exigen confirmación explícita. El motor lee la configuración al arrancar: hay que reiniciarlo
  (si existe un gestor que lo reinicie, se le pasa en ``restart_engine``).
- Estrategias: solo se encienden o apagan las aprobadas por la validación (veto en ``strategies_approved.json``);
  las tres ★ votan siempre.
- Avisos: qué categorías llegan al móvil (``avisos_prefs.json``); el tema de ntfy es secreto (llavero).
"""

from __future__ import annotations

import contextlib
import copy
import json
import math
import re
import shutil
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from core.config import _reject_non_finite, load_config
from core.files import append_lines, read_lines, read_text, write_text

KEEP_BACKUPS = 20
AVISO_CATEGORIAS: dict[str, str] = {
    "operaciones": "Cada compra o venta que hace el bot",
    "bloqueos": "Cuando el control de riesgo bloquea una entrada",
    "errores": "Fallos y paradas del motor (conexión, kill-switch...)",
}
SECCIONES: dict[str, tuple[str, str]] = {
    "mercado": ("Mercado y escáner", "Qué activos mira el bot cada día."),
    "analisis": ("Análisis en directo", "Vigilar el mercado entre vela y vela y avisar de saltos y noticias."),
    "riesgo": (
        "Riesgo",
        "Los límites que mandan sobre todo lo demás: ninguna orden llega al broker sin pasar por ellos. "
        "Cámbialos con calma; el cambio se aplica también si hay dinero real configurado.",
    ),
}


class ConfigBotError(Exception):
    """Dato no válido (la ruta lo convierte en un 422 con este mensaje en español)."""


class ConfirmacionNecesariaError(ConfigBotError):
    """El cambio toca el riesgo y falta confirmarlo (la ruta responde 409 con la lista)."""

    def __init__(self, cambios: list[dict[str, Any]]) -> None:
        super().__init__("Estos cambios tocan los límites de riesgo: confirma que quieres aplicarlos.")
        self.cambios = cambios


@dataclass(frozen=True, slots=True)
class Campo:
    id: str
    archivo: str
    ruta: tuple[str, ...]
    tipo: str  # bool | int | float | pct (fracción que la app enseña en %)
    seccion: str
    etiqueta: str
    ayuda: str
    minimo: float | None = None
    maximo: float | None = None
    riesgo: bool = False


def _c(
    archivo: str,
    ruta: str,
    tipo: str,
    seccion: str,
    etiqueta: str,
    ayuda: str,
    minimo: float | None = None,
    maximo: float | None = None,
    riesgo: bool = False,
) -> Campo:
    return Campo(
        f"{archivo}.{ruta}", archivo, tuple(ruta.split(".")), tipo, seccion, etiqueta, ayuda, minimo, maximo, riesgo
    )


CAMPOS: tuple[Campo, ...] = (
    # --- Mercado y escáner ---
    _c(
        "scanner",
        "enabled",
        "bool",
        "mercado",
        "Escáner del día",
        "El bot elige cada día los activos más interesantes. Apagado, trabaja con la lista fija.",
    ),
    _c(
        "scanner",
        "max_picks",
        "int",
        "mercado",
        "Número de activos de la lista del día",
        "Cuántos activos sigue a la vez. Más activos = más líneas de datos de IBKR (el tope gratis es 100).",
        5,
        90,
    ),
    _c(
        "scanner",
        "rotation.enabled",
        "bool",
        "mercado",
        "Renovar la lista durante el día",
        "Cada pocas horas cambia los activos que se han quedado quietos por otros con más movimiento.",
    ),
    _c(
        "multiasset",
        "groups.europe_stocks.enabled",
        "bool",
        "mercado",
        "Incluir acciones europeas",
        "Aún no está conectado al motor: encenderlo no cambia nada. Servirá para vigilar también Santander, Inditex, "
        "SAP, LVMH, Shell... (bolsas de Madrid, Fráncfort, París, Milán y Londres).",
    ),
    # --- Análisis en directo ---
    _c(
        "live",
        "live_analysis.enabled",
        "bool",
        "analisis",
        "Vigilar precios en directo",
        "Mira los precios cada pocos segundos y avisa de saltos bruscos y volumen anormal.",
    ),
    _c(
        "live",
        "live_analysis.poll_seconds",
        "int",
        "analisis",
        "Cada cuántos segundos mirar",
        "Frecuencia con la que se miran los precios en directo. Con Yahoo (gratis), como mucho una vez por minuto.",
        5,
        600,
    ),
    _c(
        "live",
        "live_analysis.jump_pct",
        "pct",
        "analisis",
        "Salto de precio que cuenta como brusco",
        "Si un activo se mueve este porcentaje en pocos minutos, el bot lo analiza.",
        0.002,
        0.1,
    ),
    _c(
        "live",
        "live_analysis.volume_factor",
        "float",
        "analisis",
        "Volumen anormal (veces lo normal)",
        "Si se negocia esta cantidad de veces más que en la última hora, el bot lo analiza.",
        1.5,
        20,
    ),
    _c(
        "live",
        "live_pro.calendar",
        "bool",
        "analisis",
        "Tener en cuenta el calendario económico",
        "Evita abrir operaciones justo antes de datos importantes (tipos, empleo, inflación).",
    ),
    _c(
        "live",
        "live_pro.news",
        "bool",
        "analisis",
        "Reaccionar a noticias importantes",
        "Solo funciona con «Vigilar precios en directo» encendido.",
    ),
    _c(
        "live",
        "live_pro.briefings",
        "bool",
        "analisis",
        "Informes en lenguaje llano",
        "El bot explica con palabras sencillas por qué se ha movido un activo (los escribe Claude; nunca da órdenes).",
    ),
    _c(
        "live",
        "realtime.enabled",
        "bool",
        "analisis",
        "Motor en tiempo real",
        "Sigue los activos del escáner en tiempo real en vez de solo cada hora. Necesita el escáner encendido.",
    ),
    # --- Riesgo ---
    _c(
        "risk_limits",
        "risk_per_trade",
        "pct",
        "riesgo",
        "Riesgo máximo por operación (tope duro)",
        "Lo máximo que se acepta perder en una operación si salta el stop, sobre el capital asignado. "
        "El control de riesgo recorta cualquier orden que lo pase.",
        0.001,
        0.05,
        True,
    ),
    _c(
        "portfolio",
        "base_risk",
        "pct",
        "riesgo",
        "Riesgo normal por operación (el que propone el bot)",
        "Con una señal fuerte, el bot propone arriesgar este porcentaje. No puede pasar del tope duro.",
        0.001,
        0.05,
        True,
    ),
    _c(
        "portfolio",
        "min_probability",
        "pct",
        "riesgo",
        "Confianza mínima para entrar",
        "Si la probabilidad calculada es menor que esto, el bot no abre la operación.",
        0.5,
        0.95,
        True,
    ),
    _c(
        "risk_limits",
        "max_daily_loss",
        "pct",
        "riesgo",
        "Pérdida máxima en un día",
        "Si en un día se pierde esto, no se abren más operaciones hasta el día siguiente.",
        0.005,
        0.2,
        True,
    ),
    _c(
        "risk_limits",
        "max_total_drawdown",
        "pct",
        "riesgo",
        "Pérdida máxima desde el máximo de la cuenta",
        "Si la cuenta cae esto desde su mejor momento: con «Parada automática por pérdida» encendida, el bot se para; "
        "apagada, solo queda como aviso.",
        0.02,
        0.5,
        True,
    ),
    _c(
        "risk_limits",
        "max_trades_per_day",
        "int",
        "riesgo",
        "Techo de operaciones nuevas por día",
        "Número máximo de entradas nuevas al día, decida lo que decida el bot.",
        1,
        20,
        True,
    ),
    _c(
        "risk_limits",
        "allow_short",
        "bool",
        "riesgo",
        "Permitir cortos (apostar a que baja)",
        "Con esto apagado, el bot solo compra. Un corto puede perder más de lo invertido si el precio se dispara.",
        riesgo=True,
    ),
    _c(
        "risk_limits",
        "kill_switch_auto",
        "bool",
        "riesgo",
        "Parada automática por pérdida",
        "Apagado: solo se para a mano con «Parar todo». Encendido: se para solo al llegar a la pérdida máxima.",
        riesgo=True,
    ),
    _c(
        "risk_limits",
        "max_exposure_per_asset",
        "pct",
        "riesgo",
        "Máximo en un solo activo",
        "Valor de una posición dividido entre el capital asignado.",
        0.02,
        1.0,
        True,
    ),
    _c(
        "risk_limits",
        "max_gross_exposure",
        "float",
        "riesgo",
        "Exposición total máxima (1 = todo el capital; hasta 2 con margen)",
        "Suma de todas las posiciones dividida entre el capital asignado. Más de 1 usa el margen de la cuenta "
        "(nunca más de 2 veces la equity); el riesgo por operación no cambia.",
        0.1,
        2.0,
        True,
    ),
    _c(
        "risk_limits",
        "max_exposure_by_class.stock",
        "pct",
        "riesgo",
        "Máximo en cada acción",
        "Tope por activo para las acciones. Si se rellena, manda sobre «Máximo en un solo activo».",
        0.02,
        1.0,
        True,
    ),
    _c(
        "risk_limits",
        "max_exposure_by_class.etf",
        "pct",
        "riesgo",
        "Máximo en cada ETF",
        "Tope por activo para los ETF (SPY, QQQ, GLD...).",
        0.02,
        1.0,
        True,
    ),
    _c(
        "risk_limits",
        "max_exposure_by_class.index",
        "pct",
        "riesgo",
        "Máximo en cada índice",
        "Tope por activo para los índices.",
        0.02,
        1.0,
        True,
    ),
)
POR_ID: dict[str, Campo] = {c.id: c for c in CAMPOS}
ARCHIVOS: frozenset[str] = frozenset(c.archivo for c in CAMPOS)


# --- YAML: leer, validar y editar sin perder los comentarios -----------------------------------------------------


def _get(data: Mapping[str, Any], ruta: tuple[str, ...]) -> Any:
    cur: Any = data
    for k in ruta:
        if not isinstance(cur, Mapping) or k not in cur:
            return None
        cur = cur[k]
    return cur


def _set(data: dict[str, Any], ruta: tuple[str, ...], value: Any) -> None:
    cur = data
    for k in ruta[:-1]:
        nxt = cur.get(k)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[k] = nxt
        cur = nxt
    cur[ruta[-1]] = value


_KEY = re.compile(r"^(\s*)([A-Za-z0-9_\-]+)\s*:(.*)$")
_SCALAR = re.compile(r"^(\s*)([^\s#{\[|>&*!'\"][^\s]*)(\s*)(#.*)?$")


def _yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return repr(value)


def _edit_line(text: str, ruta: tuple[str, ...], value: Any) -> str | None:
    """Cambia en ``text`` el valor simple de ``ruta`` conservando el comentario de la línea. ``None`` si no se puede."""
    lines = text.split("\n")
    stack: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _KEY.match(line)
        if m is None:
            continue
        indent = len(m.group(1))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, m.group(2)))
        if tuple(k for _, k in stack) != ruta:
            continue
        rest = m.group(3)
        sc = _SCALAR.match(rest)
        if sc is None:
            return None  # vacío (sección), mapa en línea, texto entre comillas...: se usa el volcado completo
        lead, old, gap, comment = sc.group(1), sc.group(2), sc.group(3), sc.group(4)
        new = _yaml_scalar(value)
        tail = ""
        if comment:
            tail = " " * max(1, len(old) + len(gap) - len(new)) + comment
        lines[i] = f"{m.group(1)}{m.group(2)}:{lead}{new}{tail}"
        return "\n".join(lines)
    return None


def render(original: str, candidate: dict[str, Any], cambios: Iterable[tuple[tuple[str, ...], Any]]) -> str:
    """Texto del YAML con los cambios. Edita línea a línea (conserva comentarios) y comprueba que el resultado
    se lee igual que ``candidate``; si no, escribe el diccionario completo."""
    text = original
    ok = True
    for ruta, value in cambios:
        new = _edit_line(text, ruta, value)
        if new is None:
            ok = False
            break
        text = new
    if ok:
        try:
            if yaml.safe_load(text) == candidate:
                return text
        except yaml.YAMLError:
            pass
    header = "# Generado por la app (Configuración del bot). Los comentarios están en el archivo .example.yaml.\n"
    dumped: str = yaml.safe_dump(candidate, allow_unicode=True, sort_keys=False, default_flow_style=False)
    return header + dumped


def _validate(name: str, cfgs: Mapping[str, dict[str, Any]], get: Callable[[str], dict[str, Any]]) -> list[str]:
    """Valida con los cargadores reales. Devuelve avisos (no bloquean); lanza ``ConfigBotError`` si no vale."""
    warnings: list[str] = []
    try:
        for n, data in cfgs.items():
            _reject_non_finite(data, f"{n}.yaml")
        if name in ("risk_limits", "portfolio"):
            from portfolio.params import params_from_dict
            from risk.limits import RiskLimits

            risk = cfgs.get("risk_limits") or get("risk_limits")
            RiskLimits.from_dict(risk)
            session = get("data").get("session_close")
            trades = risk.get("max_trades_per_day")
            params_from_dict(
                cfgs.get("portfolio") or get("portfolio"),
                max_exposure=float(risk["max_exposure_per_asset"]),
                max_risk_per_trade=float(risk["risk_per_trade"]),
                hard_max_trades=None if trades is None else int(trades),
                session_close=session if isinstance(session, dict) else None,
            )
            port = cfgs.get("portfolio") or get("portfolio")
            if float(port["base_risk"]) > float(risk["risk_per_trade"]):
                warnings.append(
                    "El riesgo normal por operación es mayor que el tope duro: el control de riesgo lo recortará."
                )
            if float(risk["risk_per_trade"]) > float(risk["max_daily_loss"]):
                warnings.append(
                    "Una sola operación perdida podría bloquear el resto del día (tope duro > pérdida diaria)."
                )
        elif name == "scanner":
            from scanner.model import ScannerConfig

            ScannerConfig.from_dict(cfgs["scanner"])
        elif name == "live":
            from engine.live_analysis import LiveAnalysisConfig
            from engine.live_pro import LiveProConfig
            from engine.realtime import RealtimeConfig

            live = cfgs["live"]
            LiveAnalysisConfig.from_dict(live.get("live_analysis"))
            pro = LiveProConfig.from_dict(live.get("live_pro"))
            if pro.news and not bool((live.get("live_analysis") or {}).get("enabled", False)):
                warnings.append("«Reaccionar a noticias» no hace nada si «Vigilar precios en directo» está apagado.")
            RealtimeConfig.from_dict(live.get("realtime"))
        elif name == "multiasset":
            from scanner.multiasset import build_universe

            costs = (get("risk_limits").get("costs", {}) or {}).get("exchanges", {}) or {}
            build_universe(
                cfgs["multiasset"],
                sessions=get("data").get("session_close", {}) or {},
                cost_exchanges=costs,
                approved=frozenset(),
            )
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        raise ConfigBotError(f"config/{name}.yaml no quedaría válido: {exc}") from exc
    return warnings


def coerce(campo: Campo, value: Any) -> Any:
    """Convierte y comprueba un valor recibido. Lanza ``ConfigBotError`` con el motivo en castellano."""
    if campo.tipo == "bool":
        if not isinstance(value, bool):
            raise ConfigBotError(f"«{campo.etiqueta}»: debe ser sí o no.")
        return value
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ConfigBotError(f"«{campo.etiqueta}»: debe ser un número.")
    if campo.tipo == "int":
        if float(value) != int(value):
            raise ConfigBotError(f"«{campo.etiqueta}»: debe ser un número entero.")
        value = int(value)
    else:
        value = round(float(value), 6)
    lo, hi = campo.minimo, campo.maximo
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        unidad = 100 if campo.tipo == "pct" else 1
        suf = " %" if campo.tipo == "pct" else ""
        raise ConfigBotError(
            f"«{campo.etiqueta}»: debe estar entre {(lo or 0) * unidad:g}{suf} y {(hi or 0) * unidad:g}{suf}."
        )
    return value


# --- servicio ------------------------------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


class ConfigBotService:
    def __init__(
        self,
        home: Path,
        *,
        config_dir: Path | None = None,
        approvals_path: Path | None = None,
        veto_hours: float = 24.0,
        restart_engine: Callable[[], bool] | None = None,
        now: Callable[[], datetime] = _now,
    ) -> None:
        self.home = home
        self.config_dir = config_dir if config_dir is not None else home / "config"
        self.approvals_path = (
            approvals_path if approvals_path is not None else home / "engine_state" / "strategies_approved.json"
        )
        self.veto_hours = veto_hours
        self.restart_engine = restart_engine  # S39 (gestor del motor): se rellena si existe
        # Desde cuándo corre el motor que lleva la app (None = no lo lleva ella): ya ha leído los cambios de antes.
        self.engine_since: Callable[[], datetime | None] | None = None
        self._now = now
        self.started = now()
        self._restarted: datetime | None = None

    # --- lectura -----------------------------------------------------------------------------------------------

    def _load(self, name: str) -> dict[str, Any]:
        try:
            return load_config(name, self.config_dir)
        except FileNotFoundError as exc:
            raise ConfigBotError(f"Falta config/{name}.example.yaml en la carpeta de datos.") from exc
        except (OSError, ValueError, yaml.YAMLError) as exc:
            raise ConfigBotError(
                f"No se puede leer config/{name}.yaml: {exc}. Hay copias anteriores en config/copias."
            ) from exc

    def _default(self, name: str) -> dict[str, Any]:
        path = self.config_dir / f"{name}.example.yaml"
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            return {}
        return data if isinstance(data, dict) else {}

    def _local(self, name: str) -> Path:
        return self.config_dir / f"{name}.yaml"

    def snapshot(self) -> dict[str, Any]:
        cache: dict[str, dict[str, Any]] = {}
        secciones: list[dict[str, Any]] = []
        for sid, (titulo, ayuda) in SECCIONES.items():
            campos = []
            for c in (x for x in CAMPOS if x.seccion == sid):
                if c.archivo not in cache:
                    try:
                        cache[c.archivo] = self._load(c.archivo)
                    except ConfigBotError:
                        cache[c.archivo] = {}
                actual = _get(cache[c.archivo], c.ruta)
                defecto = _get(self._default(c.archivo), c.ruta)
                campos.append(
                    {
                        "id": c.id,
                        "archivo": c.archivo,
                        "tipo": c.tipo,
                        "etiqueta": c.etiqueta,
                        "ayuda": c.ayuda,
                        "valor": actual,
                        "defecto": defecto,
                        "minimo": c.minimo,
                        "maximo": c.maximo,
                        "riesgo": c.riesgo,
                        "copia_local": self._local(c.archivo).exists(),
                    }
                )
            secciones.append({"id": sid, "titulo": titulo, "ayuda": ayuda, "campos": campos})
        return {
            "secciones": secciones,
            "estrategias": self.estrategias(),
            "avisos": {
                "recibir": self.avisos_prefs(),
                "categorias": [{"id": k, "texto": v} for k, v in AVISO_CATEGORIAS.items()],
            },
            "dinero_real_configurado": (self.config_dir / "real.yaml").exists(),
            "pendiente_reinicio": self._pending_restart(),
            "puede_reiniciar": self.restart_engine is not None,
        }

    # --- escritura -----------------------------------------------------------------------------------------------

    def guardar(
        self, cambios: Mapping[str, Any], usuario: str = "local", *, confirmar_riesgo: bool = False
    ) -> dict[str, Any]:
        if not cambios:
            raise ConfigBotError("No hay ningún cambio que guardar.")
        valores: dict[str, Any] = {}
        for cid, raw in cambios.items():
            campo = POR_ID.get(cid)
            if campo is None:
                raise ConfigBotError(f"«{cid}» no se puede cambiar desde la app.")
            valores[cid] = coerce(campo, raw)

        actuales = {n: self._load(n) for n in {POR_ID[c].archivo for c in valores}}
        efectivos: list[dict[str, Any]] = []
        for cid, nuevo in valores.items():
            campo = POR_ID[cid]
            antes = _get(actuales[campo.archivo], campo.ruta)
            if antes != nuevo:
                efectivos.append({"campo": cid, "etiqueta": campo.etiqueta, "antes": antes, "despues": nuevo})
        if not efectivos:
            return {"guardados": [], "avisos": [], "reinicio_necesario": False, "mensaje": "No había nada que cambiar."}
        pide = [e for e in efectivos if POR_ID[e["campo"]].riesgo]
        if pide and not confirmar_riesgo:
            raise ConfirmacionNecesariaError(pide)

        por_archivo: dict[str, list[dict[str, Any]]] = {}
        for e in efectivos:
            por_archivo.setdefault(POR_ID[e["campo"]].archivo, []).append(e)
        candidatos: dict[str, dict[str, Any]] = {}
        for nombre, items in por_archivo.items():
            cand = copy.deepcopy(actuales[nombre])
            for e in items:
                _set(cand, POR_ID[e["campo"]].ruta, e["despues"])
            candidatos[nombre] = cand
        avisos: list[str] = []
        cache: dict[str, dict[str, Any]] = {}

        def get(n: str) -> dict[str, Any]:
            if n not in cache:
                cache[n] = self._load(n)
            return cache[n]

        pendientes = list(candidatos)
        if {"risk_limits", "portfolio"} & set(candidatos):
            pendientes = [n for n in pendientes if n not in ("risk_limits", "portfolio")] + ["risk_limits"]
        for nombre in pendientes:
            avisos += _validate(nombre, candidatos, get)

        # todo validado: se escribe (copia de seguridad primero)
        copias: list[str] = []
        for nombre, items in por_archivo.items():
            copias += self._escribir(
                nombre, candidatos[nombre], [(POR_ID[e["campo"]].ruta, e["despues"]) for e in items]
            )
        if (self.config_dir / "real.yaml").exists() and pide:
            avisos.append("Hay dinero real configurado: estos límites también se aplican a él.")
        self._audit(usuario, "config", {"cambios": efectivos, "copias": copias})
        reiniciado = self._reiniciar_si_hay()
        mensaje = (
            "Guardado y motor reiniciado: ya se aplica."
            if reiniciado
            else "Guardado. Reinicia el motor para aplicar los cambios."
        )
        return {
            "guardados": efectivos,
            "avisos": avisos,
            "copias": copias,
            "reinicio_necesario": not reiniciado,
            "reiniciado": reiniciado,
            "mensaje": mensaje,
        }

    def _escribir(
        self, nombre: str, candidato: dict[str, Any], cambios: list[tuple[tuple[str, ...], Any]]
    ) -> list[str]:
        local = self._local(nombre)
        copias: list[str] = []
        self.config_dir.mkdir(parents=True, exist_ok=True)
        if local.exists():
            original = local.read_text(encoding="utf-8")
            copias.append(self._backup(nombre, local))
        else:
            ejemplo = self.config_dir / f"{nombre}.example.yaml"
            original = ejemplo.read_text(encoding="utf-8")
        texto = render(original, candidato, cambios)
        write_text(local, texto)
        return copias

    def _backup(self, nombre: str, local: Path) -> str:
        carpeta = self.config_dir / "copias"
        carpeta.mkdir(parents=True, exist_ok=True)
        destino = carpeta / f"{nombre}.{self._now().strftime('%Y%m%d-%H%M%S-%f')}.yaml"
        shutil.copy2(local, destino)
        viejas = sorted(carpeta.glob(f"{nombre}.*.yaml"))
        for p in viejas[:-KEEP_BACKUPS]:
            with contextlib.suppress(OSError):  # abierta en otro programa: ya se borrará en el siguiente cambio
                p.unlink(missing_ok=True)
        return (
            str(destino.relative_to(self.config_dir.parent))
            if self.config_dir.parent in destino.parents
            else str(destino)
        )

    # --- registro ------------------------------------------------------------------------------------------------

    @property
    def audit_path(self) -> Path:
        return self.home / "config_bot_cambios.jsonl"

    def _audit(self, usuario: str, accion: str, detalle: Mapping[str, Any]) -> None:
        row = {"at": self._now().isoformat(), "usuario": usuario, "accion": accion, "detalle": dict(detalle)}
        try:
            append_lines(self.audit_path, [json.dumps(row, ensure_ascii=False)])
        except OSError:
            return

    def historial(self, limite: int = 50) -> list[dict[str, Any]]:
        try:
            lines = read_lines(self.audit_path)
        except OSError:
            return []
        out: list[dict[str, Any]] = []
        for line in reversed(lines):
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
            if len(out) >= limite:
                break
        return out

    def _pending_restart(self) -> bool:
        """¿Hay cambios que el motor aún no ha leído? Los lee al arrancar, lo arranque quien lo arranque."""
        read = [self.started, self._restarted, self.engine_since() if self.engine_since is not None else None]
        return self._last_change() > max(at for at in read if at is not None)

    def _last_change(self) -> datetime:
        """Último cambio que el motor solo lee al arrancar (los avisos al móvil, por ejemplo, no lo necesitan)."""
        for row in self.historial(200):
            try:
                if row["accion"] in ("config", "config_estrategia"):
                    return datetime.fromisoformat(str(row["at"]))
            except (KeyError, TypeError, ValueError):
                continue
        return datetime.min.replace(tzinfo=UTC)

    def _reiniciar_si_hay(self) -> bool:
        if self.restart_engine is None:
            return False
        try:
            done = bool(self.restart_engine())
        except Exception:  # el gestor falla: se avisa de reiniciar a mano, el guardado ya está hecho
            return False
        if done:
            self._restarted = self._now()
        return done

    def reiniciar(self, usuario: str = "local") -> dict[str, Any]:
        if self.restart_engine is None:
            raise ConfigBotError("Este servidor no puede reiniciar el motor solo: reinícialo a mano.")
        ok = self._reiniciar_si_hay()
        self._audit(usuario, "motor_reinicio", {"ok": ok})
        return {"reiniciado": ok, "mensaje": "Motor reiniciado." if ok else "No se pudo reiniciar el motor."}

    # --- estrategias ---------------------------------------------------------------------------------------------

    def estrategias(self) -> list[dict[str, Any]]:
        from engine.strategy_roster import BUILDERS, CORE_IDS, read_approvals

        out: list[dict[str, Any]] = [
            {"id": sid, "fija": True, "activa": True, "estado": "Siempre vota (estrategia base)"} for sid in CORE_IDS
        ]
        try:
            aprobadas = read_approvals(self.approvals_path)
        except (OSError, ValueError):
            aprobadas = {}
        ahora = self._now()
        for sid, entry in sorted(aprobadas.items()):
            if sid not in BUILDERS:
                continue
            vetada = bool(entry.get("vetoed"))
            try:
                desde = datetime.fromisoformat(str(entry["approved_at"])) + timedelta(hours=self.veto_hours)
            except (KeyError, ValueError):
                desde = ahora
            if vetada:
                estado = "Apagada por ti"
            elif ahora >= desde:
                estado = "Aprobada por la validación y votando"
            else:
                estado = f"Aprobada; empieza a votar el {desde.strftime('%d/%m %H:%M')}"
            out.append(
                {
                    "id": sid,
                    "fija": False,
                    "activa": not vetada,
                    "estado": estado,
                    "motivo": str(entry.get("reason", "")),
                }
            )
        return out

    def set_estrategia(self, sid: str, activa: bool, usuario: str = "local") -> dict[str, Any]:
        from engine.strategy_roster import BUILDERS, CORE_IDS, read_approvals

        if sid in CORE_IDS:
            raise ConfigBotError("Las tres estrategias base siempre votan: no se pueden apagar desde aquí.")
        try:
            aprobadas = read_approvals(self.approvals_path)
        except (OSError, ValueError) as exc:
            raise ConfigBotError("No se pudo leer la lista de estrategias aprobadas.") from exc
        if sid not in BUILDERS or sid not in aprobadas:
            raise ConfigBotError("Solo se pueden encender o apagar las estrategias aprobadas por la validación.")
        if bool(aprobadas[sid].get("vetoed")) == (not activa):
            return {"id": sid, "activa": activa, "mensaje": "Ya estaba así."}
        aprobadas[sid]["vetoed"] = not activa
        write_text(self.approvals_path, json.dumps(aprobadas, ensure_ascii=False, indent=2, sort_keys=True))
        self._audit(usuario, "config_estrategia", {"estrategia": sid, "activa": activa})
        reiniciado = self._reiniciar_si_hay()
        return {
            "id": sid,
            "activa": activa,
            "reinicio_necesario": not reiniciado,
            "mensaje": "Hecho. " + ("Ya se aplica." if reiniciado else "Reinicia el motor para aplicarlo."),
        }

    # --- avisos --------------------------------------------------------------------------------------------------

    @property
    def avisos_path(self) -> Path:
        return self.home / "avisos_prefs.json"

    def avisos_prefs(self) -> dict[str, bool]:
        prefs = {k: True for k in AVISO_CATEGORIAS}
        try:
            raw = json.loads(read_text(self.avisos_path))
        except (OSError, ValueError):
            return prefs
        if isinstance(raw, dict):
            prefs.update({k: bool(v) for k, v in raw.items() if k in prefs})
        return prefs

    def avisos_permitidos(self) -> frozenset[str]:
        return frozenset(k for k, v in self.avisos_prefs().items() if v)

    def set_avisos(self, recibir: Mapping[str, bool], usuario: str = "local") -> dict[str, bool]:
        bad = [k for k in recibir if k not in AVISO_CATEGORIAS]
        if bad:
            raise ConfigBotError(f"Tipo de aviso desconocido: {', '.join(bad)}.")
        prefs = self.avisos_prefs()
        prefs.update({k: bool(v) for k, v in recibir.items()})
        write_text(self.avisos_path, json.dumps(prefs, ensure_ascii=False, indent=2))
        self._audit(usuario, "config_avisos", {"recibir": prefs})
        return prefs
