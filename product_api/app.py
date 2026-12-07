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
- ``GET /estrategias``: estrategias con sus parámetros y el peso del ML (S20) si hay modelo aprobado.
- ``POST /backtests`` ``{"desde": "2015-01-01", "hasta": null, "simbolos": null, "capital": null}`` →
  ``GET /backtests/{id}``: lanza ``engine.backtest`` en otro proceso y devuelve su informe al terminar.
- ``GET|PUT /capital`` ``{"valor": 10000}``: capital asignado (se aplica en el motor en segundos).
- ``GET|PUT /modo`` ``{"modo": "simulacion|semiautomatico|automatico"}``: se guarda; hoy el motor solo opera en
  simulación (paper), así que los otros dos se guardan pero aún no se aplican (``aplicado: false``).
- ``POST /kill-switch`` ``{"motivo": "..."}`` · ``POST /kill-switch/desactivar`` ``{"quien": "sebas"}``.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from core.config import load_config
from engine.control import CommandInbox, read_status
from engine.journal import (
    decision_to_dict,
    fill_to_dict,
    instrument_to_dict,
    read_journal,
)
from engine_ai.client import LabConfig, LabUnavailableError
from execution.settings import ROOT, read_dotenv
from product_api.chat import ChatTurn, ClientFactory, _default_factory, ask, availability
from product_api.stats import agent_stats

MODES = ("simulacion", "semiautomatico", "automatico")
APPLIED_MODES = ("simulacion",)  # lo que el motor sabe hacer hoy


@dataclass(frozen=True, slots=True)
class ApiSettings:
    state_dir: Path = Path("engine_state")
    journal_path: Path = Path("engine_state/journal.jsonl")
    runs_dir: Path = Path("runs")
    token: str | None = None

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
        token = read_dotenv(root / ".env").get("API_TOKEN") or None
        return cls(state_dir=state, journal_path=journal, token=token)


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
    return subprocess.run(
        [sys.executable, "-m", "engine.backtest", *args], capture_output=True, text=True, check=False, cwd=ROOT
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


def _read_settings(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"modo": "simulacion"}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {"modo": "simulacion"}


def _write_settings(path: Path, data: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(data), indent=2), encoding="utf-8")


def _journal_entries(settings: ApiSettings) -> list[dict[str, Any]]:
    if not settings.journal_path.exists():
        return []
    journal = read_journal(settings.journal_path)
    entries: list[dict[str, Any]] = []
    for d in journal.decisions:
        entries.append(
            {
                "tipo": "decision",
                "at": d.decided_at.isoformat(),
                "simbolo": d.verdict.proposal.instrument.symbol,
                **decision_to_dict(d),
            }
        )
    for f in journal.fills:
        entries.append(
            {"tipo": "fill", "at": f.filled_at.isoformat(), "simbolo": f.instrument.symbol, **fill_to_dict(f)}
        )
    for n in journal.notes:
        entries.append(
            {
                "tipo": "note",
                "at": n.at.isoformat(),
                "simbolo": n.instrument.symbol if n.instrument else None,
                "mensaje": n.message,
                "instrumento": instrument_to_dict(n.instrument) if n.instrument else None,
            }
        )
    for e in journal.equity:
        entries.append(
            {
                "tipo": "equity",
                "at": e.at.isoformat(),
                "simbolo": None,
                "equity": e.equity,
                "cash": e.cash,
                "drawdown": e.drawdown,
            }
        )
    entries.sort(key=lambda x: str(x["at"]), reverse=True)
    return entries


def _equity_curve(settings: ApiSettings, since: date | None) -> list[dict[str, Any]]:
    if not settings.journal_path.exists():
        return []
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
        from portfolio.ml_weights import MLConfig, ModelStore

        cfg = MLConfig.from_config()
        model = ModelStore.load(cfg.model_path).active if cfg.enabled else None
        weights = dict(model.weights) if model is not None else {}
    except (ImportError, ValueError, OSError):
        weights = {}
    return [
        {"id": sid, "parametros": p, "peso_ml": weights.get(sid)}
        for sid, p in sorted(params.items())
        if isinstance(p, Mapping)
    ]


def _stats(settings: ApiSettings, since: date | None) -> dict[str, Any]:
    journal = read_journal(settings.journal_path)
    return agent_stats(journal.decisions, journal.fills, journal.equity, since)


def _chat_context(settings: ApiSettings) -> dict[str, Any]:
    """Foto compacta de todo lo que el agente puede consultar para contestar."""
    status = read_status(settings.status_path)
    stats = _stats(settings, None)
    stats["operaciones"] = stats["operaciones"][:25]
    recent = [e for e in _journal_entries(settings) if e["tipo"] != "equity"][:30]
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


