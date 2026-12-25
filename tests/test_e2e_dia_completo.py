"""E2E: un día de bolsa entero con los ajustes de la Surface y TODO encendido a la vez, con un reinicio en medio.

Lo vive ``tests/helpers_dia_completo.py`` en un proceso aparte; aquí se mira lo que deja: la salida del motor, el
diario, el estado, los informes y lo que tendría IBKR.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.helpers_dia_completo import EARNINGS, END, FIXED, FOREIGN, JUMP, NEWS, RESTART, START, UNKNOWN

ROOT = Path(__file__).resolve().parents[1]
OPENINGS = [START + timedelta(minutes=90), START + timedelta(days=1, minutes=90)]


@dataclass(frozen=True)
class Day:
    home: Path
    out: str
    err: str
    journal: list[dict[str, Any]]
    ibkr: dict[str, Any]

    def notes(self, text: str) -> list[tuple[datetime, str | None, str]]:
        """(hora, símbolo, texto) de las notas del diario que contienen ``text``."""
        rows = [r for r in self.journal if r["type"] == "note" and text in r["message"]]
        return [(datetime.fromisoformat(r["at"]), (r["instrument"] or {}).get("symbol"), r["message"]) for r in rows]


@pytest.fixture(scope="module")
def day(tmp_path_factory: pytest.TempPathFactory) -> Day:
    home = tmp_path_factory.mktemp("surface")
    (home / "config").mkdir()
    for example in (ROOT / "config").glob("*.example.yaml"):
        shutil.copy(example, home / "config")
    keys = ("IBKR_", "ANTHROPIC_", "FINNHUB_", "NTFY_")  # las de quien lanza los tests no pintan nada aquí
    env = {k: v for k, v in os.environ.items() if not k.startswith(keys)}
    env |= {"AI_TRADER_HOME": str(home), "PYTHONPATH": str(ROOT), "PYTHONUTF8": "1"}
    done = subprocess.run(
        [sys.executable, "-m", "tests.helpers_dia_completo"],
        cwd=home,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=600,
    )
    assert done.returncode == 0, done.stderr[-3000:]
    journal = (home / "engine_state" / "journal.jsonl").read_text(encoding="utf-8").splitlines()
    ibkr = json.loads((home / "ibkr.json").read_text(encoding="utf-8"))
    return Day(home, done.stdout, done.stderr, [json.loads(line) for line in journal], ibkr)


def test_ni_un_error_en_todo_el_dia(day: Day) -> None:
    assert not [line for line in day.err.splitlines() if "rror" in line or "AVISO" in line or "Traceback" in line]
    for bad in ("rror", "fallid", "no se pudo", "descuadre", "AVISO", "sin stop"):
        assert day.notes(bad) == []
    times = [datetime.fromisoformat(r["at"]) for r in day.journal]
    assert min(times) >= START and max(times) <= END
    steps = {r["at"] for r in day.journal if r["type"] == "equity"}
    assert len(steps) > 95, "un paso cada 5 minutos con la bolsa abierta, el lunes entero y el martes un rato"


def test_la_lista_del_dia_cambia_y_reparte_las_velas(day: Day) -> None:
    plans = day.notes("motor en tiempo real:")
    assert all("de 15m" in text and "de 30m" in text and "de 1h" in text for _, _, text in plans)
    assert any(OPENINGS[0] < at < RESTART for at, _, _ in plans), "no ha rotado durante la sesión del lunes"
    assert any(RESTART < at < OPENINGS[1] for at, _, _ in plans), "no hay lista nueva para el martes"
    assert not any(f"{FOREIGN} (escáner)" in text for _, _, text in plans), "el ajeno al sistema gasta un puesto"
    watched = [set(re.findall("[A-Z]+", text.split(" líneas ")[1])) for _, _, text in day.notes("análisis en directo")]
    assert len({frozenset(symbols) for symbols in watched}) >= 3
    assert all(set(FIXED) <= symbols and not symbols & {FOREIGN, UNKNOWN} for symbols in watched)
    assert {o["symbol"] for o in day.ibkr["orders"]} <= set.union(*watched)


def test_cada_posicion_tiene_un_stop_vivo_por_toda_su_cantidad(day: Day) -> None:
    held = dict(day.ibkr["positions"])
    assert held.pop(FOREIGN) == 1000.0
    status = json.loads((day.home / "engine_state" / "status.json").read_text(encoding="utf-8"))
    assert {p["symbol"]: p["quantity"] for p in status["positions"]} == held
    assert held, "con la semilla de este mercado el bot acaba con posiciones abiertas"
    alive = [o for o in day.ibkr["orders"] if o["alive"]]
    assert all(o["type"] in ("STP", "TRAIL") for o in alive)
    assert Counter({o["symbol"]: o["quantity"] * (1 if o["side"] == "SELL" else -1) for o in alive}) == Counter(held)
    assert len(alive) == len(held)


def test_noticias_saltos_y_dias_de_resultados(day: Day) -> None:
    symbol, published, headline = NEWS
    ((at, who, text),) = day.notes("disparador noticia")  # una sola vez, aunque la lista rote 15 minutos después
    assert who == symbol and headline in text and timedelta() < at - published < timedelta(minutes=10)

    jumps = day.notes("disparador salto")
    assert any(who == JUMP[0] and timedelta() <= at - JUMP[1] < timedelta(minutes=5) for at, who, _ in jumps)
    assert not [j for j in jumps for opens in OPENINGS if opens <= j[0] < opens + timedelta(minutes=5)], (
        "el hueco de la noche no es un salto de un minuto"
    )

    assert {who for _, who, _ in day.notes("no se abre nada nuevo en días de resultados")} == {EARNINGS[0]}
    assert EARNINGS[0] not in {o["symbol"] for o in day.ibkr["orders"]}


def test_deja_los_informes_y_hace_las_tareas_de_la_noche(day: Day) -> None:
    reports = day.home / "engine_state" / "informes"
    assert NEWS[2] in (reports / "2026-12-21_cierre.txt").read_text(encoding="utf-8")
    assert (reports / "2026-12-22_apertura.txt").exists()
    daily = (reports / "informe_diario_2026-12-21.md").read_text(encoding="utf-8")
    entries = [o for o in day.ibkr["orders"] if o["type"] == "MKT"]
    assert entries and "## Operaciones" in daily and "Ninguna entrada descartada" not in daily
    assert day.out.count("ML: solo") >= 2 and "fechas de resultados listas" in day.out
    for name in ("strategy_bench.json", "strategy_weights.json", "scanner.json", "realtime_universe.json"):
        json.loads((day.home / "engine_state" / name).read_text(encoding="utf-8"))
