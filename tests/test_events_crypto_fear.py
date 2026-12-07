"""Tests de ``events.crypto_fear`` (bloque C14): Fear & Greed cripto → evento solo para cripto; sin red."""

from __future__ import annotations

import io
import urllib.error
import urllib.request
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import yaml

from core.config import CONFIG_DIR
from core.contracts import AssetClass, Direction, Instrument, MarketEvent
from core.interfaces import EventSource
from events.crypto_fear import (
    ATTRIBUTION,
    CATEGORY,
    AlternativeMeClient,
    CryptoFearEventSource,
    CryptoFearParams,
    FearGreedPoint,
    FearGreedUnavailable,
    load_crypto_fear_params,
    parse_fng_response,
)

PARAMS: dict[str, Any] = {
    "extreme_fear_level": 20,
    "full_drop": 30,
    "known_lag_hours": 24,
    "max_staleness_days": 3,
    "confidence": 0.5,
    "cache_refresh_hours": 6,
    "attribution": "Fear & Greed Index: alternative.me",
}
BTC = Instrument("BTC-USD", AssetClass.CRYPTO)
ETH = Instrument("ETH-USD", AssetClass.CRYPTO)
AAPL = Instrument("AAPL", AssetClass.STOCK)
DAY0 = datetime(2026, 3, 1, tzinfo=UTC)


class FakeClient:
    def __init__(self, points: Sequence[FearGreedPoint] = (), error: Exception | None = None) -> None:
        self.points = list(points)
        self.error = error
        self.calls = 0

    def history(self) -> Sequence[FearGreedPoint]:
        self.calls += 1
        if self.error:
            raise self.error
        return self.points


def pts(values: Sequence[float]) -> list[FearGreedPoint]:
    return [FearGreedPoint(DAY0 + timedelta(days=i), v) for i, v in enumerate(values)]


def make(values: Sequence[float], instruments: Sequence[Instrument] = (BTC,), **over: Any) -> CryptoFearEventSource:
    return CryptoFearEventSource(FakeClient(pts(values)), instruments, {**PARAMS, **over})


def at_day(i: int, hours: float = 25) -> datetime:
    """Momento tras conocerse el valor del día ``i`` (timestamp + 25 h)."""
    return DAY0 + timedelta(days=i, hours=hours)


def only(events: Any) -> MarketEvent:
    assert len(events) == 1
    return events[0]  # type: ignore[no-any-return]


