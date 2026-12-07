"""Tests de ``events.put_call`` (bloque C14): put/call alto → evento de miedo; sin leer el futuro; sin red."""

from __future__ import annotations

import io
import urllib.request
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
import yaml

from core.config import CONFIG_DIR
from core.contracts import Direction, MarketEvent
from core.interfaces import EventSource
from events.put_call import (
    CATEGORY,
    CboeCsvClient,
    PutCallEventSource,
    PutCallParams,
    PutCallPoint,
    PutCallUnavailable,
    known_at,
    load_put_call_params,
    parse_cboe_csv,
)

PARAMS: dict[str, Any] = {
    "smoothing_days": 5,
    "high_percentile": 0.90,
    "percentile_window": 252,
    "min_history": 60,
    "max_staleness_days": 5,
    "max_impact": 0.3,
    "confidence": 0.3,
    "cache_chunk_days": 90,
    "cache_refresh_days": 7,
}
START = date(2025, 1, 6)  # lunes


class FakeClient:
    """Cliente falso: devuelve TODOS los puntos (sin filtrar) y cuenta las llamadas."""

    def __init__(self, points: Sequence[PutCallPoint] = (), error: Exception | None = None) -> None:
        self.points = list(points)
        self.error = error
        self.calls = 0

    def put_call(self, start: date, end: date) -> Sequence[PutCallPoint]:
        self.calls += 1
        if self.error:
            raise self.error
        return self.points


def business_days(start: date, count: int) -> list[date]:
    out: list[date] = []
    day = start
    while len(out) < count:
        if day.weekday() < 5:
            out.append(day)
        day += timedelta(days=1)
    return out


def series(ratios: Sequence[float], start: date = START) -> list[PutCallPoint]:
    return [PutCallPoint(d, r) for d, r in zip(business_days(start, len(ratios)), ratios, strict=True)]


def calm(n: int = 300) -> list[float]:
    """Ratio tranquilo con ruido determinista entre 0,60 y 0,80."""
    return [0.70 + 0.10 * (((i * 37) % 11) - 5) / 5 for i in range(n)]


def src(points: Sequence[PutCallPoint], **over: Any) -> PutCallEventSource:
    return PutCallEventSource(FakeClient(points), {**PARAMS, **over})


def after(point: PutCallPoint) -> datetime:
    return known_at(point.day) + timedelta(hours=1)


def only(events: Any) -> MarketEvent:
    assert len(events) == 1
    return events[0]  # type: ignore[no-any-return]


