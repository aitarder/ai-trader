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
