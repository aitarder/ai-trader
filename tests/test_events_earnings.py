"""Tests de ``events.earnings`` (bloque C10): evento dentro de la ventana, nada fuera, sin leer el futuro."""

from __future__ import annotations

import io
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
import yaml

from core.config import CONFIG_DIR
from core.contracts import AssetClass, Direction, Instrument, MarketEvent
from core.interfaces import EventSource
from events.earnings import (
    CATEGORY,
    CalendarUnavailable,
    EarningsEventSource,
    EarningsParams,
    FinnhubClient,
    load_earnings_params,
)

PARAMS: dict[str, Any] = {
    "known_days_before": 5,
    "window_sessions_after": 1,
    "impact": 0.6,
    "confidence": 0.5,
    "api_key_env": "FINNHUB_API_KEY",
}
AAPL = Instrument("AAPL", AssetClass.STOCK)
MSFT = Instrument("MSFT", AssetClass.STOCK)
RELEASE = date(2026, 1, 29)  # jueves
# 5 sesiones antes = jueves 22 → conocida desde las 00:00 UTC del viernes 23.
KNOWN = datetime(2026, 1, 23, 0, 0, tzinfo=UTC)


class FakeClient:
    """Cliente falso: devuelve las filas dadas (sin filtrar por fechas) y cuenta las llamadas."""

    def __init__(self, rows: Sequence[Mapping[str, Any]] = (), error: Exception | None = None) -> None:
        self.rows = list(rows)
        self.error = error
        self.calls: list[tuple[str, date, date]] = []

    def earnings_calendar(self, symbol: str, start: date, end: date) -> Sequence[Mapping[str, Any]]:
        self.calls.append((symbol, start, end))
        if self.error:
            raise self.error
        return self.rows


def row(symbol: str = "AAPL", day: date = RELEASE, **extra: Any) -> dict[str, Any]:
    return {"symbol": symbol, "date": day.isoformat(), "hour": "amc", "epsActual": 9.99, **extra}


def source(rows: Sequence[Mapping[str, Any]], instruments: Sequence[Instrument] = (AAPL,), **over: Any) -> Any:
    return EarningsEventSource(FakeClient(rows), instruments, {**PARAMS, **over})


def at(day: date, hour: int = 12) -> datetime:
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=UTC)


def only(events: Any) -> MarketEvent:
    assert len(events) == 1
    assert isinstance(events[0], MarketEvent)
    return events[0]


# --- Contrato y configuración ----------------------------------------------------------------------------


def test_cumple_event_source_y_lee_la_config_de_ejemplo() -> None:
    src: EventSource = EarningsEventSource(FakeClient(), [AAPL])  # mypy comprueba el protocolo
    assert isinstance(src, EarningsEventSource)
    assert src.params == load_earnings_params()
    example = yaml.safe_load((CONFIG_DIR / "events.example.yaml").read_text(encoding="utf-8"))
    assert EarningsParams.from_mapping(example["earnings_v1"]) == EarningsParams.from_mapping(PARAMS)
    assert example["earnings_v1"]["known_days_before"] == 5


