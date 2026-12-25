"""Rutas de S7e (``/salud``, ``/exportar``, ``/diario/decision``, ``/backtests/comparar``, ``/informe-semanal``,
``/estrategias/semanal``, ``/marcador``, ``/validacion``). La lógica está en ``funcional.py``,
``panel_estrategias.py``, ``marcador.py`` y ``validacion.py`` (se prueba sin FastAPI); aquí, el cableado."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, Field

from product_api.diario import read_journal
from product_api.funcional import (
    RUN_NAME,
    HealthInputs,
    Problem,
    compare_runs,
    decision_detail,
    default_health_inputs,
    diary_csv,
    health,
    refine_entries,
    stats_csv,
    trades_csv,
    weekly_report,
)
from product_api.marcador import ScoreConfig, scoreboard
from product_api.panel_estrategias import PanelInputs, default_until, weekly_panel
from product_api.stats import agent_stats
from product_api.validacion import ValidationProblem

if TYPE_CHECKING:
    from product_api.app import ApiSettings


class ValidationIn(BaseModel):
    descargar: bool = False
    rapido: bool = True
    estrategias: list[str] | None = Field(default=None, max_length=40)


class ExplainIn(BaseModel):
    hasta: date | None = None


def add_routes(
    app: FastAPI,
    settings: ApiSettings,
    deps: Sequence[Any],
    *,
    entries: Callable[[], list[dict[str, Any]]],
    runner: Any,
    explain: Callable[[str, dict[str, Any]], dict[str, Any]],
    inputs: Callable[[], HealthInputs | None] | None = None,
    log: Callable[[Request, str, dict[str, Any]], None] | None = None,
    panel_inputs: Callable[[], PanelInputs] | None = None,
) -> None:
    """Registra las rutas de S7e. ``entries`` da las entradas del diario; ``explain`` pregunta al agente."""
    guard = list(deps)

    def wrap(fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except Problem as p:
            raise HTTPException(p.status, p.detail) from p

    def _run_path(run: str | None) -> Path:
        if run is None:
            return settings.journal_path
        if not RUN_NAME.match(run) or run in (".", ".."):
            raise Problem(422, "nombre de backtest no válido")
        path = settings.runs_dir / run / "journal.jsonl"
        if not path.exists():
            raise Problem(404, "no existe ese backtest")
        return path

    def _csv(content: bytes, name: str) -> Response:
        return Response(
            content,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}_{date.today().isoformat()}.csv"'},
        )

    @app.get("/salud", dependencies=guard)
    def salud() -> dict[str, Any]:
        return health(settings, inputs() if inputs else default_health_inputs(settings), datetime.now(UTC))

    @app.get("/exportar/{que}", dependencies=guard)
    def exportar(
        que: str,
        run: str | None = None,
        tipo: str | None = None,
        simbolo: str | None = None,
        desde: date | None = None,
        hasta: date | None = None,
        estrategia: str | None = None,
        veredicto: str | None = None,
        resultado: str | None = None,
    ) -> Response:
        def build() -> Response:
            path = _run_path(run)
            if que == "operaciones":
                return _csv(trades_csv(path), "operaciones")
            if que == "estadisticas":
                if not path.exists():
                    return _csv(stats_csv(agent_stats([], [], [])), "estadisticas")
                j = read_journal(path)
                return _csv(stats_csv(agent_stats(j.decisions, j.fills, j.equity, desde)), "estadisticas")
            if que == "diario":
                kinds = {t.strip() for t in tipo.split(",")} if tipo else {"decision", "fill", "note"}
                rows = [e for e in entries() if e["tipo"] in kinds and (simbolo is None or e["simbolo"] == simbolo)]
                rows = refine_entries(
                    rows, path, since=desde, until=hasta, strategy=estrategia, verdict=veredicto, outcome=resultado
                )
                return _csv(diary_csv(rows), "diario")
            raise Problem(404, "se puede exportar: diario, operaciones o estadisticas")

        return wrap(build)  # type: ignore[no-any-return]

    @app.get("/diario/decision", dependencies=guard)
    def decision(at: str, simbolo: str) -> dict[str, Any]:
        return wrap(lambda: decision_detail(settings.journal_path, at, simbolo, settings.model_path))  # type: ignore[no-any-return]

    @app.get("/backtests/comparar", dependencies=guard)
    def comparar(runs: str, puntos: int = 300) -> dict[str, Any]:
        return wrap(lambda: compare_runs(settings.runs_dir, runs.split(","), max(10, min(puntos, 2000))))  # type: ignore[no-any-return]

    @app.get("/informe-semanal", dependencies=guard)
    def informe_semanal(hasta: date | None = None) -> dict[str, Any]:
        return weekly_report(settings.journal_path, hasta or datetime.now(UTC).date(), settings.model_path)

    @app.get("/estrategias/semanal", dependencies=guard)
    def panel_semanal(hasta: date | None = None) -> dict[str, Any]:
        inputs = panel_inputs() if panel_inputs else PanelInputs.from_config()
        return weekly_panel(settings.journal_path, hasta or default_until(), inputs)

    @app.get("/marcador", dependencies=guard)
    def marcador() -> dict[str, Any]:
        return scoreboard(settings.journal_path, ScoreConfig.from_config())

    @app.post("/informe-semanal/explicar", dependencies=guard)
    def explicar(body: ExplainIn, request: Request) -> dict[str, Any]:
        if log:
            log(request, "chat", {"pregunta": "explicar el informe semanal"})
        report = weekly_report(settings.journal_path, body.hasta or datetime.now(UTC).date(), settings.model_path)
        return explain(
            "Explica este informe semanal a alguien que empieza: qué pasó, qué fue bien, qué fue mal y qué mirar la "
            "semana que viene. Con pocas operaciones, avisa de que casi todo es ruido. No des órdenes de compra o "
            "venta.",
            {"informe_semanal": report},
        )

    @app.post("/validacion", dependencies=guard, status_code=202)
    def lanzar_validacion(body: ValidationIn, request: Request) -> dict[str, Any]:
        try:
            started = runner.start(download=body.descargar, quick=body.rapido, strategies=body.estrategias)
            job: dict[str, Any] = started.to_dict()
        except ValidationProblem as p:
            raise HTTPException(p.status, p.detail) from p
        if log:
            log(request, "validacion", {"rapido": body.rapido, "descargar": body.descargar})
        return job

    @app.get("/validacion", dependencies=guard)
    def validaciones() -> dict[str, Any]:
        jobs = sorted(runner.jobs.values(), key=lambda j: j.started_at, reverse=True)
        return {"validaciones": [j.to_dict() for j in jobs]}

    @app.get("/validacion/{job_id}", dependencies=guard)
    def validacion(job_id: str) -> dict[str, Any]:
        job = runner.jobs.get(job_id)
        if job is None:
            raise HTTPException(404, "no existe esa validación")
        return job.to_dict()  # type: ignore[no-any-return]


__all__ = ["Problem", "add_routes", "health", "refine_entries", "decision_detail", "compare_runs", "weekly_report"]
