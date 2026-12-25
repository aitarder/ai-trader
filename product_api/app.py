"""API local (bloque S6): conecta el motor con la app de escritorio. ``python -m product_api`` (solo 127.0.0.1).

Lee lo que el motor deja en disco (``engine/control.py``: foto de estado; diario JSONL) y le manda órdenes por el
buzón (kill-switch, capital). Nunca toca el broker ni decide nada: el motor sigue funcionando con la app cerrada
(ARQUITECTURA, principio 6). Si se define ``API_TOKEN`` en ``.env``, todas las peticiones deben llevar la cabecera
``Authorization: Bearer <token>``.

Rutas (JSON):

- ``GET /estado``: cuenta (equity, cash, capital asignado, drawdown, P&L del día), kill-switch, modo, último paso.
- ``GET /posiciones``: posiciones abiertas con su stop y órdenes pendientes.
- ``GET /diario?tipo=decision|fill|note|equity&simbolo=SPY&limite=100``: lo más reciente primero; ``tipo`` admite
  varios separados por comas (``tipo=decision,fill,note`` = todo menos la equity).
- ``GET /curva?desde=2026-01-01&puntos=600``: curva de equity y drawdown, de lo más antiguo a lo más reciente,
  reducida a como mucho ``puntos`` (siempre conserva el primero y el último) para dibujarla en la app.
- ``GET /estadisticas?desde=2026-01-01``: aciertos, ganancias y pérdidas, profit factor, drawdown, Sharpe; por
  estrategia, activo, mes y sentido; y las últimas operaciones cerradas (``product_api/stats.py``). Neto de costes.
- ``GET /chat`` (¿está disponible y por qué no?) · ``POST /chat`` ``{"pregunta": "...", "historial": [...]}``:
  pregunta al agente (Claude, con el límite de gasto de ``engine_ai``) sobre el estado y el diario. Solo texto.
- ``GET /activos``: activos con velas en el almacén de ``data/`` (para elegir qué gráfico ver).
- ``GET /velas?simbolo=SPY&limite=1500``: velas con ejecuciones, operaciones (entrada, salida, stop inicial),
  decisiones con los votos de cada estrategia y el stop actual (``product_api/charts.py``).
- ``GET /montecarlo?simulaciones=2000&futuras=100``: abanico de la cuenta remezclando las operaciones cerradas y
  distribución de la caída máxima. ``GET /montecarlo/activo?simbolo=SPY&horizonte=20&stop=0.05``: el Monte Carlo
  del director para ese activo y el abanico de precios.
- ``GET /backtests/guardados``: backtests guardados en ``runs/``. ``/estadisticas``, ``/curva``, ``/velas`` y
  ``/montecarlo`` aceptan ``?run=<carpeta>`` para leer ese backtest en vez del motor en marcha.
- ``GET /analisis/grafico/{instrumento}?marco=1d&pregunta=...&claude=1``: dibujos del botón «Analizar este gráfico»
  (niveles, liquidez, idea con cajas, camino esperado, tipo de mercado y texto; ``product_api/analisis_grafico.py``).
- ``GET /informes`` y ``GET /informes/{nombre}``: informes de validación de ``reports/`` (``tools.validar_todo``).
- Si existe ``app/dist`` (``npm run build``), la app entera se sirve en ``http://127.0.0.1:8765/``: basta un
  navegador, sin instalar la app de escritorio.
- S7e (``product_api/funcional.py``): ``/salud``, ``/exportar/{diario|operaciones|estadisticas}`` (CSV),
  ``/diario/decision``, ``/backtests/comparar``, ``/informe-semanal`` y ``/validacion``; ``/diario`` admite más filtros.
- ``GET /justificaciones?tipo=compra|venta|no_entra&limite=60``: pantalla «Por qué»: cada compra, venta y
  descarte, y cada posición que mantiene, explicados en lenguaje sencillo (``product_api/justificaciones.py``).
- ``GET /aprendizaje`` (resumen), ``/aprendizaje/modelos``, ``/aprendizaje/pruebas``, ``/aprendizaje/propuestas``:
  cómo aprende el bot, solo lectura (``product_api/aprendizaje.py``, bloque S7d).
- ``GET /estrategias``: estrategias con sus parámetros y el peso del ML (S20) si hay modelo aprobado.
- ``POST /backtests`` ``{"desde": "2015-01-01", "hasta": null, "simbolos": null, "capital": null}`` →
  ``GET /backtests/{id}``: lanza ``engine.backtest`` en otro proceso y devuelve su informe al terminar.
- ``GET|PUT /capital`` ``{"valor": 10000}``: capital asignado (se aplica en el motor en segundos).
- ``GET|PUT /modo`` ``{"modo": "simulacion|semiautomatico|automatico"}``: se guarda; hoy el motor solo opera en
  simulación (paper), así que los otros dos se guardan pero aún no se aplican (``aplicado: false``).
- ``POST /kill-switch`` ``{"motivo": "..."}`` · ``POST /kill-switch/desactivar`` ``{"quien": "sebas"}``.
- S30 (``product_api/pantallas.py``): ``/mercado``, ``/escaner``, ``/riesgo`` y ``/paper-real``.
- S28: ``GET /hola`` (pública: solo «soy un AI Trader»), ``GET /tailscale`` (busca el bot en la red privada) y
  ``/notificaciones`` (avisos al móvil con ntfy; ``product_api/red.py`` y ``notificaciones.py``).
- S33 (``product_api/dinero_real.py``): ``/dinero-real``, ``/dinero-real/confirmar`` y ``/dinero-real/apagar``.
- S23 (``product_api/equipo.py``): modo equipo con ``TEAM_USERS`` en ``.env``; ``/equipo/yo``, ``/equipo/conectados``,
  ``/equipo/latido``, ``/equipo/actividad`` y ``/equipo/notas``. ``python -m product_api --host <ip>`` para escuchar
  en otra dirección (exige tokens).
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.config import load_config
from core.contracts import Bar, DecisionRecord, Direction, Fill, Instrument
from core.files import read_text, write_text
from core.paths import REPO_DIR, project_root
from data.config import load_data_config
from engine.control import CommandInbox, read_status
from engine.journal import (
    EquityPoint,
    MemoryJournal,
    Note,
    decision_to_dict,
    fill_to_dict,
    instrument_to_dict,
    parse_dt,
)
from engine.timeframes import AnyFrameBackend
from engine_ai.client import LabConfig, LabUnavailableError
from execution.settings import ROOT, read_dotenv
from portfolio.ml_weights import MLConfig
from product_api import (
    analisis_grafico,
    aprendizaje,
    bot_local_routes,
    competicion,
    conexiones,
    conexiones_routes,
    config_bot,
    config_bot_routes,
    dinero_real,
    equipo,
    equipo_routes,
    funcional,
    funcional_routes,
    justificaciones,
    listo_real,
    noticias,
    notificaciones,
    pantallas,
    red,
    seguridad,
    seguridad_routes,
)
from product_api.charts import asset_monte_carlo, candles, trades_monte_carlo
from product_api.chat import ChatTurn, ClientFactory, _default_factory, ask, availability
from product_api.diario import read_journal
from product_api.stats import agent_stats
from product_api.validacion import ValidationRunner
from product_api.velas import FrameAt, find_instrument, frame_lookup
from risk.limits import load_risk_limits
from validation.metrics import build_trade_book

MODES = ("simulacion", "semiautomatico", "automatico")
APPLIED_MODES = ("simulacion",)  # lo que el motor sabe hacer hoy
# La app de escritorio (Tauri) llama desde su propio origen local: macOS, Windows y ``npm run dev``.
APP_ORIGINS = ("tauri://localhost", "http://tauri.localhost", "http://localhost:1420")
NOTIFIER_DAYS = 7  # de sobra: los avisos solo cuentan el último día del diario (``notificaciones.WINDOW_HOURS``)


@dataclass(frozen=True, slots=True)
class ApiSettings:
    state_dir: Path = Path("engine_state")
    journal_path: Path = Path("engine_state/journal.jsonl")
    runs_dir: Path = Path("runs")
    token: str | None = None
    store_path: Path | None = None  # velas de data/ (None = la de config/data)
    reports_dir: Path = Path("reports")
    model_path: Path | None = None  # S7e: ml_model.json (None = el de config/ml)
    health_inputs: Callable[[], Any] | None = None  # S7e: tests de /salud (None = config real)
    web_dir: Path | None = None  # app ya compilada que se sirve en / (None = no servir)
    ml_config: MLConfig | None = None  # S7d: None = config/ml
    proposals_path: Path | None = None  # S7d: None = el de config/engine_ai
    team_users: tuple[equipo.TeamUser, ...] = ()  # S23: modo equipo (vacío = como siempre)
    team_dir: Path | None = None  # S23b: <AI_TRADER_HOME>/equipo (usuarios e invitaciones creados desde la app)
    ntfy: notificaciones.NtfyConfig = field(default_factory=notificaciones.NtfyConfig)  # S28: avisos al móvil

    @property
    def status_path(self) -> Path:
        return self.state_dir / "status.json"

    @property
    def inbox_path(self) -> Path:
        return self.state_dir / "commands.jsonl"

    @property
    def settings_path(self) -> Path:
        return self.state_dir / "api_settings.json"

    @classmethod
    def load(cls, root: Path = ROOT) -> ApiSettings:
        engine = load_config("engine")
        journal = Path(str(engine.get("journal_path") or "engine_state/journal.jsonl"))
        state = Path(str(engine.get("state_path") or "engine_state/engine_state.json")).parent
        env = _env_with_keychain(root)
        token = env.get("API_TOKEN") or None
        team = equipo.merge_users(
            equipo.parse_team_users(env.get("TEAM_USERS")), equipo.users_from_config(_team_config(), env)
        )
        return cls(
            state_dir=state,
            journal_path=journal,
            token=token,
            team_users=team,
            team_dir=project_root() / "equipo",
            runs_dir=root / "runs",
            reports_dir=root / "reports",
            web_dir=find_web_dir(root),
            ntfy=notificaciones.NtfyConfig.from_env(env),
        )


def find_web_dir(root: Path, bundle: Path = REPO_DIR) -> Path | None:
    """La app compilada (``app/dist``): la de la carpeta de datos o, en la app instalada, la que va dentro del servidor.

    Es lo que abre el móvil por Tailscale (``http://100.x.y.z:8765``)."""
    for base in (root, bundle):
        web = base / "app" / "dist"
        if (web / "index.html").exists():
            return web
    return None


def _env_with_keychain(root: Path = ROOT) -> dict[str, str]:
    """El ``.env``; ``API_TOKEN`` y ``NTFY_TEMA`` también pueden venir del llavero (S40: puestos desde la app)."""
    env = dict(read_dotenv(root / ".env"))
    for name in ("API_TOKEN", "NTFY_TEMA"):
        if not env.get(name):
            stored = conexiones.ConexionesService(project_root()).stored(name)
            if stored:
                env[name] = stored
    return env


def _bot_health(hub: bot_local_routes.BotLocalHub) -> dict[str, dict[str, Any]]:
    """Estado del motor e IB Gateway, solo con «este ordenador es el bot» activo (si no, no hay nada que vigilar)."""
    if not hub.service.config.activo:
        return {}
    out: dict[str, dict[str, Any]] = {"motor": hub.service.motor.status()}
    if hub.gateway.supervisor.running:
        out["gateway"] = hub.gateway.supervisor.status()
    return out


def _ntfy_now() -> notificaciones.NtfyConfig:
    """La configuración de ntfy tal como está ahora (el tema puede ponerse desde la app sin reiniciar)."""
    return notificaciones.NtfyConfig.from_env(_env_with_keychain())


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("ai-trader")
    except PackageNotFoundError:
        return "dev"


def _team_config() -> dict[str, Any]:
    try:
        return load_config("equipo")
    except FileNotFoundError:
        return {}


# --- cuerpos de las peticiones --------------------------------------------------------------------------------


class CapitalIn(BaseModel):
    valor: float = Field(gt=0)


class ModeIn(BaseModel):
    modo: str


class KillIn(BaseModel):
    motivo: str = Field(min_length=1)


class ResumeIn(BaseModel):
    quien: str = Field(min_length=1)


class ChatTurnIn(BaseModel):
    rol: str = Field(pattern="^(usuario|agente)$")
    texto: str = Field(max_length=8000)


class ChatIn(BaseModel):
    pregunta: str = Field(min_length=1, max_length=2000)
    historial: list[ChatTurnIn] = Field(default_factory=list, max_length=40)


class BacktestIn(BaseModel):
    desde: date
    hasta: date | None = None
    simbolos: list[str] | None = None
    capital: float | None = Field(default=None, gt=0)


# --- backtests en segundo plano -------------------------------------------------------------------------------


@dataclass(slots=True)
class BacktestJob:
    id: str
    started_at: datetime
    args: list[str]
    output_dir: Path
    status: str = "en_marcha"  # en_marcha | terminado | error
    report: str = ""
    error: str = ""


Launcher = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def _run_subprocess(args: list[str]) -> subprocess.CompletedProcess[str]:
    from tools.arrancar import utf8_env

    return subprocess.run(
        [sys.executable, "-m", "engine.backtest", *args],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=utf8_env(),
        check=False,
        cwd=ROOT,
    )


@dataclass(slots=True)
class BacktestRunner:
    runs_dir: Path
    launcher: Launcher = _run_subprocess
    jobs: dict[str, BacktestJob] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def start(self, body: BacktestIn, *, wait: bool = False) -> BacktestJob:
        job_id = uuid.uuid4().hex[:12]
        out = self.runs_dir / f"api-{job_id}"
        args = ["--desde", body.desde.isoformat(), "--salida", str(out)]
        if body.hasta:
            args += ["--hasta", body.hasta.isoformat()]
        if body.simbolos:
            args += ["--simbolos", *body.simbolos]
        if body.capital:
            args += ["--capital", f"{body.capital:g}"]
        job = BacktestJob(job_id, datetime.now(UTC), args, out)
        with self._lock:
            if any(j.status == "en_marcha" for j in self.jobs.values()):
                raise HTTPException(409, "ya hay un backtest en marcha")
            self.jobs[job_id] = job
        thread = threading.Thread(target=self._run, args=(job,), daemon=True)
        thread.start()
        if wait:
            thread.join()
        return job

    def _run(self, job: BacktestJob) -> None:
        try:
            done = self.launcher(job.args)
        except Exception as exc:
            job.status, job.error = "error", f"{type(exc).__name__}: {exc}"
            return
        job.report = done.stdout
        if done.returncode == 0:
            job.status = "terminado"
        else:
            job.status, job.error = "error", (done.stderr or "").strip()[-2000:]


def _job_dict(job: BacktestJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "estado": job.status,
        "empezado": job.started_at.isoformat(),
        "argumentos": job.args,
        "carpeta": str(job.output_dir),
        "informe": job.report,
        "error": job.error,
    }


# --- aplicación -----------------------------------------------------------------------------------------------


def from_other_page(origin: str | None, host: str | None) -> bool:
    """Si la petición la ha lanzado una página web ajena abierta en el navegador (lo dice él, en ``Origin``).

    CORS no la para si va sin cuerpo (``/bot-local/motor/parar``): el navegador la manda igual, solo que no enseña la
    respuesta. Sin equipo ni token, cualquier web abierta en el ordenador del bot podía parar el motor. La app del
    móvil sale del propio servidor, así que su página y ``Host`` coinciden.
    """
    if not origin or origin in APP_ORIGINS:
        return False
    return urlsplit(origin).netloc.lower() != (host or "").lower()


def _read_settings(path: Path) -> dict[str, Any]:
    """Ajustes de la app. Sin archivo, o dañado (p. ej. por un apagón), modo simulación: si diera error, la pantalla
    principal no cargaría nunca."""
    try:
        data = json.loads(read_text(path))
    except (OSError, ValueError):
        data = None
    return data if isinstance(data, dict) else {"modo": "simulacion"}


def _write_settings(path: Path, data: Mapping[str, Any]) -> None:
    write_text(path, json.dumps(dict(data), indent=2))


@dataclass(frozen=True, slots=True)
class _Entry:
    """Una entrada del diario sin convertir a JSON todavía."""

    at: datetime
    kind: str
    instrument: Instrument | None
    item: DecisionRecord | Fill | Note | EquityPoint

    def to_dict(self, frame_at: FrameAt) -> dict[str, Any]:
        base: dict[str, Any] = {
            "tipo": self.kind,
            "at": self.at.isoformat(),
            "simbolo": self.instrument.symbol if self.instrument else None,
        }
        if isinstance(self.item, DecisionRecord):
            frame = frame_at(self.item.verdict.proposal.instrument, self.at)
            return base | {"velas": frame} | decision_to_dict(self.item)
        if isinstance(self.item, Fill):
            return base | {"velas": frame_at(self.item.instrument, self.at)} | fill_to_dict(self.item)
        if isinstance(self.item, Note):
            instrument = instrument_to_dict(self.instrument) if self.instrument else None
            return base | {"mensaje": self.item.message, "instrumento": instrument}
        return base | {"equity": self.item.equity, "cash": self.item.cash, "drawdown": self.item.drawdown}


def _journal_rows(
    journal: MemoryJournal, kinds: Collection[str] | None = None, symbol: str | None = None
) -> list[_Entry]:
    """Entradas del diario de esos tipos y ese símbolo, la más nueva primero."""
    rows = [_Entry(d.decided_at, "decision", d.verdict.proposal.instrument, d) for d in journal.decisions]
    rows += [_Entry(f.filled_at, "fill", f.instrument, f) for f in journal.fills]
    rows += [_Entry(n.at, "note", n.instrument, n) for n in journal.notes]
    if kinds is None or "equity" in kinds:
        rows += [_Entry(e.at, "equity", None, e) for e in journal.equity]
    rows = [
        r
        for r in rows
        if (kinds is None or r.kind in kinds)
        and (symbol is None or (r.instrument is not None and r.instrument.symbol == symbol))
    ]
    rows.sort(key=lambda r: r.at, reverse=True)
    return rows


def _journal_entries(
    settings: ApiSettings,
    kinds: Collection[str] | None = None,
    symbol: str | None = None,
    *,
    last_days: int | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    """Entradas del diario listas para el JSON, la más nueva primero; con ``last_days``, solo las de los días
    anteriores a la última."""
    journal = read_journal(settings.journal_path)
    rows = _journal_rows(journal, kinds, symbol)
    if last_days is not None and rows:
        since = rows[0].at - timedelta(days=last_days)
        rows = [r for r in rows if r.at >= since]
    frame_at = frame_lookup(journal)
    return [r.to_dict(frame_at) for r in rows[:limit]]


def _equity_curve(settings: ApiSettings, since: date | None) -> list[dict[str, Any]]:
    points = sorted(read_journal(settings.journal_path).equity, key=lambda e: e.at)
    return [
        {
            "at": e.at.isoformat(),
            "equity": e.equity,
            "cash": e.cash,
            "capital_asignado": e.allocated_capital,
            "drawdown": e.drawdown,
        }
        for e in points
        if since is None or e.at.date() >= since
    ]


def _downsample(rows: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Como mucho ``limit`` puntos repartidos por igual; siempre el primero y el último (la foto actual)."""
    if len(rows) <= limit:
        return rows
    step = (len(rows) - 1) / (limit - 1)
    return [rows[round(i * step)] for i in range(limit)]


def _strategies() -> list[dict[str, Any]]:
    params = load_config("strategies")
    weights: dict[str, float] = {}
    try:
        from engine.ml_train import ml_config
        from portfolio.ml_weights import ModelStore

        cfg = ml_config()
        model = ModelStore.load(cfg.model_path).active if cfg.enabled else None
        weights = dict(model.weights) if model is not None else {}
    except (ImportError, ValueError, OSError):
        weights = {}
    return [
        {"id": sid, "parametros": p, "peso_ml": weights.get(sid)}
        for sid, p in sorted(params.items())
        if isinstance(p, Mapping)
    ]


def _stats(settings: ApiSettings, since: date | None, *, live: bool = True) -> dict[str, Any]:
    journal = read_journal(settings.journal_path)
    frame_at = frame_lookup(journal, infer=live)  # un backtest guardado no usa las velas del bot en vivo
    return agent_stats(journal.decisions, journal.fills, journal.equity, since, frame_at)


def _chat_context(settings: ApiSettings) -> dict[str, Any]:
    """Foto compacta de todo lo que el agente puede consultar para contestar."""
    status = read_status(settings.status_path)
    stats = _stats(settings, None)
    stats["operaciones"] = stats["operaciones"][:25]
    recent = _journal_entries(settings, ("decision", "fill", "note"), limit=30)
    compact: list[dict[str, Any]] = []
    for e in recent:
        if e["tipo"] == "decision":
            v = e["verdict"]
            p = v["proposal"]
            compact.append(
                {
                    "tipo": "decision",
                    "at": e["at"],
                    "simbolo": e["simbolo"],
                    "direccion": p["direction"],
                    "probabilidad": p["probability"],
                    "veredicto_riesgo": v["decision"],
                    "cantidad_aprobada": v["approved_quantity"],
                    "motivos_riesgo": v["reasons"],
                    "motivo": p["reason"],
                    "votos": [
                        {"estrategia": x["strategy_id"], "voto": x["direction"], "motivo": x["reason"]}
                        for x in p["contributing_signals"]
                    ],
                }
            )
        elif e["tipo"] == "fill":
            compact.append({k: e[k] for k in ("tipo", "at", "simbolo", "quantity", "price", "costs")})
        else:
            compact.append({"tipo": "aviso", "at": e["at"], "simbolo": e["simbolo"], "mensaje": e["mensaje"]})
    return {
        "ahora": datetime.now(UTC).isoformat(timespec="minutes"),
        "modo": _read_settings(settings.settings_path).get("modo", "simulacion"),
        "motor": status,
        "estadisticas": stats,
        "diario_reciente": compact,
        "estrategias": _strategies(),
    }


_RUN_NAME = re.compile(r"^[A-Za-z0-9._-]{1,120}$")


def _for_run(settings: ApiSettings, run: str | None) -> ApiSettings:
    """Los mismos ajustes, leyendo el diario de un backtest guardado (``runs/<run>``) si se pide."""
    if run is None:
        return settings
    if not _RUN_NAME.match(run) or run in (".", ".."):
        raise HTTPException(422, "nombre de backtest no válido")
    path = settings.runs_dir / run / "journal.jsonl"
    if not path.exists():
        raise HTTPException(404, "no existe ese backtest")
    return replace(settings, journal_path=path)


def _store(settings: ApiSettings) -> AnyFrameBackend:
    """Velas guardadas por ``data/`` (solo lectura). En los tests, ``store_path`` apunta a una carpeta temporal.

    Sin ``store_path`` propio se usa el almacén del motor (``store_path`` de ``config/live``, S24: velas de 1 h) para
    que los gráficos enseñen las mismas velas sobre las que decide; si no tiene, el de ``config/data``. Con las
    carpetas de 15 y 30 min (#47), las del marco en que opera ahora cada activo.
    """
    return AnyFrameBackend(settings.store_path or _live_store_path() or load_data_config().store_path)


def _live_store_path() -> Path | None:
    try:
        raw = load_config("live").get("store_path")
    except (OSError, ValueError):
        return None
    return Path(str(raw)) if raw else None


def _find_instrument(store: AnyFrameBackend, symbol: str) -> Instrument:
    inst = find_instrument(store, symbol)
    if inst is None:
        raise HTTPException(404, f"no hay velas de {symbol} en el almacén de datos")
    return inst


def _saved_runs(settings: ApiSettings) -> list[dict[str, Any]]:
    if not settings.runs_dir.exists():
        return []
    out = []
    for d in sorted(settings.runs_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        journal = d / "journal.jsonl"
        if d.is_dir() and journal.exists():
            out.append(
                {
                    "nombre": d.name,
                    "fecha": datetime.fromtimestamp(journal.stat().st_mtime, UTC).isoformat(),
                    "tamano": journal.stat().st_size,
                }
            )
    return out[:200]


def create_app(
    settings: ApiSettings | None = None,
    runner: BacktestRunner | None = None,
    *,
    chat_factory: ClientFactory | None = None,
    lab_config: LabConfig | None = None,
    validation_runner: ValidationRunner | None = None,
    conexiones_service: conexiones.ConexionesService | None = None,
    config_bot_service: config_bot.ConfigBotService | None = None,
    bot_local_hub: bot_local_routes.BotLocalHub | None = None,
    noticias_service: noticias.NoticiasService | None = None,
) -> FastAPI:
    own_settings = settings is None  # cargada aquí = la de verdad: el tema de ntfy se relee en cada vuelta
    settings = settings or ApiSettings.load()
    runner = runner or BacktestRunner(settings.runs_dir)
    inbox = CommandInbox(settings.inbox_path)
    app = FastAPI(title="AI Trader · API local", version="1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(APP_ORIGINS),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    team_store = (
        equipo.TeamStore(settings.team_dir, static_users=settings.team_users) if settings.team_dir is not None else None
    )
    team = equipo.TeamService(
        settings.journal_path.parent, enabled=bool(settings.team_users), users=settings.team_users, store=team_store
    )

    # S27: PIN, eventos de seguridad e integridad (carpeta ``seguridad`` junto a ``equipo``)
    security = seguridad.SecurityService(
        (settings.team_dir.parent if settings.team_dir is not None else settings.journal_path.parent) / "seguridad",
        team_log=lambda user, action, detail: team.log(user, action, detail),
    )
    app.state.seguridad = security
    threading.Thread(target=security.integrity, name="integridad", daemon=True).start()

    @app.exception_handler(equipo.TeamProblemError)
    def team_problem(_request: Request, exc: equipo.TeamProblemError) -> JSONResponse:
        return JSONResponse({"detail": exc.detail}, exc.status)  # p. ej. usuarios.json dañado: no entra nadie

    def auth(request: Request) -> None:
        if request.method not in ("GET", "HEAD", "OPTIONS") and from_other_page(
            request.headers.get("origin"), request.headers.get("host")
        ):
            raise HTTPException(403, "esta petición viene de otra página web, no de la app")
        user = equipo.identify_with_store(
            request.headers.get("authorization"), users=settings.team_users, store=team_store, api_token=settings.token
        )
        if user is None:
            raise HTTPException(401, "falta el token de la API")
        request.state.usuario = user
        security.touch(user, request.client.host if request.client else "desconocida")

    def note(request: Request, action: str, detail: Mapping[str, Any] | None = None) -> None:
        """S23: apunta quién hizo qué (solo con el modo equipo activo; nunca cambia la respuesta)."""
        team.log(equipo_routes.who(request), action, detail)

    deps = [Depends(auth)]

    @app.get("/estado", dependencies=deps)
    def estado() -> dict[str, Any]:
        status = read_status(settings.status_path)
        modo = _read_settings(settings.settings_path).get("modo", "simulacion")
        return {
            "motor": status,  # None = el motor aún no ha dado ningún paso
            "modo": modo,
            "modo_aplicado": modo in APPLIED_MODES,
            "ordenes_sin_aplicar": inbox.waiting(),
        }

    @app.get("/posiciones", dependencies=deps)
    def posiciones() -> dict[str, Any]:
        status = read_status(settings.status_path) or {}
        return {"posiciones": status.get("positions", []), "pendientes": status.get("pending_orders", [])}

    @app.get("/diario", dependencies=deps)
    def diario(
        tipo: str | None = None,
        simbolo: str | None = None,
        limite: int = 100,
        desde: date | None = None,
        hasta: date | None = None,
        estrategia: str | None = None,
        veredicto: str | None = None,
        resultado: str | None = None,
    ) -> dict[str, Any]:
        kinds = None if tipo is None else {t.strip() for t in tipo.split(",") if t.strip()}
        if kinds is not None and (not kinds or not kinds <= {"decision", "fill", "note", "equity"}):
            raise HTTPException(422, "tipo debe ser decision, fill, note o equity (o varios separados por comas)")
        limit = max(1, min(limite, 1000))
        if all(f is None for f in (desde, hasta, estrategia, veredicto, resultado)):  # Inicio, cada 15 s
            journal = read_journal(settings.journal_path)
            found = _journal_rows(journal, kinds, simbolo)
            frame_at = frame_lookup(journal)
            return {"total": len(found), "entradas": [r.to_dict(frame_at) for r in found[:limit]]}
        rows = _journal_entries(settings, kinds, simbolo)
        try:  # S7e: fechas, estrategia, veredicto y resultado
            rows = funcional.refine_entries(
                rows,
                settings.journal_path,
                since=desde,
                until=hasta,
                strategy=estrategia,
                verdict=veredicto,
                outcome=resultado,
            )
        except funcional.Problem as p:
            raise HTTPException(p.status, p.detail) from p
        return {"total": len(rows), "entradas": rows[:limit]}

    @app.get("/justificaciones", dependencies=deps)
    def justificaciones_(tipo: str | None = None, limite: int = 60) -> dict[str, Any]:
        try:
            return justificaciones.justifications(settings.journal_path, settings.status_path, tipo, limite)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/curva", dependencies=deps)
    def curva(desde: date | None = None, puntos: int = 600, run: str | None = None) -> dict[str, Any]:
        rows = _equity_curve(_for_run(settings, run), desde)
        return {"total": len(rows), "puntos": _downsample(rows, max(2, min(puntos, 5000)))}

    @app.get("/estadisticas", dependencies=deps)
    def estadisticas(desde: date | None = None, run: str | None = None) -> dict[str, Any]:
        return _stats(_for_run(settings, run), desde, live=run is None)

    @app.get("/activos", dependencies=deps)
    def activos() -> dict[str, Any]:
        try:
            store = _store(settings)
            items = sorted(store.instruments(), key=lambda i: (i.asset_class.value, i.symbol))
        except (OSError, ValueError):
            items = []
        status = read_status(settings.status_path) or {}
        held = {p["symbol"] for p in status.get("positions", [])}
        return {
            "activos": [{"simbolo": i.symbol, "clase": i.asset_class.value, "abierta": i.symbol in held} for i in items]
        }

    @app.get("/velas", dependencies=deps)
    def velas(simbolo: str, limite: int = 1500, run: str | None = None) -> dict[str, Any]:
        st = _for_run(settings, run)
        store = _store(settings)
        inst = _find_instrument(store, simbolo)
        bars = store.load(inst)
        journal = read_journal(st.journal_path)
        status = (read_status(settings.status_path) or {}) if run is None else {}
        stop = next((p.get("stop") for p in status.get("positions", []) if p["symbol"] == inst.symbol), None)
        return candles(inst, bars, journal.decisions, journal.fills, stop, max(50, min(limite, 10_000)))

    @app.get("/montecarlo", dependencies=deps)
    def montecarlo(simulaciones: int = 2000, futuras: int = 100, run: str | None = None) -> dict[str, Any]:
        st = _for_run(settings, run)
        journal = read_journal(st.journal_path)
        pnls = [t.net_pnl for t in build_trade_book(journal.fills).closed]
        equity = sorted(journal.equity, key=lambda e: e.at)
        status = read_status(settings.status_path) or {}
        capital = (equity[-1].equity if equity else None) or status.get("equity") or 10_000.0
        limits = load_risk_limits()
        dd_limit = getattr(limits, "max_total_drawdown", None)
        return trades_monte_carlo(
            pnls,
            float(capital),
            n_sims=max(100, min(simulaciones, 10_000)),
            future_trades=max(10, min(futuras, 1000)),
            drawdown_limit=float(dd_limit) if dd_limit and 0 < float(dd_limit) <= 1 else None,
        )

    @app.get("/montecarlo/activo", dependencies=deps)
    def montecarlo_activo(
        simbolo: str,
        horizonte: int = 20,
        stop: float = 0.05,
        direccion: str = "long",
        simulaciones: int = 2000,
        ventana: int = 500,
    ) -> dict[str, Any]:
        if direccion not in ("long", "short"):
            raise HTTPException(422, "direccion debe ser long o short")
        if not 0 < stop < 1:
            raise HTTPException(422, "stop debe estar entre 0 y 1 (fracción del precio)")
        store = _store(settings)
        inst = _find_instrument(store, simbolo)
        return asset_monte_carlo(
            store.load(inst),
            direction=Direction(direccion),
            horizon=max(1, min(horizonte, 250)),
            stop_distance=stop,
            cost_fraction=0.001,
            lookback=max(30, min(ventana, 5000)),
            n_sims=max(100, min(simulaciones, 10_000)),
        ) | {"simbolo": inst.symbol}

    @app.get("/backtests/guardados", dependencies=deps)
    def backtests_guardados() -> dict[str, Any]:
        return {"backtests": _saved_runs(settings)}

    @app.get("/informes", dependencies=deps)
    def informes() -> dict[str, Any]:
        if not settings.reports_dir.exists():
            return {"informes": []}
        files = sorted(settings.reports_dir.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True)
        return {
            "informes": [
                {"nombre": f.name, "fecha": datetime.fromtimestamp(f.stat().st_mtime, UTC).isoformat()}
                for f in files[:200]
            ]
        }

    @app.get("/informes/{nombre}", dependencies=deps)
    def informe(nombre: str) -> dict[str, Any]:
        if not _RUN_NAME.match(nombre) or not nombre.endswith(".md"):
            raise HTTPException(422, "nombre de informe no válido")
        path = settings.reports_dir / nombre
        if not path.exists():
            raise HTTPException(404, "no existe ese informe")
        return {"nombre": nombre, "texto": path.read_text(encoding="utf-8")}

    def _lab() -> LabConfig:
        return lab_config or LabConfig.from_config()

    @app.get("/chat", dependencies=deps)
    def chat_estado() -> dict[str, Any]:
        if chat_factory is not None:  # tests: cliente falso, siempre disponible
            return {"disponible": True, "motivo": None, "modelo": _lab().active_model}
        return availability(_lab())

    @app.post("/chat", dependencies=deps)
    def chat(body: ChatIn, request: Request) -> dict[str, Any]:
        note(request, "chat", {"pregunta": body.pregunta[:200]})
        history = [ChatTurn("usuario" if t.rol == "usuario" else "agente", t.texto) for t in body.historial]
        try:
            return ask(
                body.pregunta,
                history,
                _chat_context(settings),
                config=_lab(),
                factory=chat_factory or _default_factory,
            )
        except LabUnavailableError as exc:
            raise HTTPException(503, f"El agente no está disponible: {exc}") from exc

    def _explain(question: str, context: dict[str, Any]) -> dict[str, Any]:
        try:
            return ask(question, [], context, config=_lab(), factory=chat_factory or _default_factory)
        except LabUnavailableError as exc:
            raise HTTPException(503, f"El agente no está disponible: {exc}") from exc

    funcional_routes.add_routes(
        app,
        settings,
        deps,
        entries=lambda: _journal_entries(settings),
        runner=validation_runner
        or ValidationRunner(settings.reports_dir, strategy_count=lambda: len(load_config("strategies"))),
        explain=_explain,
        inputs=settings.health_inputs,
        log=note,
    )

    def _explain_text(prompt: str, context: dict[str, Any]) -> str:
        return str(ask(prompt, [], context, config=_lab(), factory=chat_factory or _default_factory)["respuesta"])

    analisis_grafico.add_routes(app, lambda: _store(settings), deps, _explain_text, note)  # S37

    def _cartera() -> list[str]:
        return [str(p["symbol"]) for p in (read_status(settings.status_path) or {}).get("positions", [])]

    def _explain_news(prompt: str, context: dict[str, Any]) -> str:
        try:
            return _explain_text(prompt, context)
        except LabUnavailableError as exc:
            raise HTTPException(503, f"El agente no está disponible: {exc}") from exc

    noticias.add_routes(  # apartado Noticias: fuentes gratis juntas (IBKR vía motor, Finnhub, Yahoo, SEC)
        app,
        noticias_service
        or noticias.NoticiasService(
            noticias.default_store_path,
            _cartera,
            lambda: conexiones.ConexionesService(project_root()).get_secret("FINNHUB_API_KEY"),
        ),
        deps,
        _explain_news,
    )
    equipo_routes.add_routes(app, team, deps, settings.token)
    seguridad_routes.add_routes(app, security, team, deps)
    aprendizaje.add_routes(app, settings, deps)

    def _last_closes(symbols: Collection[str]) -> dict[str, float]:
        """Último cierre guardado de cada símbolo, mirando el almacén una sola vez. Antes se recorría entero por cada
        símbolo: con 100 activos tardaba más de lo que espera la app y Mercado decía que no había conexión."""
        wanted, bars = set(symbols), dict[str, Bar]()
        try:
            store = _store(settings)
            instruments = [i for i in store.instruments() if i.symbol in wanted]
        except (OSError, ValueError):
            return {}
        for instrument in instruments:
            try:
                bar = store.last(instrument)
            except (OSError, ValueError):
                continue
            newest = bars.get(instrument.symbol)
            if bar is not None and (newest is None or bar.timestamp > newest.timestamp):
                bars[instrument.symbol] = bar
        return {symbol: bar.close for symbol, bar in bars.items()}

    pantallas.add_routes(  # S30: Mercado en vivo, Escáner, Riesgo y Paper frente a real
        app,
        deps,
        state_dir=settings.state_dir,
        journal_path=settings.journal_path,
        status=lambda: read_status(settings.status_path) or {},
        limits=load_risk_limits,
        last_closes=_last_closes,
    )
    red.add_routes(app, deps, version=_version())  # S28: /hola (pública, sin datos) y /tailscale
    if config_bot_service is None:  # S40
        config_bot_service = config_bot.ConfigBotService(
            project_root(), approvals_path=settings.state_dir / "strategies_approved.json"
        )
    app.state.config_bot = config_bot_service  # S39 (gestor del motor) puede poner aquí su restart_engine
    notifier = notificaciones.Notifier(
        settings.ntfy,
        lambda: _journal_entries(settings, ("decision", "fill", "note"), last_days=NOTIFIER_DAYS),
        settings.state_dir / "notificaciones.json",
        allowed=config_bot_service.avisos_permitidos,
        config_source=_ntfy_now if own_settings else None,
    )
    notificaciones.add_routes(app, deps, notifier)
    app.state.notifier = notifier  # python -m product_api lo arranca en segundo plano
    dinero_real.add_routes(app, deps, equipo_routes.who)  # S33: puerta del dinero real (apagada)
    listo_real.add_routes(app, deps, equipo_routes.who)  # S44: «¿listo para dinero real?» (solo lectura)
    if conexiones_service is None:  # S26: claves del llavero al entorno (sin pisar lo ya definido)
        conexiones_service = conexiones.ConexionesService(ROOT)
        conexiones_service.load_into_env()
    conexiones_routes.add_routes(app, conexiones_service, deps, note)
    config_bot_routes.add_routes(app, config_bot_service, conexiones_service, deps, equipo_routes.who, note)
    # S39: el bot dentro de la app (motor vigilado, IB Gateway con IBC, Tailscale, importar). No arranca nada solo.
    hub = bot_local_hub or bot_local_routes.BotLocalHub(project_root(), conexiones_service)
    app.state.bot_local = hub
    notifier.health = lambda: _bot_health(hub)  # avisos urgentes: motor parado, IBKR sin responder...
    bot_local_routes.add_routes(app, hub, deps, note)
    competicion.add_routes(app, hub.competition, deps)

    def _restart_engine_if_running() -> bool:  # S40 + S39: aplicar la configuración reiniciando el motor si corre
        if hub.service.motor_status().get("pid") is None:
            return False
        hub.service.restart_motor()
        return True

    def _engine_since() -> datetime | None:
        """Desde cuándo corre el motor que lleva la app. Si está esperando o relanzándose, leerá la config al salir."""
        state = hub.service.motor_status()
        if state.get("pid") is None:
            return datetime.now(UTC) if state.get("vigilando") else None
        return parse_dt(state["desde"])

    if config_bot_service.engine_since is None:
        config_bot_service.engine_since = _engine_since
    if config_bot_service.restart_engine is None:
        config_bot_service.restart_engine = _restart_engine_if_running

    @app.get("/estrategias", dependencies=deps)
    def estrategias() -> dict[str, Any]:
        return {"estrategias": _strategies()}

    @app.post("/backtests", dependencies=deps, status_code=202)
    def lanzar_backtest(body: BacktestIn, request: Request) -> dict[str, Any]:
        if body.hasta is not None and body.hasta < body.desde:
            raise HTTPException(422, "hasta no puede ser anterior a desde")
        job = _job_dict(runner.start(body))
        until = body.hasta.isoformat() if body.hasta else None
        note(request, "backtest", {"id": job["id"], "desde": body.desde.isoformat(), "hasta": until})
        return job

    @app.get("/backtests", dependencies=deps)
    def backtests() -> dict[str, Any]:
        return {"backtests": [_job_dict(j) for j in runner.jobs.values()]}

    @app.get("/backtests/{job_id}", dependencies=deps)
    def backtest(job_id: str) -> dict[str, Any]:
        job = runner.jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "no existe ese backtest")
        return _job_dict(job)

    @app.get("/capital", dependencies=deps)
    def capital() -> dict[str, Any]:
        status = read_status(settings.status_path) or {}
        return {"valor": status.get("allocated_capital")}

    @app.put("/capital", dependencies=deps)
    def cambiar_capital(body: CapitalIn, request: Request) -> dict[str, Any]:
        if not math.isfinite(body.valor):
            raise HTTPException(422, "valor no válido")
        inbox.send("set_capital", {"value": body.valor})
        note(request, "capital", {"valor": body.valor})
        return {"enviado": True, "valor": body.valor}

    @app.get("/modo", dependencies=deps)
    def modo() -> dict[str, Any]:
        current = _read_settings(settings.settings_path).get("modo", "simulacion")
        return {"modo": current, "aplicado": current in APPLIED_MODES, "modos": list(MODES)}

    @app.put("/modo", dependencies=deps)
    def cambiar_modo(body: ModeIn, request: Request) -> dict[str, Any]:
        if body.modo not in MODES:
            raise HTTPException(422, f"modo debe ser uno de {list(MODES)}")
        data = _read_settings(settings.settings_path)
        data["modo"] = body.modo
        _write_settings(settings.settings_path, data)
        note(request, "modo", {"modo": body.modo})
        return {"modo": body.modo, "aplicado": body.modo in APPLIED_MODES}

    @app.post("/kill-switch", dependencies=deps)
    def parar(body: KillIn, request: Request) -> dict[str, Any]:
        inbox.send("kill_switch_on", {"reason": body.motivo})
        note(request, "kill_switch_on", {"motivo": body.motivo})
        return {"enviado": True, "mensaje": "el motor bloquea entradas y cierra posiciones en segundos"}

    @app.post("/kill-switch/desactivar", dependencies=deps)
    def reanudar(body: ResumeIn, request: Request) -> dict[str, Any]:
        inbox.send("kill_switch_off", {"who": body.quien})
        note(request, "kill_switch_off", {"quien": body.quien})
        return {"enviado": True}

    # La app compilada, en la raíz (después de las rutas de la API para no taparlas).
    if settings.web_dir is not None and (settings.web_dir / "index.html").exists():
        app.mount("/", _WebApp(directory=settings.web_dir, html=True), name="app")

    return app


class _WebApp(StaticFiles):
    """La app en el navegador. ``index.html`` se comprueba siempre: si no, el icono del móvil abriría una versión vieja
    tras actualizar (sus archivos ya no existen y saldría en blanco)."""

    def file_response(self, *args: Any, **kwargs: Any) -> Response:
        response = super().file_response(*args, **kwargs)
        if "/assets/" not in str(getattr(response, "path", "")).replace("\\", "/"):
            response.headers["Cache-Control"] = "no-cache"
        return response
