"""Validación desde la app (S7e): lanza ``python -m tools.validar_todo`` como trabajo en segundo plano.

La app solo pulsa el botón y lee el progreso: la validación es la misma que en la terminal (walk-forward con purga,
CPCV, Sharpe deflactado, robustez) y el informe acaba en ``reports/`` como siempre. Un solo trabajo a la vez.
Si se pide descargar datos y no hay internet, se dice en vez de fallar a medias.
"""

from __future__ import annotations

import re
import socket
import subprocess
import sys
import threading
import uuid
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

MAX_LINES = 300
_SAFE_ID = re.compile(r"^[A-Za-z0-9_]{1,60}$")
INTERNET_HOST = ("query1.finance.yahoo.com", 443)  # la fuente gratis que usa la descarga del universo

# Cómo se lanza el proceso: devuelve las líneas de salida (stdout y stderr juntas) y, al agotarlas, el código de salida.
Launcher = Callable[[list[str]], tuple[Iterable[str], Callable[[], int]]]


def popen_launcher(args: list[str]) -> tuple[Iterable[str], Callable[[], int]]:
    from execution.settings import ROOT
    from tools.arrancar import utf8_env

    proc = subprocess.Popen(
        [sys.executable, "-m", "tools.validar_todo", *args],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        env={**utf8_env(), "PYTHONUNBUFFERED": "1"},  # el progreso llega línea a línea, no de 8 KB en 8 KB
        cwd=ROOT,
    )
    assert proc.stdout is not None
    return iter(proc.stdout), proc.wait


def has_internet(host: tuple[str, int] = INTERNET_HOST, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection(host, timeout=timeout):
            return True
    except OSError:
        return False


class ValidationProblem(Exception):  # noqa: N818
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status, self.detail = status, detail


@dataclass(slots=True)
class ValidationJob:
    id: str
    started_at: datetime
    args: list[str]
    total: int
    status: str = "en_marcha"  # en_marcha | terminado | error
    lines: list[str] = field(default_factory=list)
    done_steps: int = 0
    report: str | None = None
    internet_warning: bool = False
    error: str = ""
    finished_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        progress = None if self.total <= 0 else min(1.0, self.done_steps / self.total)
        if self.status == "terminado":
            progress = 1.0
        return {
            "id": self.id,
            "estado": self.status,
            "empezado": self.started_at.isoformat(),
            "terminado": self.finished_at.isoformat() if self.finished_at else None,
            "argumentos": self.args,
            "progreso": progress,
            "paso": self.lines[-1] if self.lines else "Arrancando…",
            "lineas": self.lines[-MAX_LINES:],
            "informe": self.report,
            "aviso_internet": self.internet_warning,
            "error": self.error,
        }


@dataclass(slots=True)
class ValidationRunner:
    reports_dir: Path
    strategy_count: Callable[[], int] = lambda: 0
    launcher: Launcher = popen_launcher
    internet: Callable[[], bool] = has_internet
    jobs: dict[str, ValidationJob] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def start(
        self, *, download: bool, quick: bool, strategies: Sequence[str] | None, wait: bool = False
    ) -> ValidationJob:
        for sid in strategies or []:
            if not _SAFE_ID.match(sid):
                raise ValidationProblem(422, f"id de estrategia no válido: {sid!r}")
        if download and not self.internet():
            raise ValidationProblem(
                503,
                "No hay internet: la descarga de datos no se puede hacer. Lanza la validación sin descargar "
                "(usa los datos que ya hay guardados) o inténtalo cuando vuelva la conexión.",
            )
        args = ["--salida", str(self.reports_dir)]
        if download:
            args.append("--descargar")
        if quick:
            args.append("--rapido")
        if strategies:
            args += ["--estrategias", *strategies]
        total = len(strategies) if strategies else self.strategy_count()
        job = ValidationJob(uuid.uuid4().hex[:12], datetime.now(UTC), args, total)
        with self._lock:
            if any(j.status == "en_marcha" for j in self.jobs.values()):
                raise ValidationProblem(409, "ya hay una validación en marcha")
            self.jobs[job.id] = job
        thread = threading.Thread(target=self._run, args=(job,), daemon=True)
        thread.start()
        if wait:
            thread.join()
        return job

    def _run(self, job: ValidationJob) -> None:
        try:
            lines, wait = self.launcher(job.args)
            for raw in lines:
                line = raw.rstrip()
                if not line.strip():
                    continue
                job.lines.append(line)
                if len(job.lines) > 5 * MAX_LINES:
                    del job.lines[: len(job.lines) - MAX_LINES]
                if line.startswith("Validando "):
                    job.done_steps += 1
                if "descarga(s) fallaron" in line:
                    job.internet_warning = True
                match = re.match(r"^Informe: (.+)$", line)
                if match:
                    job.report = Path(match.group(1).strip()).name
            code = wait()
        except Exception as exc:
            job.status, job.error = "error", f"{type(exc).__name__}: {exc}"
        else:
            if code == 0:
                job.status = "terminado"
            else:
                job.status = "error"
                job.error = "\n".join(job.lines[-6:]) or f"La validación terminó con el código {code}."
        job.finished_at = datetime.now(UTC)
        if job.status == "error" and job.internet_warning:
            job.error += "\nPuede que falte internet: alguna descarga falló."
