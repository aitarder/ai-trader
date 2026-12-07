"""Tests de la revisión de ``data/``: config con valores no finitos, ``--end`` incluido y errores del CSV."""

from __future__ import annotations

import copy
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Any

import pytest
import yaml

from core.contracts import AssetClass, Instrument
from data.config import EXAMPLE_CONFIG, parse_data_config
from data.ingest import _end_of_day
from data.sources import CsvSource

SPY = Instrument("SPY", AssetClass.ETF, exchange="ARCA")


def example() -> dict[str, Any]:
    with EXAMPLE_CONFIG.open(encoding="utf-8") as fh:
        raw: dict[str, Any] = yaml.safe_load(fh)
    return raw


@pytest.mark.parametrize(
    ("section", "key", "value", "message"),
    [
        ("cleaning", "max_abs_return", float("nan"), "finito"),  # antes pasaba: ningún salto se avisaba
        ("cleaning", "max_abs_return", float("inf"), "finito"),
        ("availability_delay_minutes", "stock", float("nan"), "finito"),
        ("availability_delay_minutes", "stock", float("inf"), "finito"),  # antes: OverflowError sin contexto
        ("availability_delay_minutes", "stock", True, "finito"),  # antes: True = 1 minuto
        ("availability_delay_minutes", "stock", -1, "negativo"),
        ("splits", "embargo_days", 2.9, "entero"),  # antes: se truncaba a 2 sin avisar
        ("splits", "embargo_days", True, "entero"),
        ("splits", "embargo_days", -1, "entero"),
    ],
)
def test_config_de_datos_rechaza_valores_raros(section: str, key: str, value: object, message: str) -> None:
    raw = copy.deepcopy(example())
    raw[section][key] = value
    with pytest.raises(ValueError, match=message):
        parse_data_config(raw)


def test_config_de_datos_falta_un_retraso() -> None:
    raw = copy.deepcopy(example())
    del raw["availability_delay_minutes"]["crypto"]
    with pytest.raises(ValueError, match="crypto: falta"):
        parse_data_config(raw)


def test_end_de_la_ingesta_incluye_ese_dia() -> None:
    """``--end 2024-01-02`` debe traer la vela diaria que cierra ese día (21:00 UTC), no cortar a medianoche."""
    end = _end_of_day("2024-01-02")
    assert end.tzinfo is UTC
    assert datetime(2024, 1, 2, 21, 0, tzinfo=UTC) <= end < datetime(2024, 1, 3, tzinfo=UTC)
    assert end.time() == time.max


def test_csv_con_celda_vacia_dice_la_linea(tmp_path: Path) -> None:
    path = tmp_path / "spy.csv"
    path.write_text(
        "timestamp,open,high,low,close,volume\n"
        "2024-01-02T21:00:00+00:00,100,101,99,100,1000\n"
        "2024-01-03T21:00:00+00:00,100,101,99,,1000\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match=r"spy\.csv:3: valor no numérico"):
        CsvSource(path).fetch(SPY, datetime(2024, 1, 1, tzinfo=UTC), datetime(2024, 1, 5, tzinfo=UTC))


def test_csv_con_fecha_mal_escrita_dice_la_linea(tmp_path: Path) -> None:
    path = tmp_path / "spy.csv"
    path.write_text("timestamp,open,high,low,close,volume\n02/01/2024,100,101,99,100,1000\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"spy\.csv:2: timestamp no válido"):
        CsvSource(path).fetch(SPY, datetime(2024, 1, 1, tzinfo=UTC), datetime(2024, 1, 5, tzinfo=UTC))