def test_cumple_event_source_y_config_de_ejemplo() -> None:
    source: EventSource = CryptoFearEventSource(FakeClient(), [BTC])
    assert isinstance(source, CryptoFearEventSource)
    assert source.params == load_crypto_fear_params()
    example = yaml.safe_load((CONFIG_DIR / "events.example.yaml").read_text(encoding="utf-8"))
    assert CryptoFearParams.from_mapping(example["crypto_fear_v1"]) == CryptoFearParams.from_mapping(PARAMS)
    assert example["crypto_fear_v1"]["attribution"] == ATTRIBUTION


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"extreme_fear_level": 0}, "extreme_fear_level"),
        ({"extreme_fear_level": 100}, "extreme_fear_level"),
        ({"full_drop": 0}, "full_drop"),
        ({"known_lag_hours": -1}, "known_lag_hours"),
        ({"max_staleness_days": 0}, "max_staleness_days"),
        ({"confidence": 2}, "confidence"),
        ({"cache_refresh_hours": 0}, "cache_refresh_hours"),
        ({"attribution": "  "}, "attribution"),
        ({"confidence": float("inf")}, "finito"),
        ({"full_drop": True}, "número"),
    ],
)
def test_parametros_invalidos(override: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        CryptoFearParams.from_mapping({**PARAMS, **override})


def test_falta_parametro_y_as_of_sin_zona() -> None:
    with pytest.raises(ValueError, match="faltan parámetros attribution"):
        CryptoFearEventSource(FakeClient(), [BTC], {k: v for k, v in PARAMS.items() if k != "attribution"})
    with pytest.raises(ValueError, match="zona horaria"):
        make([10]).events(as_of=datetime(2026, 3, 3))


def test_miedo_extremo_da_evento_solo_para_cripto() -> None:
    source = make([50, 40, 12], [BTC, ETH, AAPL])
    event = only(source.events(as_of=at_day(2)))
    assert event.category == CATEGORY == "miedo"
    assert event.expected_direction is Direction.FLAT
    assert event.instruments == (BTC, ETH)  # la acción se descarta
    assert event.event_id == "miedo:alternative.me:2026-03-03"
    assert event.detected_at == DAY0 + timedelta(days=3)  # timestamp + 24 h
    assert event.impact == pytest.approx(0.5 + 0.5 * 8 / 20)
    assert event.urgency == pytest.approx(min(1.0, 28 / 30))
    assert event.confidence == 0.5


def test_atribucion_en_cada_evento() -> None:
    assert ATTRIBUTION in only(make([10]).events(as_of=at_day(0))).summary


def test_sin_cripto_o_sin_miedo_no_hay_evento() -> None:
    assert make([10], [AAPL]).events(as_of=at_day(0)) == []
    assert make([50, 30, 21]).events(as_of=at_day(2)) == []  # 21 > 20
    assert len(make([20]).events(as_of=at_day(0))) == 1  # justo en el umbral


def test_sin_valor_previo_urgencia_es_impacto() -> None:
    event = only(make([0]).events(as_of=at_day(0)))
    assert event.impact == 1.0 and event.urgency == 1.0


def test_no_se_conoce_antes_de_timestamp_mas_lag() -> None:
    source = make([50, 10])
    just_before = DAY0 + timedelta(days=1, hours=24) - timedelta(seconds=1)
    assert source.events(as_of=just_before) == []  # el 10 aún no se conoce; el 50 no es miedo
    assert len(source.events(as_of=just_before + timedelta(seconds=1))) == 1


def test_no_mira_al_futuro() -> None:
    full = make([50, 15, 10, 8])
    cut = make([50, 15])
    as_of = at_day(1)
    assert full.events(as_of=as_of) == cut.events(as_of=as_of)
    t = DAY0
    while t < DAY0 + timedelta(days=6):
        for e in full.events(as_of=t):
            assert e.detected_at <= t
        t += timedelta(hours=5)


def test_dato_viejo_o_corrupto_o_vacio_es_neutral() -> None:
    assert make([10]).events(as_of=at_day(0) + timedelta(days=4)) == []
    assert make([150, -5]).events(as_of=at_day(1)) == []
    assert CryptoFearEventSource(FakeClient(), [BTC], PARAMS).events(as_of=DAY0) == []


def test_cliente_caido_neutral_y_se_reintenta() -> None:
    client = FakeClient(error=FearGreedUnavailable("sin red"))
    source = CryptoFearEventSource(client, [BTC], PARAMS)
    assert source.events(as_of=at_day(0)) == []
    client.error, client.points = None, pts([10])  # el fallo no quedó guardado
    assert len(source.events(as_of=at_day(0))) == 1
    with pytest.raises(RuntimeError):
        CryptoFearEventSource(FakeClient(error=RuntimeError("bug")), [BTC], PARAMS).events(as_of=at_day(0))


def test_cache_backtest_una_sola_descarga() -> None:
    client = FakeClient(pts([50] * 40 + [10] * 5))
    source = CryptoFearEventSource(client, [BTC], PARAMS)
    t = at_day(0)
    for _ in range(500):  # histórico entero guardado → nunca vuelve a pedir
        source.events(as_of=t)
        t += timedelta(hours=1)
    assert client.calls == source.fetches == 1


def test_cache_en_vivo_refresca_cuando_el_ultimo_valor_es_viejo() -> None:
    client = FakeClient(pts([50]))
    source = CryptoFearEventSource(client, [BTC], PARAMS)
    source.events(as_of=at_day(0))
    source.events(as_of=at_day(0, 30))  # último valor aún reciente (< 48 h) → sin llamada
    assert client.calls == 1
    client.points = pts([50, 40, 30, 10])
    assert len(source.events(as_of=at_day(3))) == 1  # valor viejo y pasadas 6 h → vuelve a pedir
    assert client.calls == 2


# --- API de alternative.me ------------------------------------------------------------------------------

PAYLOAD = {
    "name": "Fear and Greed Index",
    "data": [
        {"value": "12", "value_classification": "Extreme Fear", "timestamp": "1772323200"},
        {"value": "40", "timestamp": "1772236800"},
        {"value": "x", "timestamp": "1772150400"},
        {"timestamp": "1"},
        "basura",
        {"value": "nan", "timestamp": "1772064000"},
    ],
    "metadata": {"error": None},
}


def test_parse_respuesta() -> None:
    points = parse_fng_response(PAYLOAD)
    assert [p.value for p in points] == [40.0, 12.0]  # ordenado por fecha, filas malas fuera
    assert points[0].timestamp.tzinfo is UTC
    bad_payloads: list[Any] = [{}, [], {"data": "x"}]
    for bad in bad_payloads:
        with pytest.raises(FearGreedUnavailable):
            parse_fng_response(bad)


class FakeResponse(io.BytesIO):
    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def test_cliente_real_con_urlopen_falso(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    seen: dict[str, str] = {}

    def fake(request: urllib.request.Request, timeout: float) -> FakeResponse:
        seen["url"] = request.full_url
        return FakeResponse(json.dumps(PAYLOAD).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    assert len(AlternativeMeClient().history()) == 2
    assert "api.alternative.me/fng" in seen["url"] and "limit=0" in seen["url"]
    with pytest.raises(ValueError, match="https"):
        AlternativeMeClient("http://x")


@pytest.mark.parametrize("failure", [TimeoutError(), urllib.error.URLError("x"), ValueError("json")])
def test_cliente_real_errores_son_unavailable(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    def boom(request: urllib.request.Request, timeout: float) -> FakeResponse:
        raise failure

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(FearGreedUnavailable):
        AlternativeMeClient().history()
