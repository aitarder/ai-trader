"""S28: encontrar el bot por Tailscale y avisos al móvil con ntfy (sin red: Tailscale y ntfy falsos)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from product_api import notificaciones as nt
from product_api import red

STATUS: dict[str, Any] = {
    "Self": {"HostName": "mac-carlos", "TailscaleIPs": ["100.64.0.2", "fd7a::2"]},
    "Peer": {
        "a": {"HostName": "surface", "TailscaleIPs": ["100.64.0.1"], "OS": "windows", "Online": True},
        "b": {"HostName": "movil", "TailscaleIPs": ["100.64.0.3"], "OS": "iOS", "Online": True},
        "c": {"HostName": "viejo", "TailscaleIPs": ["100.64.0.9"], "OS": "linux", "Online": False},
    },
}


def test_tailscale_encuentra_solo_los_aparatos_con_ai_trader() -> None:
    probed: list[str] = []

    def prober(ip: str, port: int) -> dict[str, Any] | None:
        probed.append(ip)
        return {"app": "ai-trader", "version": "0.0.1"} if ip == "100.64.0.1" else None

    out = red.discover(STATUS, prober=prober)
    assert out["mi_ip"] == "100.64.0.2" and out["encendidos"] == 2
    assert sorted(probed) == ["100.64.0.1", "100.64.0.3"]  # el apagado no se prueba
    assert out["servidores"] == [
        {
            "nombre": "surface",
            "ip": "100.64.0.1",
            "sistema": "windows",
            "url": "http://100.64.0.1:8765",
            "version": "0.0.1",
        }
    ]
    assert out["ayuda"] is None


def test_tailscale_sin_servidor_o_apagado_explica_que_hacer() -> None:
    none = red.discover(STATUS, prober=lambda ip, port: None)
    assert none["servidores"] == [] and "--host 100.64.0.2" in none["ayuda"]
    off = red.discover(None)
    assert off["tailscale"] is False and "tailscale.com/download" in off["ayuda"]
    assert red.tailscale_status(lambda args: "no es json") is None
    assert red.tailscale_status(lambda args: json.dumps(STATUS)) == STATUS


def test_hola_es_publica_y_tailscale_pide_token(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from product_api.app import ApiSettings, create_app

    app = create_app(ApiSettings(state_dir=tmp_path, journal_path=tmp_path / "j.jsonl", token="x"))
    c = TestClient(app)
    hola = c.get("/hola")
    assert hola.status_code == 200 and set(hola.json()) == {"app", "version"}  # nada de cuentas ni usuarios
    assert c.get("/tailscale").status_code == 401
    assert c.get("/notificaciones").status_code == 401
    assert c.get("/notificaciones", headers={"Authorization": "Bearer x"}).json()["movil"] is False

    small = FastAPI()
    red.add_routes(small, [], version="9", status=lambda: STATUS, prober=lambda ip, port: None)
    assert TestClient(small).get("/tailscale").json()["encendidos"] == 2


def entries() -> list[dict[str, Any]]:
    return [
        {
            "tipo": "fill",
            "at": "2026-12-14T15:00:00+00:00",
            "simbolo": "SPY",
            "quantity": 10,
            "price": 600.5,
            "costs": 1,
        },
        {
            "tipo": "decision",
            "at": "2026-12-14T15:05:00+00:00",
            "simbolo": "QQQ",
            "verdict": {"decision": "block", "reasons": ["pérdida del día"], "proposal": {"direction": "long"}},
        },
        {
            "tipo": "decision",
            "at": "2026-12-14T15:06:00+00:00",
            "simbolo": "QQQ",
            "verdict": {"decision": "approve", "reasons": [], "proposal": {"direction": "long"}},
        },
        {"tipo": "note", "at": "2026-12-14T15:10:00+00:00", "simbolo": None, "mensaje": "Error en el paso: sin IBKR"},
        {"tipo": "note", "at": "2026-12-14T15:11:00+00:00", "simbolo": None, "mensaje": "datos: todo bien"},
    ]


def test_mensajes_de_operaciones_bloqueos_y_errores() -> None:
    msgs = nt.messages_from_entries(entries())
    assert [m.title for m in msgs] == ["Operación: Compra SPY", "Bloqueada por riesgo: QQQ", "Aviso del motor"]
    assert "pérdida del día" in msgs[1].body and msgs[2].priority == "high"


def test_cada_aviso_sale_una_vez_y_al_encender_no_llega_el_historial(tmp_path: Path) -> None:
    sent: list[nt.Message] = []
    data = entries()
    notifier = nt.Notifier(
        nt.NtfyConfig("tema-secreto-123"), lambda: data, tmp_path / "n.json", lambda c, m: sent.append(m)
    )
    notifier.prime()
    assert notifier.run_once() == 0 and sent == []
    data.append({"tipo": "fill", "at": "2026-12-14T16:00:00+00:00", "simbolo": "GLD", "quantity": -3, "price": 250})
    assert notifier.run_once() == 1 and sent[-1].title == "Operación: Venta GLD"
    assert notifier.run_once() == 0  # no se repite


def test_muchos_avisos_se_resumen_y_un_fallo_de_red_no_lanza(tmp_path: Path) -> None:
    sent: list[nt.Message] = []
    many = [
        {"tipo": "fill", "at": f"2026-12-14T15:{i:02d}:00+00:00", "simbolo": "SPY", "quantity": 1, "price": 1}
        for i in range(15)
    ]
    notifier = nt.Notifier(
        nt.NtfyConfig("tema-secreto-123"), lambda: many, tmp_path / "n.json", lambda c, m: sent.append(m)
    )
    assert notifier.run_once() == 1 and sent[0].key == "resumen" and "15 avisos" in sent[0].body

    def broken(c: nt.NtfyConfig, m: nt.Message) -> None:
        raise OSError("sin red")

    many.append({"tipo": "fill", "at": "2026-12-14T17:00:00+00:00", "simbolo": "SPY", "quantity": 1, "price": 1})
    failing = nt.Notifier(nt.NtfyConfig("tema-secreto-123"), lambda: many, tmp_path / "n.json", broken)
    assert failing.run_once() == 0 and failing.last_error and "sin red" in failing.last_error


def test_config_ntfy_apagada_por_defecto_y_validada() -> None:
    assert not nt.NtfyConfig.from_env({}).enabled
    assert nt.NtfyConfig.from_env({"NTFY_TEMA": "ai-trader-xyz-2026"}).server == "https://ntfy.sh"
    with pytest.raises(ValueError):
        nt.NtfyConfig.from_env({"NTFY_TEMA": "corto"})
    with pytest.raises(ValueError):
        nt.NtfyConfig.from_env({"NTFY_TEMA": "ai-trader-xyz-2026", "NTFY_SERVIDOR": "http://inseguro"})
    off = nt.Notifier(nt.NtfyConfig(), lambda: entries(), Path("/nonexistent/x.json"), lambda c, m: None)
    assert off.run_once() == 0


# --- salud del bot y horas de silencio --------------------------------------------------------------------------

from datetime import UTC, datetime, time  # noqa: E402

CFG_ON = nt.NtfyConfig(topic="ai-trader-test-123456")


def _notifier(tmp_path: Path, health: dict[str, Any], now: list[datetime], cfg: nt.NtfyConfig = CFG_ON) -> Any:
    sent: list[nt.Message] = []
    n = nt.Notifier(
        cfg,
        lambda: [],
        tmp_path / "cursor.json",
        send=lambda _c, m: sent.append(m),
        health=lambda: health,
        clock=lambda: now[0],
    )
    return n, sent


def test_salud_avisa_motor_parado_una_vez_y_cuando_vuelve(tmp_path: Path) -> None:
    now = [datetime(2026, 12, 15, 18, 0, tzinfo=UTC)]
    health: dict[str, Any] = {
        "motor": {
            "estado": "necesita_persona",
            "desde": "2026-12-15T17:59:00+00:00",
            "detalle": "El motor se ha parado (código 4)",
            "lanzamientos": 1,
        }
    }
    n, sent = _notifier(tmp_path, health, now)
    assert n.run_once() == 1
    assert sent[0].priority == "urgent" and "parado" in sent[0].title
    assert n.run_once() == 0  # el mismo problema no se repite
    health["motor"] = {"estado": "en_marcha", "desde": "2026-12-15T18:05:00+00:00", "lanzamientos": 2}
    assert n.run_once() == 1 and "vuelve" in sent[-1].title
    assert n.run_once() == 0


def test_salud_espera_larga_a_ibkr_y_relanzamientos(tmp_path: Path) -> None:
    now = [datetime(2026, 12, 15, 18, 5, tzinfo=UTC)]
    health: dict[str, Any] = {
        "motor": {
            "estado": "esperando",
            "desde": "2026-12-15T18:00:00+00:00",
            "detalle": "Esperando a IB Gateway",
            "lanzamientos": 0,
        }
    }
    n, sent = _notifier(tmp_path, health, now)
    assert n.run_once() == 0  # 5 minutos: aún no
    now[0] = datetime(2026, 12, 15, 18, 11, tzinfo=UTC)
    assert n.run_once() == 1 and "sin poder arrancar" in sent[-1].title
    health["gateway"] = {"estado": "relanzando", "desde": "2026-12-15T18:10:00+00:00", "lanzamientos": 3}
    assert n.run_once() == 1 and sent[-1].title.startswith("IB Gateway")


def test_silencio_en_clase_guarda_y_manda_un_resumen_al_acabar(tmp_path: Path) -> None:
    cfg = nt.NtfyConfig.from_env({"NTFY_TEMA": "ai-trader-test-123456", "NTFY_SILENCIO": "08:00-14:30"})
    assert cfg.quiet == (time(8, 0), time(14, 30)) and cfg.zone == "Atlantic/Canary"
    # martes 15-12-2026, 10:00 en Canarias (UTC+0 en invierno)
    now = [datetime(2026, 12, 15, 10, 0, tzinfo=UTC)]
    health: dict[str, Any] = {
        "motor": {"estado": "necesita_persona", "desde": "2026-12-15T09:59:00+00:00", "detalle": "x", "lanzamientos": 1}
    }
    n, sent = _notifier(tmp_path, health, now, cfg)
    assert n.run_once() == 0 and sent == []
    health["motor"] = {"estado": "en_marcha", "desde": "2026-12-15T10:30:00+00:00", "lanzamientos": 2}
    assert n.run_once() == 0 and sent == []
    now[0] = datetime(2026, 12, 15, 14, 31, tzinfo=UTC)
    assert n.run_once() == 1
    assert sent[0].title == "AI Trader: 2 avisos mientras estabas en clase" and sent[0].priority == "high"
    alone = nt.held_summary([nt.Message("k", "Motor en marcha", "")])
    assert alone.title == "AI Trader: 1 aviso mientras estabas en clase"
    assert "parado" in sent[0].body and "vuelve" in sent[0].body
    assert n.run_once() == 0
    # el fin de semana no hay silencio
    assert not cfg.is_quiet(datetime(2026, 12, 19, 10, 0, tzinfo=UTC))


def test_silencio_mal_escrito() -> None:
    with pytest.raises(ValueError):
        nt.NtfyConfig.from_env({"NTFY_TEMA": "ai-trader-test-123456", "NTFY_SILENCIO": "14:30-08:00"})
    with pytest.raises(ValueError):
        nt.NtfyConfig.from_env({"NTFY_TEMA": "ai-trader-test-123456", "NTFY_SILENCIO": "clase"})


def test_tema_puesto_despues_empieza_sin_mandar_el_historial(tmp_path: Path) -> None:
    cfgs = [nt.NtfyConfig()]
    entries = [{"tipo": "note", "at": "2026-12-15T10:00:00+00:00", "mensaje": "error viejo"}]
    sent: list[nt.Message] = []
    n = nt.Notifier(
        nt.NtfyConfig(),
        lambda: entries,
        tmp_path / "c.json",
        send=lambda _c, m: sent.append(m),
        config_source=lambda: cfgs[0],
    )
    assert n.run_once() == 0
    cfgs[0] = CFG_ON
    assert n.run_once() == 0 and sent == []
    entries.append({"tipo": "note", "at": "2026-12-15T11:00:00+00:00", "mensaje": "error nuevo"})
    assert n.run_once() == 1 and "nuevo" in sent[0].body


# --- que no se repitan ni gasten el cupo de ntfy.sh (250 avisos al día) -------------------------------------------

import urllib.error  # noqa: E402
from datetime import timedelta  # noqa: E402
from email.message import Message as Headers  # noqa: E402


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://ntfy.sh/tema", code, "ntfy", Headers(), None)


def _fill(at: str, symbol: str = "SPY", qty: float = 1) -> dict[str, Any]:
    return {"tipo": "fill", "at": at, "simbolo": symbol, "quantity": qty, "price": 10}


def test_operaciones_no_se_repiten_aunque_haya_miles_de_notas(tmp_path: Path) -> None:
    base = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)
    data: list[dict[str, Any]] = [
        {"tipo": "note", "at": (base + timedelta(seconds=i)).isoformat(), "mensaje": f"datos: no se pudo {i}"}
        for i in range(2100)
    ]
    data.append(_fill((base + timedelta(hours=1)).isoformat()))
    sent: list[nt.Message] = []
    n = nt.Notifier(CFG_ON, lambda: data, tmp_path / "n.json", lambda _c, m: sent.append(m))
    assert n.run_once() == 1 and sent[0].key == "resumen"
    # antes: solo se guardaban 2.000 claves en orden alfabético, «fill:» se perdía y volvía a salir cada 30 s
    assert n.run_once() == 0 and n.run_once() == 0
    data.append(_fill((base + timedelta(hours=2)).isoformat(), "GLD", -2))
    assert n.run_once() == 1 and sent[-1].title == "Operación: Venta GLD"
    assert n.run_once() == 0 and len(sent) == 2


def test_un_fallo_a_mitad_no_repite_lo_ya_enviado(tmp_path: Path) -> None:
    data = [_fill(f"2026-12-15T15:0{i}:00+00:00", sym) for i, sym in enumerate(("AAA", "BBB", "CCC"))]
    sent: list[str] = []
    fail_once = ["BBB"]

    def send(_c: nt.NtfyConfig, m: nt.Message) -> None:
        if fail_once and fail_once[0] in m.title:
            fail_once.clear()
            raise OSError("sin red")
        sent.append(m.title)

    n = nt.Notifier(CFG_ON, lambda: data, tmp_path / "n.json", send)
    assert n.run_once() == 1 and n.last_error and "sin red" in n.last_error
    assert n.run_once() == 2 and n.last_error is None
    assert sent == ["Operación: Compra AAA", "Operación: Compra BBB", "Operación: Compra CCC"]


def test_un_fallo_que_se_repite_en_cada_paso_avisa_una_vez_por_hora(tmp_path: Path) -> None:
    """Con el Gateway caído, el mismo «error en el paso» salía en cada intento y gastaba el cupo de ntfy: después ya no
    llegaba ningún aviso, tampoco el de que el bot se había parado."""
    now = [datetime(2026, 12, 15, 15, 0, tzinfo=UTC)]
    data: list[dict[str, Any]] = []
    sent: list[str] = []
    offline = [True]

    def send(_c: nt.NtfyConfig, m: nt.Message) -> None:
        if offline[0]:
            raise OSError("sin red")
        sent.append(m.body)

    def note(text: str, symbol: str | None = None) -> None:
        data.append({"tipo": "note", "at": now[0].isoformat(), "simbolo": symbol, "mensaje": text})

    n = nt.Notifier(CFG_ON, lambda: data, tmp_path / "n.json", send, clock=lambda: now[0])
    error = "error en el paso: ConnectionError: sin conexión con IBKR"
    note(error)
    assert n.run_once() == 0  # ntfy tampoco responde: ese no cuenta como avisado
    offline[0] = False
    for _ in range(36):  # tres horas, un paso cada 5 minutos
        n.run_once()
        now[0] += timedelta(minutes=5)
        note(error)
    assert sent == [error] * 3
    sent.clear()
    for symbol in ("AAPL", "MSFT"):  # el mismo texto de otro activo es otro aviso, y dice de cuál
        note("kill-switch: sin precio válido para cerrar", symbol)
    n.run_once()
    assert sent[-2:] == [f"{symbol}: kill-switch: sin precio válido para cerrar" for symbol in ("AAPL", "MSFT")]
    sent.clear()
    lost, back = "no se pudo poner el stop de AAPL en IBKR", "se acabó el fallo: AAPL vuelve a tener su stop en IBKR"
    for text in (lost, back, lost):
        now[0] += timedelta(minutes=5)
        note(text)
        n.run_once()
    assert sent == [lost, back, lost]  # perderlo otra vez es un aviso igual, pero nuevo


def test_si_ntfy_responde_429_espera_sin_insistir(tmp_path: Path) -> None:
    now = [datetime(2026, 12, 15, 16, 0, tzinfo=UTC)]
    data = [_fill("2026-12-15T15:00:00+00:00")]
    calls: list[str] = []
    full = [True]

    def send(_c: nt.NtfyConfig, m: nt.Message) -> None:
        calls.append(m.title)
        if full[0]:
            raise _http_error(429)

    n = nt.Notifier(CFG_ON, lambda: data, tmp_path / "n.json", send, clock=lambda: now[0])
    assert n.run_once() == 0 and len(calls) == 1 and n.last_error and "429" in n.last_error
    now[0] += timedelta(minutes=5)
    assert n.run_once() == 0 and len(calls) == 1  # dentro de la pausa no se llama a ntfy
    full[0] = False
    now[0] += timedelta(minutes=11)
    assert n.run_once() == 1 and len(calls) == 2
    assert n.run_once() == 0 and len(calls) == 2


def test_un_aviso_que_ntfy_rechaza_se_salta_y_no_atasca_a_los_demas(tmp_path: Path) -> None:
    data = [_fill("2026-12-15T15:00:00+00:00", "AAA"), _fill("2026-12-15T15:01:00+00:00", "BBB")]
    calls: list[str] = []

    def send(_c: nt.NtfyConfig, m: nt.Message) -> None:
        calls.append(m.title)
        if "AAA" in m.title:
            raise _http_error(413)

    n = nt.Notifier(CFG_ON, lambda: data, tmp_path / "n.json", send)
    assert n.run_once() == 1 and calls == ["Operación: Compra AAA", "Operación: Compra BBB"]
    assert n.last_error and "saltado" in n.last_error
    assert n.run_once() == 0 and len(calls) == 2


def test_solo_cuenta_el_ultimo_dia_y_se_olvidan_los_pendientes_viejos(tmp_path: Path) -> None:
    cursor = tmp_path / "n.json"
    old_pending = {"key": "fill:x", "title": "Operación: Compra OLD", "body": "x", "priority": "default", "tags": ""}
    cursor.write_text(json.dumps({"enviados": ["note:viejo"], "pendientes": [old_pending]}), encoding="utf-8")
    data = [_fill("2026-12-13T15:00:00+00:00", "OLD"), _fill("2026-12-15T15:00:00+00:00", "NEW")]
    sent: list[nt.Message] = []
    n = nt.Notifier(CFG_ON, lambda: data, cursor, lambda _c, m: sent.append(m))
    assert n.run_once() == 1 and sent[0].title == "Operación: Compra NEW"
    saved = json.loads(cursor.read_text(encoding="utf-8"))
    assert saved == {"enviados": ["fill:2026-12-15T15:00:00+00:00:NEW:1.0"], "pendientes": []}


def test_los_disparadores_no_son_avisos_de_error() -> None:
    def note(text: str) -> dict[str, Any]:
        return {"tipo": "note", "at": "2026-12-23T15:00:00+00:00", "mensaje": text}

    quiet = ["disparador salto: salto de precio +1.20% en 5 min (46.71 → 46.15)", "decisión extra: nada que hacer"]
    assert nt.messages_from_entries([note(t) for t in quiet]) == []  # «disparador» lleva dentro «parado»
    loud = ["El motor se ha parado (código 4)", "Error en el paso: sin IBKR", "kill-switch activado: drawdown"]
    assert [m.title for m in nt.messages_from_entries([note(t) for t in loud])] == ["Aviso del motor"] * 3


def _block(at: str, symbol: str, reason: str = "ya hay 5 posiciones en largo (tope 5)") -> dict[str, Any]:
    verdict = {"decision": "block", "reasons": [reason], "proposal": {"direction": "long"}}
    return {"tipo": "decision", "at": at, "simbolo": symbol, "verdict": verdict}


def test_los_bloqueos_salen_juntos_como_mucho_cada_hora(tmp_path: Path) -> None:
    # 23-12: 62 bloqueos sueltos (uno por propuesta frenada en cada paso) ayudaron a gastar el cupo de ntfy
    now = [datetime(2026, 12, 23, 15, 0, tzinfo=UTC)]
    data: list[dict[str, Any]] = []
    sent: list[nt.Message] = []

    def make() -> nt.Notifier:
        return nt.Notifier(
            CFG_ON, lambda: data, tmp_path / "n.json", lambda _c, m: sent.append(m), clock=lambda: now[0]
        )

    n = make()
    n.prime()
    data.append(_block("2026-12-23T15:00:00+00:00", "AAA"))
    assert n.run_once() == 1 and sent[-1].title == "Bloqueada por riesgo: AAA"  # el primero sale al momento
    for minute, symbol in ((5, "BBB"), (5, "CCC"), (10, "BBB"), (30, "DDD")):
        data.append(_block(datetime(2026, 12, 23, 15, minute, tzinfo=UTC).isoformat(), symbol))
    data.append(_block("2026-12-23T15:30:00+00:00", "EEE", "el mercado sube: no se abren cortos"))
    data.append(_fill("2026-12-23T15:31:00+00:00", "FFF"))
    now[0] = datetime(2026, 12, 23, 15, 31, tzinfo=UTC)
    assert n.run_once() == 1 and sent[-1].title == "Operación: Compra FFF"  # las operaciones no esperan
    assert n.run_once() == 0
    n = make()  # un reinicio del servidor no pierde los bloqueos apartados
    now[0] = datetime(2026, 12, 23, 16, 0, tzinfo=UTC)
    assert n.run_once() == 1
    summary = sent[-1]
    assert summary.title == "Entradas frenadas por riesgo: 5" and summary.priority == "low"
    assert summary.body.splitlines() == [
        "• 4 × ya hay 5 posiciones en largo (tope 5) (BBB, CCC, DDD)",
        "• 1 × el mercado sube: no se abren cortos (EEE)",
    ]
    assert n.run_once() == 0 and len(sent) == 3


def test_si_falla_el_resumen_de_bloqueos_no_se_pierden(tmp_path: Path) -> None:
    now = [datetime(2026, 12, 23, 15, 0, tzinfo=UTC)]
    data = [_block("2026-12-23T15:00:00+00:00", "AAA"), _block("2026-12-23T15:00:00+00:00", "BBB")]
    sent: list[nt.Message] = []
    down = [True]

    def send(_c: nt.NtfyConfig, m: nt.Message) -> None:
        if down[0]:
            raise OSError("sin red")
        sent.append(m)

    n = nt.Notifier(CFG_ON, lambda: data, tmp_path / "n.json", send, clock=lambda: now[0])
    assert n.run_once() == 0 and n.last_error and "sin red" in n.last_error
    down[0] = False
    now[0] += timedelta(minutes=1)
    assert n.run_once() == 1 and [m.title for m in sent] == ["Entradas frenadas por riesgo: 2"]
    assert n.run_once() == 0


# --- latido: avisa ntfy si el ordenador se apaga ------------------------------------------------------------------

BOT: dict[str, Any] = {"motor": {"estado": "en_marcha"}}  # «este ordenador es el bot»


def test_latido_se_renueva_cada_media_hora_con_el_mismo_identificador(tmp_path: Path) -> None:
    now = [datetime(2026, 12, 24, 16, 0, tzinfo=UTC)]
    n, sent = _notifier(tmp_path, BOT, now)
    assert n.beat() and not n.beat()  # no gasta cupo en cada vuelta de 30 s
    now[0] += timedelta(minutes=30)
    assert n.beat() and len(sent) == 2
    assert {m.sequence for m in sent} == {nt.HEARTBEAT_ID}  # el segundo sustituye al primero en ntfy
    assert sent[1].deliver_at == now[0] + timedelta(minutes=90)
    assert "16:30" in sent[1].body


def test_latido_no_cae_en_horas_de_silencio(tmp_path: Path) -> None:
    cfg = nt.NtfyConfig(topic="ai-trader-test-123456", quiet=(time(8, 0), time(14, 30)))
    thursday = datetime(2026, 12, 24, 7, 0, tzinfo=UTC)
    assert nt.heartbeat_message(cfg, thursday).deliver_at == datetime(2026, 12, 24, 14, 30, tzinfo=UTC)
    saturday = datetime(2026, 12, 26, 7, 0, tzinfo=UTC)
    assert nt.heartbeat_message(cfg, saturday).deliver_at == datetime(2026, 12, 26, 8, 30, tzinfo=UTC)


def test_latido_apagado_sin_tema_y_un_fallo_se_reintenta(tmp_path: Path) -> None:
    now = [datetime(2026, 12, 24, 16, 0, tzinfo=UTC)]
    off, sent = _notifier(tmp_path, BOT, now, nt.NtfyConfig())
    assert not off.beat() and sent == []

    other, sent = _notifier(tmp_path, {}, now)
    assert not other.beat() and sent == []  # otro ordenador con el mismo tema taparía que el del bot se apagó

    muted, sent = _notifier(tmp_path, BOT, now)
    muted.allowed = lambda: ["operaciones"]  # sin avisos de errores no hay latido
    assert not muted.beat() and sent == []

    n, sent = _notifier(tmp_path, BOT, now)
    good = n.send

    def full(_c: nt.NtfyConfig, _m: nt.Message) -> None:
        raise _http_error(429)

    n.send = full
    assert not n.beat() and "latido" in n.last_error
    n.send = good
    assert not n.beat()  # cupo agotado: se espera
    now[0] += timedelta(minutes=16)
    assert n.beat() and len(sent) == 1


def test_latido_va_a_ntfy_programado(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    class Response:
        def __enter__(self) -> None: ...
        def __exit__(self, *_: object) -> None: ...

    def fake_open(req: Any, timeout: float) -> Response:
        seen.append(req)
        return Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_open)
    now = datetime(2026, 12, 24, 16, 0, tzinfo=UTC)
    nt.send_ntfy(CFG_ON, nt.heartbeat_message(CFG_ON, now))
    assert seen[0].full_url == f"https://ntfy.sh/{CFG_ON.topic}/{nt.HEARTBEAT_ID}"
    assert seen[0].get_header("Delay") == str(int((now + timedelta(minutes=90)).timestamp()))
    nt.send_ntfy(CFG_ON, nt.Message("k", "t", "b"))
    assert seen[1].full_url == f"https://ntfy.sh/{CFG_ON.topic}" and seen[1].get_header("Delay") is None


def test_los_fallos_de_yahoo_salen_juntos_como_mucho_cada_hora(tmp_path: Path) -> None:
    """Yahoo falla a ratos: en cada paso caen valores distintos, el texto cambia y salía un aviso por paso."""
    start = datetime(2026, 12, 28, 15, 0, tzinfo=UTC)
    now = [start]
    data: list[dict[str, Any]] = []
    sent: list[nt.Message] = []
    down = [False]

    def send(_c: nt.NtfyConfig, m: nt.Message) -> None:
        if down[0]:
            raise OSError("sin red")
        sent.append(m)

    def note(text: str) -> None:
        data.append({"tipo": "note", "at": now[0].isoformat(), "simbolo": None, "mensaje": text})

    def make() -> nt.Notifier:
        return nt.Notifier(CFG_ON, lambda: data, tmp_path / "n.json", send, clock=lambda: now[0])

    n = make()
    n.prime()
    for step in range(12):  # una hora, un paso cada 5 minutos
        now[0] = start + timedelta(minutes=5 * step)
        note(f"datos: no se pudo actualizar S{step}: ConnectionError: Yahoo no contesta")
        if step == 3:
            note("resultados: no se pudo saber qué día los presentan las empresas (Yahoo no da las fechas)")
        if step == 5:
            n = make()  # reiniciar el servidor no pierde los apartados
        n.run_once()
    assert [(m.title, m.priority) for m in sent] == [("Fallo al bajar datos", "high")] and "S0" in sent[0].body

    # Lo importante no espera ni se mezcla: operaciones, stops y «el bot ha dejado de decidir».
    urgent = (
        "no se pudo poner el stop de AAPL en IBKR",
        "datos: no se pudo bajar ninguna vela nueva de 9 de 9 activos",
    )
    for text in urgent:
        note(text)
    data.append(_fill(now[0].isoformat(), "FFF"))
    assert n.run_once() == 3
    assert {m.body for m in sent[1:]} >= set(urgent) and "Operación: Compra FFF" in {m.title for m in sent[1:]}
    sent.clear()

    now[0], down[0] = start + timedelta(minutes=60), True
    assert n.run_once() == 0  # ntfy no responde: no se pierden
    down[0] = False
    assert n.run_once() == 1 and sent[0].title == "Fallo al bajar datos: 12 avisos juntos"
    velas, fechas = sent[0].body.splitlines()
    assert velas.startswith("• Velas: 11 fallos. Último: datos: no se pudo actualizar S11")
    assert fechas.startswith("• Fechas de resultados: resultados: no se pudo saber")
    now[0] += timedelta(hours=3)
    assert n.run_once() == 0  # sin fallos nuevos no hay más avisos


def test_los_fallos_de_yahoo_en_horas_de_silencio_ocupan_una_linea(tmp_path: Path) -> None:
    quiet = nt.NtfyConfig.from_env({"NTFY_TEMA": "tema-largo-y-secreto", "NTFY_SILENCIO": "08:00-14:30"})
    now = [datetime(2026, 12, 28, 10, 0, tzinfo=UTC)]
    data: list[dict[str, Any]] = []
    sent: list[nt.Message] = []
    n = nt.Notifier(quiet, lambda: data, tmp_path / "n.json", lambda _c, m: sent.append(m), clock=lambda: now[0])
    n.prime()
    for step in range(20):
        at = now[0].isoformat()
        text = f"datos: no se pudo actualizar S{step}: ConnectionError"
        data.append({"tipo": "note", "at": at, "simbolo": None, "mensaje": text})
        n.run_once()
        now[0] += timedelta(minutes=5)
    data.append(_fill(now[0].isoformat(), "FFF"))
    assert n.run_once() == 0 and sent == []
    now[0] = datetime(2026, 12, 28, 14, 31, tzinfo=UTC)
    assert n.run_once() == 1
    assert sent[0].body.splitlines() == ["• Fallo al bajar datos: 20 avisos juntos", "• Operación: Compra FFF"]