def test_cumple_event_source_y_config_de_ejemplo() -> None:
    source: EventSource = PutCallEventSource(FakeClient())
    assert isinstance(source, PutCallEventSource)
    assert source.params == load_put_call_params()
    example = yaml.safe_load((CONFIG_DIR / "events.example.yaml").read_text(encoding="utf-8"))
    assert PutCallParams.from_mapping(example["put_call_v1"]) == PutCallParams.from_mapping(PARAMS)


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"smoothing_days": 0}, "smoothing_days"),
        ({"high_percentile": 1.0}, "high_percentile"),
        ({"percentile_window": 1}, "percentile_window"),
        ({"min_history": 500}, "min_history"),
        ({"max_staleness_days": 0}, "max_staleness_days"),
        ({"max_impact": 2}, "max_impact"),
        ({"confidence": float("nan")}, "finito"),
        ({"smoothing_days": 1.5}, "entero"),
        ({"cache_chunk_days": 0}, "cache_chunk_days"),
    ],
)
def test_parametros_invalidos(override: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        PutCallParams.from_mapping({**PARAMS, **override})


def test_falta_un_parametro_y_as_of_sin_zona() -> None:
    with pytest.raises(ValueError, match="faltan parámetros max_impact"):
        PutCallEventSource(FakeClient(), {k: v for k, v in PARAMS.items() if k != "max_impact"})
    with pytest.raises(ValueError, match="zona horaria"):
        src(series(calm())).events(as_of=datetime(2026, 1, 1))


def test_ratio_normal_no_da_evento() -> None:
    points = series(calm())
    assert src(points).events(as_of=after(points[-1])) == []


def test_ratio_alto_da_evento_de_miedo_flat() -> None:
    ratios = calm() + [1.4] * 5
    points = series(ratios)
    event = only(src(points).events(as_of=after(points[-1])))
    assert event.category == CATEGORY == "miedo"
    assert event.expected_direction is Direction.FLAT
    assert event.instruments == ()
    assert event.event_id == f"miedo:put_call:{points[-1].day.isoformat()}"
    assert event.detected_at == known_at(points[-1].day)
    assert 0 < event.impact <= 0.3 and event.confidence == 0.3  # peso bajo
    assert 0 <= event.urgency <= 1
    assert "Put/call alto" in event.summary


def test_impacto_crece_con_lo_extremo_del_percentil() -> None:
    base = calm()
    hi = series(base + [5.0] * 5)
    mild = series(base + [0.795] * 5)  # justo en la zona alta de la serie tranquila (máx. 0,80)
    e_hi = only(src(hi).events(as_of=after(hi[-1])))
    e_mild = only(src(mild).events(as_of=after(mild[-1])))
    assert e_hi.impact >= e_mild.impact
    assert e_hi.urgency == 1.0


def test_sin_historia_suficiente_es_neutral() -> None:
    points = series([0.7] * 20 + [2.0] * 5)
    assert src(points).events(as_of=after(points[-1])) == []


def test_dato_del_dia_no_se_conoce_antes_de_la_medianoche_siguiente() -> None:
    points = series(calm() + [3.0] * 5)
    last = points[-1]
    source = src(points)
    early = source.events(as_of=known_at(last.day) - timedelta(seconds=1))
    assert all(e.detected_at < known_at(last.day) for e in early)  # lo que salga usa datos anteriores
    assert not any(e.event_id.endswith(last.day.isoformat()) for e in early)
    assert len(source.events(as_of=known_at(last.day))) == 1


def test_no_mira_al_futuro_resultado_igual_con_o_sin_datos_posteriores() -> None:
    full = series(calm() + [1.4] * 8)
    cut = full[:-3]
    as_of = after(cut[-1])
    assert src(full).events(as_of=as_of) == src(cut).events(as_of=as_of)


def test_nunca_detected_at_posterior_a_as_of() -> None:
    points = series(calm(280) + [1.5] * 6 + calm(20))
    source = src(points)
    t = known_at(points[200].day)
    while t < known_at(points[-1].day) + timedelta(days=8):
        for event in source.events(as_of=t):
            assert event.detected_at <= t
        t += timedelta(hours=11)


def test_dato_viejo_o_corrupto_es_neutral() -> None:
    points = series(calm() + [1.5] * 5)
    assert src(points).events(as_of=known_at(points[-1].day) + timedelta(days=10)) == []
    bad = series(calm() + [float("nan"), -1.0, 0.0, float("inf")])
    assert src(bad).events(as_of=after(bad[-1])) == []
    assert src([]).events(as_of=datetime(2026, 1, 1, tzinfo=UTC)) == []


def test_cliente_caido_es_neutral_y_no_se_esconden_bugs() -> None:
    points = series(calm() + [1.5] * 5)
    assert PutCallEventSource(FakeClient(error=PutCallUnavailable("x")), PARAMS).events(as_of=after(points[-1])) == []
    with pytest.raises(RuntimeError):
        PutCallEventSource(FakeClient(error=RuntimeError("bug")), PARAMS).events(as_of=after(points[-1]))


def test_cache_cuenta_llamadas() -> None:
    points = series(calm() + [1.5] * 5)
    client = FakeClient(points)
    source = PutCallEventSource(client, PARAMS)
    t = known_at(points[-30].day)
    for _ in range(100):  # 100 pasos de backtest dentro de la misma semana
        source.events(as_of=t)
        t += timedelta(hours=1)
    assert client.calls == source.fetches <= 6  # unos pocos bloques, no 100 llamadas
    before = client.calls
    source.events(as_of=t)
    assert client.calls == before


# --- Cboe: lectura del CSV y cliente --------------------------------------------------------------------

CSV = """Cboe Equity Put/Call Ratio
Aviso legal
DATE,CALL,PUT,TOTAL,P/C Ratio
11/01/2006,976510,623929,1600439,0.64
11/02/2006,x,y,z,
11/03/2006,500,600,1100,
not-a-date,1,1,2,0.5
2019-10-04,100,80,180,0.80
"""


def test_parse_cboe_csv() -> None:
    points = parse_cboe_csv(CSV)
    assert [(p.day, round(p.ratio, 2)) for p in points] == [
        (date(2006, 11, 1), 0.64),
        (date(2006, 11, 3), 1.2),  # sin P/C Ratio: PUT / CALL
        (date(2019, 10, 4), 0.8),
    ]
    with pytest.raises(PutCallUnavailable):
        parse_cboe_csv("nada util")


class FakeResponse(io.BytesIO):
    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def test_cliente_cboe_con_urlopen_falso(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: FakeResponse(CSV.encode()))
    points = CboeCsvClient().put_call(date(2006, 11, 1), date(2006, 12, 31))
    assert [p.day for p in points] == [date(2006, 11, 1), date(2006, 11, 3)]
    with pytest.raises(ValueError, match="https"):
        CboeCsvClient("http://x")


def test_cliente_cboe_sin_red(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(request: urllib.request.Request, timeout: float) -> FakeResponse:
        raise TimeoutError

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(PutCallUnavailable):
        CboeCsvClient().put_call(date(2006, 1, 1), date(2006, 2, 1))
