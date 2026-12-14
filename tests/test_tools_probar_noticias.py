"""Tests de ``tools.probar_noticias_ibkr`` con una API falsa (sin red)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from tools.probar_noticias_ibkr import Headline, main, report, run_check

T0 = datetime(2026, 12, 14, 15, 0, tzinfo=UTC)


class FakeApi:
    def __init__(self, providers: Sequence[tuple[str, str]] = (("BRFUPDN", "Analyst Actions"),)) -> None:
        self._providers = list(providers)
        self.article_calls: list[tuple[str, str]] = []

    def providers(self) -> Sequence[tuple[str, str]]:
        return self._providers

    def headlines(self, symbol: str, provider_codes: Sequence[str], count: int) -> Sequence[Headline]:
        if symbol == "MAL":
            raise ValueError("IBKR no reconoce MAL")
        return [Headline(T0, provider_codes[0], f"{symbol}-1", f"{symbol} downgraded")][:count]

    def article(self, provider: str, article_id: str) -> str:
        self.article_calls.append((provider, article_id))
        return "texto del artículo"


def test_run_check_collects_headlines_and_errors() -> None:
    api = FakeApi()
    check = run_check(api, ["AAPL", "MAL"], 5)
    assert check.ok
    assert check.symbols[0].headlines[0].text == "AAPL downgraded"
    assert "MAL" in check.symbols[1].error
    assert api.article_calls == [("BRFUPDN", "AAPL-1")]
    assert check.article_sample == "texto del artículo"


def test_no_providers_is_not_ok_and_explains() -> None:
    check = run_check(FakeApi(providers=()), ["AAPL"], 5)
    assert not check.ok
    assert "proveedores" in check.notes[0]
    assert "sin noticias" in report(check, T0)


def test_main_writes_report(tmp_path: Path) -> None:
    code = main(["--simbolos", "spy", "--salida", str(tmp_path)], api=FakeApi())
    assert code == 0
    text = next(tmp_path.glob("noticias_ibkr_*.md")).read_text(encoding="utf-8")
    assert "SPY downgraded" in text and "BRFUPDN 1" in text


def test_main_rejects_bad_count(tmp_path: Path) -> None:
    assert main(["--titulares", "0", "--salida", str(tmp_path)], api=FakeApi()) == 2
