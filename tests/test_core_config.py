"""Tests del cargador común de configuración."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.config import load_config


def test_prefers_real_over_example(tmp_path: Path) -> None:
    (tmp_path / "x.example.yaml").write_text("a: 1\n", encoding="utf-8")
    assert load_config("x", tmp_path) == {"a": 1}
    (tmp_path / "x.yaml").write_text("a: 2\n", encoding="utf-8")
    assert load_config("x", tmp_path) == {"a": 2}


def test_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_config("nada", tmp_path)


def test_repo_risk_limits_example_loads() -> None:
    cfg = load_config("risk_limits")
    assert cfg["allow_short"] is False and "stock" in cfg["costs"]


@pytest.mark.parametrize("raw", [".nan", ".inf", "-.inf", ".NaN"])
def test_non_finite_numbers_are_rejected_anywhere(tmp_path: Path, raw: str) -> None:
    """``nan <= 0`` es falso: sin esto un ``.nan`` pasaba los validadores y envenenaba costes y límites."""
    (tmp_path / "x.yaml").write_text(f"costs:\n  stock: {{slippage: {raw}}}\nlista: [1, 2]\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"x\.yaml\.costs\.stock\.slippage"):
        load_config("x", tmp_path)
    (tmp_path / "x.yaml").write_text(f"grupos: [1.0, {raw}]\n", encoding="utf-8")
    with pytest.raises(ValueError, match=r"grupos\[1\]"):
        load_config("x", tmp_path)


def test_every_repo_config_is_finite() -> None:
    for path in sorted((Path(__file__).resolve().parents[1] / "config").glob("*.example.yaml")):
        load_config(path.name.removesuffix(".example.yaml"))