@pytest.mark.parametrize(
    ("override", "message"),
    [
        ({"known_days_before": 0}, "known_days_before"),
        ({"window_sessions_after": -1}, "window_sessions_after"),
        ({"impact": 1.5}, "impact"),
        ({"confidence": float("nan")}, "finito"),
        ({"known_days_before": 2.5}, "entero"),
        ({"impact": True}, "número"),
        ({"api_key_env": ""}, "api_key_env"),
    ],
)
def test_parametros_invalidos_fallan_con_mensaje(override: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        EarningsParams.from_mapping({**PARAMS, **override})


def test_falta_un_parametro() -> None:
    raw = {k: v for k, v in PARAMS.items() if k != "impact"}
    with pytest.raises(ValueError, match="faltan parámetros impact"):
        EarningsEventSource(FakeClient(), [AAPL], raw)


def test_as_of_sin_zona_horaria_falla() -> None:
    with pytest.raises(ValueError, match="zona horaria"):
        source([row()]).events(as_of=datetime(2026, 1, 28, 12, 0))


# --- Ventana: dentro sí, fuera no ----------------------------------------------------------------------


def test_evento_dentro_de_la_ventana() -> None:
    event = only(source([row()]).events(as_of=at(date(2026, 1, 27))))
    assert event.category == CATEGORY == "resultados"
    assert event.event_id == "resultados:AAPL:2026-01-29"
    assert event.instruments == (AAPL,)
    assert event.expected_direction is Direction.FLAT
    assert (event.impact, event.confidence) == (0.6, 0.5)
    assert event.detected_at == KNOWN
    assert "AAPL" in event.summary and "2026-01-29" in event.summary and "después del cierre" in event.summary


def test_nada_antes_de_conocerse_la_fecha() -> None:
    src = source([row()])
    assert src.events(as_of=KNOWN - timedelta(seconds=1)) == []
    assert src.events(as_of=at(date(2026, 1, 12))) == []
    assert len(src.events(as_of=KNOWN)) == 1  # justo al conocerse sí


def test_nunca_detected_at_posterior_a_as_of() -> None:
    src = source([row()])
    t = datetime(2026, 1, 15, tzinfo=UTC)
    while t < datetime(2026, 2, 10, tzinfo=UTC):
        for event in src.events(as_of=t):
            assert event.detected_at <= t
        t += timedelta(hours=7)


def test_fin_de_semana_cuenta_como_sesiones_laborables() -> None:
    # Presentación el lunes 2 de febrero: 5 sesiones antes = lunes 26 → conocida desde el martes 27 a las 00:00.
    src = source([row(day=date(2026, 2, 2))])
    assert src.events(as_of=datetime(2026, 1, 26, 23, 59, tzinfo=UTC)) == []
    assert only(src.events(as_of=datetime(2026, 1, 27, 0, 0, tzinfo=UTC))).detected_at == datetime(
        2026, 1, 27, tzinfo=UTC
    )


def test_ventana_posterior_una_sesion() -> None:
    src = source([row()])  # jueves 29, window_sessions_after = 1 → activo todo el viernes 30
    assert len(src.events(as_of=at(RELEASE, 23))) == 1
    assert len(src.events(as_of=at(date(2026, 1, 30), 23))) == 1
    assert src.events(as_of=datetime(2026, 1, 31, 0, 0, tzinfo=UTC)) == []
    assert src.events(as_of=at(date(2026, 2, 5))) == []


def test_sin_ventana_posterior_acaba_el_dia_de_la_presentacion() -> None:
    src = source([row()], window_sessions_after=0)
    assert len(src.events(as_of=at(RELEASE, 23))) == 1
    assert src.events(as_of=at(date(2026, 1, 30))) == []


def test_ventana_posterior_salta_fin_de_semana() -> None:
    src = source([row(day=date(2026, 1, 30))])  # viernes; la sesión siguiente es el lunes 2
    assert len(src.events(as_of=at(date(2026, 2, 1)))) == 1  # domingo
    assert len(src.events(as_of=at(date(2026, 2, 2), 23))) == 1
    assert src.events(as_of=at(date(2026, 2, 3))) == []


# --- Urgencia ------------------------------------------------------------------------------------------


def test_urgencia_sube_al_acercarse_la_fecha() -> None:
    src = source([row()])
    values = [only(src.events(as_of=at(d))).urgency for d in (date(2026, 1, 23), date(2026, 1, 26), date(2026, 1, 28))]
    assert values == pytest.approx([0.2, 0.4, 0.8])  # faltan 4, 3, 1 sesiones → 1 − n/5
    assert only(src.events(as_of=at(RELEASE))).urgency == 1.0
    assert only(src.events(as_of=at(date(2026, 1, 30)))).urgency == 1.0  # reacción: máxima
    assert values == sorted(values)


def test_urgencia_con_known_days_before_distinto() -> None:
    src = source([row()], known_days_before=2)
    assert src.events(as_of=at(date(2026, 1, 26))) == []  # aún no conocida
    assert only(src.events(as_of=at(date(2026, 1, 28)))).urgency == 0.5


# --- Varias acciones, filas raras ---------------------------------------------------------------------


def test_varias_publicaciones_y_acciones() -> None:
    later = RELEASE + timedelta(days=1)
    src = source([row(), row("MSFT", later), row(day=date(2026, 4, 30))], [AAPL, MSFT])
    events = src.events(as_of=at(date(2026, 1, 28)))
    assert [e.event_id for e in events] == ["resultados:AAPL:2026-01-29", "resultados:MSFT:2026-01-30"]
    assert [e.instruments for e in events] == [(AAPL,), (MSFT,)]


def test_misma_llamada_mismo_resultado() -> None:
    src = source([row()])
    t = at(date(2026, 1, 28))
    assert src.events(as_of=t) == src.events(as_of=t)


def test_solo_acciones() -> None:
    etf = Instrument("SPY", AssetClass.ETF)
    btc = Instrument("BTC-USD", AssetClass.CRYPTO)
    client = FakeClient([row("SPY"), row("BTC-USD")])
    src = EarningsEventSource(client, [etf, btc], PARAMS)
    assert src.events(as_of=at(date(2026, 1, 28))) == []
    assert client.calls == []


def test_filas_defectuosas_se_ignoran() -> None:
    rows: list[dict[str, Any]] = [
        {"symbol": "AAPL"},  # sin fecha
        {"symbol": "AAPL", "date": "no-es-fecha"},
        {"symbol": "AAPL", "date": None},
        {"symbol": "AAPL", "date": 20260129},
        {"symbol": "OTRA", "date": RELEASE.isoformat()},  # símbolo distinto
        row(),
        row(hour="bmo"),  # duplicada
    ]
    client = FakeClient(rows)
    event = only(EarningsEventSource(client, [AAPL], PARAMS).events(as_of=at(date(2026, 1, 28))))
    assert event.event_id == "resultados:AAPL:2026-01-29"


def test_hora_desconocida_no_rompe() -> None:
    event = only(source([row(hour="")]).events(as_of=at(date(2026, 1, 28))))
    assert "después del cierre" not in event.summary and "antes de la apertura" not in event.summary


def test_no_usa_el_bpa_real() -> None:
    # La sorpresa no existe antes de publicar: el impacto es fijo aunque el calendario traiga el BPA real.
    a = only(source([row(epsActual=100.0, epsEstimate=1.0)]).events(as_of=at(date(2026, 1, 28))))
    b = only(source([row(epsActual=None, epsEstimate=None)]).events(as_of=at(date(2026, 1, 28))))
    assert (a.impact, a.expected_direction) == (b.impact, b.expected_direction)


# --- Datos que faltan ----------------------------------------------------------------------------------


def test_calendario_no_disponible_es_neutral() -> None:
    client = FakeClient(error=CalendarUnavailable("sin red"))
    assert EarningsEventSource(client, [AAPL], PARAMS).events(as_of=at(date(2026, 1, 28))) == []
    assert len(client.calls) == 1


def test_error_inesperado_del_cliente_no_se_esconde() -> None:
    client = FakeClient(error=RuntimeError("bug"))
    with pytest.raises(RuntimeError):
        EarningsEventSource(client, [AAPL], PARAMS).events(as_of=at(date(2026, 1, 28)))


def test_rango_pedido_cubre_la_ventana() -> None:
    client = FakeClient([row()])
    EarningsEventSource(client, [AAPL], PARAMS).events(as_of=at(date(2026, 1, 28)))
    _, start, end = client.calls[0]
    assert start <= date(2026, 1, 28) - timedelta(days=3)
    assert end >= date(2026, 1, 28) + timedelta(days=7)


def test_cache_pide_el_calendario_una_vez_por_bloque() -> None:
    client = FakeClient([row()])
    src = EarningsEventSource(client, [AAPL, MSFT], PARAMS)
    t = datetime(2026, 1, 10, tzinfo=UTC)
    while t < datetime(2026, 1, 17, tzinfo=UTC):  # una semana de pasos de backtest
        src.events(as_of=t)
        t += timedelta(hours=1)
    first = len(client.calls)
    assert first <= 4  # como mucho 2 bloques por acción, no una llamada por paso (168 pasos)
    src.events(as_of=at(date(2026, 1, 15)))
    assert len(client.calls) == first  # dentro de la ventana de refresco → sin llamadas nuevas
    assert src.events(as_of=at(date(2026, 1, 15))) == []  # (aún no se conoce la fecha del 29)


def test_cache_se_refresca_pasados_los_dias_y_no_guarda_errores() -> None:
    client = FakeClient([row()])
    src = EarningsEventSource(client, [AAPL], {**PARAMS, "cache_refresh_days": 3})
    src.events(as_of=at(date(2026, 1, 20)))
    n = len(client.calls)
    src.events(as_of=at(date(2026, 1, 22)))
    assert len(client.calls) == n
    src.events(as_of=at(date(2026, 1, 28)))  # > 3 días → se vuelve a pedir
    assert len(client.calls) > n
    failing = FakeClient(error=CalendarUnavailable("x"))
    src2 = EarningsEventSource(failing, [AAPL], PARAMS)
    src2.events(as_of=at(date(2026, 1, 28)))
    failing.error = None
    failing.rows = [row()]
    assert len(src2.events(as_of=at(date(2026, 1, 28)))) == 1  # el fallo no quedó en la caché


def test_cache_params_invalidos() -> None:
    with pytest.raises(ValueError, match="cache_chunk_days"):
        EarningsParams.from_mapping({**PARAMS, "cache_chunk_days": 0})
    with pytest.raises(ValueError, match="cache_refresh_days"):
        EarningsParams.from_mapping({**PARAMS, "cache_refresh_days": 0})


# --- FinnhubClient (sin red: urlopen falso) --------------------------------------------------------------


class FakeResponse(io.BytesIO):
    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()


def test_clave_desde_entorno(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FINNHUB_API_KEY", raising=False)
    with pytest.raises(ValueError, match="FINNHUB_API_KEY"):
        FinnhubClient.from_env()
    monkeypatch.setenv("FINNHUB_API_KEY", "  secreta  ")
    assert isinstance(FinnhubClient.from_env(), FinnhubClient)
    with pytest.raises(ValueError, match="clave"):
        FinnhubClient("")
    with pytest.raises(ValueError, match="https"):
        FinnhubClient("k", base_url="http://finnhub.io")


def test_finnhub_pide_con_cabecera_y_parsea(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_urlopen(request: urllib.request.Request, timeout: float) -> FakeResponse:
        seen["url"], seen["headers"], seen["timeout"] = request.full_url, dict(request.header_items()), timeout
        return FakeResponse(b'{"earningsCalendar": [{"symbol": "AAPL", "date": "2026-01-29", "hour": "amc"}, 7]}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    rows = FinnhubClient("secreta").earnings_calendar("AAPL", date(2026, 1, 20), date(2026, 2, 5))
    assert rows == [{"symbol": "AAPL", "date": "2026-01-29", "hour": "amc"}]
    assert "secreta" not in seen["url"]  # la clave no va en la URL
    assert seen["headers"]["X-finnhub-token"] == "secreta"
    assert "symbol=AAPL" in seen["url"] and "from=2026-01-20" in seen["url"] and "to=2026-02-05" in seen["url"]


@pytest.mark.parametrize(
    "failure",
    [
        urllib.error.HTTPError("https://x", 429, "limit", None, None),  # type: ignore[arg-type]
        urllib.error.URLError("sin red"),
        TimeoutError(),
    ],
)
def test_finnhub_errores_de_red_son_calendar_unavailable(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    def boom(request: urllib.request.Request, timeout: float) -> FakeResponse:
        raise failure

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(CalendarUnavailable) as info:
        FinnhubClient("secreta").earnings_calendar("AAPL", date(2026, 1, 20), date(2026, 2, 5))
    assert "secreta" not in str(info.value)


@pytest.mark.parametrize("body", [b"no json", b"[]", b'{"otra": 1}'])
def test_finnhub_respuesta_ilegible(monkeypatch: pytest.MonkeyPatch, body: bytes) -> None:
    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: FakeResponse(body))
    with pytest.raises(CalendarUnavailable):
        FinnhubClient("k").earnings_calendar("AAPL", date(2026, 1, 20), date(2026, 2, 5))