def create_app(
    settings: ApiSettings | None = None,
    runner: BacktestRunner | None = None,
    *,
    chat_factory: ClientFactory | None = None,
    lab_config: LabConfig | None = None,
) -> FastAPI:
    settings = settings or ApiSettings.load()
    runner = runner or BacktestRunner(settings.runs_dir)
    inbox = CommandInbox(settings.inbox_path)
    app = FastAPI(title="AI Trader · API local", version="1.0")
    # La app de escritorio (Tauri) llama desde su propio origen local.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["tauri://localhost", "http://tauri.localhost", "http://localhost:1420"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def auth(request: Request) -> None:
        if settings.token and request.headers.get("authorization") != f"Bearer {settings.token}":
            raise HTTPException(401, "falta el token de la API")

    deps = [Depends(auth)]

    @app.get("/estado", dependencies=deps)
    def estado() -> dict[str, Any]:
        status = read_status(settings.status_path)
        modo = _read_settings(settings.settings_path).get("modo", "simulacion")
        return {
            "motor": status,  # None = el motor aún no ha dado ningún paso
            "modo": modo,
            "modo_aplicado": modo in APPLIED_MODES,
            "ordenes_sin_aplicar": _pending_commands(settings.inbox_path),
        }

    @app.get("/posiciones", dependencies=deps)
    def posiciones() -> dict[str, Any]:
        status = read_status(settings.status_path) or {}
        return {"posiciones": status.get("positions", []), "pendientes": status.get("pending_orders", [])}

    @app.get("/diario", dependencies=deps)
    def diario(tipo: str | None = None, simbolo: str | None = None, limite: int = 100) -> dict[str, Any]:
        kinds = None if tipo is None else {t.strip() for t in tipo.split(",") if t.strip()}
        if kinds is not None and (not kinds or not kinds <= {"decision", "fill", "note", "equity"}):
            raise HTTPException(422, "tipo debe ser decision, fill, note o equity (o varios separados por comas)")
        limit = max(1, min(limite, 1000))
        rows = [
            e
            for e in _journal_entries(settings)
            if (kinds is None or e["tipo"] in kinds) and (simbolo is None or e["simbolo"] == simbolo)
        ]
        return {"total": len(rows), "entradas": rows[:limit]}

    @app.get("/curva", dependencies=deps)
    def curva(desde: date | None = None, puntos: int = 600) -> dict[str, Any]:
        rows = _equity_curve(settings, desde)
        return {"total": len(rows), "puntos": _downsample(rows, max(2, min(puntos, 5000)))}

    @app.get("/estadisticas", dependencies=deps)
    def estadisticas(desde: date | None = None) -> dict[str, Any]:
        return _stats(settings, desde)

    def _lab() -> LabConfig:
        return lab_config or LabConfig.from_config()

    @app.get("/chat", dependencies=deps)
    def chat_estado() -> dict[str, Any]:
        if chat_factory is not None:  # tests: cliente falso, siempre disponible
            return {"disponible": True, "motivo": None, "modelo": _lab().active_model}
        return availability(_lab())

    @app.post("/chat", dependencies=deps)
    def chat(body: ChatIn) -> dict[str, Any]:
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

    @app.get("/estrategias", dependencies=deps)
    def estrategias() -> dict[str, Any]:
        return {"estrategias": _strategies()}

    @app.post("/backtests", dependencies=deps, status_code=202)
    def lanzar_backtest(body: BacktestIn) -> dict[str, Any]:
        if body.hasta is not None and body.hasta < body.desde:
            raise HTTPException(422, "hasta no puede ser anterior a desde")
        return _job_dict(runner.start(body))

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
    def cambiar_capital(body: CapitalIn) -> dict[str, Any]:
        if not math.isfinite(body.valor):
            raise HTTPException(422, "valor no válido")
        inbox.send("set_capital", {"value": body.valor})
        return {"enviado": True, "valor": body.valor}

    @app.get("/modo", dependencies=deps)
    def modo() -> dict[str, Any]:
        current = _read_settings(settings.settings_path).get("modo", "simulacion")
        return {"modo": current, "aplicado": current in APPLIED_MODES, "modos": list(MODES)}

    @app.put("/modo", dependencies=deps)
    def cambiar_modo(body: ModeIn) -> dict[str, Any]:
        if body.modo not in MODES:
            raise HTTPException(422, f"modo debe ser uno de {list(MODES)}")
        data = _read_settings(settings.settings_path)
        data["modo"] = body.modo
        _write_settings(settings.settings_path, data)
        return {"modo": body.modo, "aplicado": body.modo in APPLIED_MODES}

    @app.post("/kill-switch", dependencies=deps)
    def parar(body: KillIn) -> dict[str, Any]:
        inbox.send("kill_switch_on", {"reason": body.motivo})
        return {"enviado": True, "mensaje": "el motor bloquea entradas y cierra posiciones en segundos"}

    @app.post("/kill-switch/desactivar", dependencies=deps)
    def reanudar(body: ResumeIn) -> dict[str, Any]:
        inbox.send("kill_switch_off", {"who": body.quien})
        return {"enviado": True}

    return app


def _pending_commands(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
