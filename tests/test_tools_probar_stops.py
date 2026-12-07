"""S15b: script de prueba de stops en IBKR paper, con cliente falso (sin red)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from execution.ibkr_client import OrderStatus
from tests.helpers_execution import FakeIbkrClient, make_settings
from tools.probar_stops_ibkr import REF_PREFIX, main, report, run_checks


def client() -> FakeIbkrClient:
    c = FakeIbkrClient()
    c.prices["CRYPTO:BTC:USD"] = 60_000.0
    return c


def test_envia_trail_y_stp_lmt_lejos_y_los_cancela() -> None:
    c = client()
    results = run_checks(c, make_settings(), sleep=lambda s: None)
    assert [r.order_type for r in results] == ["TRAIL", "STP LMT"]
    assert all(r.ok for r in results)
    trail, stplmt = c.placed
    assert trail.trailing_percent == 50.0 and trail.tif == "GTC" and trail.quantity == 1.0
    assert stplmt.stop_price == pytest.approx(90_000.0) and stplmt.limit_price is not None
    assert stplmt.limit_price > 90_000.0  # compra: el límite por encima del disparo
    assert all(r.order_ref.startswith(REF_PREFIX) for r in c.placed)
    assert len(c.cancel_requests) == 2


def test_rechazo_de_ibkr_queda_en_el_informe() -> None:
    c = client()
    original = c.place_order

    def place(request):  # type: ignore[no-untyped-def]
        oid = original(request)
        if request.order_type == "TRAIL":
            c.finish(request.order_ref, OrderStatus.REJECTED, "Error 387: tipo de orden no soportado")
        return oid

    c.place_order = place  # type: ignore[method-assign]
    results = run_checks(c, make_settings(), sleep=lambda s: None)
    assert not results[0].ok and "387" in results[0].detail
    assert results[1].ok
    assert "HAY PROBLEMAS" in report(results, datetime(2026, 12, 7, tzinfo=UTC))


def test_cuenta_real_se_rechaza() -> None:
    c = client()
    c.accounts = ["U1234567"]
    with pytest.raises(RuntimeError, match="no es paper"):
        run_checks(c, make_settings(), sleep=lambda s: None)
    assert not c.placed


def test_main_guarda_el_informe(tmp_path: Path) -> None:
    c = client()
    code = main(["--salida", str(tmp_path)], client=c)
    assert code == 0
    files = list(tmp_path.glob("S15b_*.md"))
    assert len(files) == 1 and "TODO BIEN" in files[0].read_text(encoding="utf-8")
    assert not c.connected


def test_sin_precio_de_ibkr_usa_el_ultimo_cierre_guardado() -> None:
    c = FakeIbkrClient()  # IBKR no da precio (p. ej. error 10197)
    results = run_checks(c, make_settings(), sleep=lambda s: None, fallback=lambda inst: 50_000.0)
    assert all(r.ok for r in results)
    assert c.placed[1].stop_price == pytest.approx(75_000.0)


def test_stp_lmt_en_una_accion_y_precio_a_mano() -> None:
    c = FakeIbkrClient()
    run_checks(c, make_settings(), sleep=lambda s: None, stplmt_stock="AAPL", manual_price=200.0)
    stplmt = c.placed[1]
    assert stplmt.contract.symbol == "AAPL" and stplmt.quantity == 1.0
    assert stplmt.stop_price == pytest.approx(300.0)


def test_sin_ningun_precio_lo_explica_y_no_envia_nada() -> None:
    c = FakeIbkrClient()
    with pytest.raises(RuntimeError, match="10197"):
        run_checks(c, make_settings(), sleep=lambda s: None, fallback=lambda inst: None)
    assert not c.placed
