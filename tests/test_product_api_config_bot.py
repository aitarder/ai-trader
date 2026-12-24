"""S40: configuración del bot desde la app (sin red, sin llavero real, todo en carpetas temporales)."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from core.config import load_config
from product_api.config_bot import (
    POR_ID,
    ConfigBotError,
    ConfigBotService,
    ConfirmacionNecesariaError,
    _edit_line,
    coerce,
    render,
)

REPO_CONFIG = Path(__file__).resolve().parents[1] / "config"
T0 = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    cfg = tmp_path / "config"
    cfg.mkdir()
    for p in REPO_CONFIG.glob("*.example.yaml"):
        shutil.copy(p, cfg / p.name)
    return tmp_path


def make(home: Path, **kw: Any) -> ConfigBotService:
    kw.setdefault("now", lambda: T0)
    return ConfigBotService(home, **kw)


def test_lista_blanca_sin_secretos() -> None:
    for c in POR_ID.values():
        assert c.tipo in ("bool", "int", "float", "pct")
        assert not any(w in c.id.lower() for w in ("key", "token", "password", "secret", "tema"))


def test_snapshot_valores_y_defectos(home: Path) -> None:
    snap = make(home).snapshot()
    campos = {c["id"]: c for s in snap["secciones"] for c in s["campos"]}
    assert campos["risk_limits.risk_per_trade"]["valor"] == 0.02 and campos["risk_limits.risk_per_trade"]["riesgo"]
    assert campos["scanner.enabled"]["valor"] is False and campos["scanner.enabled"]["copia_local"] is False
    assert [e["id"] for e in snap["estrategias"]][:3] == ["trend_v1", "mean_reversion_v1", "momentum_v1"]
    assert snap["pendiente_reinicio"] is False and snap["puede_reiniciar"] is False


def test_guardar_crea_copia_local_conserva_comentarios_y_registra(home: Path) -> None:
    s = make(home)
    out = s.guardar({"scanner.enabled": True, "scanner.max_picks": 50}, "carlos")
    assert [g["campo"] for g in out["guardados"]] == ["scanner.enabled", "scanner.max_picks"]
    assert "Reinicia el motor" in out["mensaje"] and out["reinicio_necesario"] is True
    text = (home / "config" / "scanner.yaml").read_text(encoding="utf-8")
    assert "enabled: true" in text and "max_picks: 50" in text and "# activos de la lista del día" in text
    assert load_config("scanner", home / "config")["max_picks"] == 50
    # el .example no se toca
    assert (
        load_config("scanner", home / "config")["liquidity"]
        == yaml.safe_load((home / "config" / "scanner.example.yaml").read_text(encoding="utf-8"))["liquidity"]
    )
    row = s.historial()[0]
    assert row["usuario"] == "carlos" and row["detalle"]["cambios"][1]["antes"] == 90
    assert s.snapshot()["pendiente_reinicio"] is False  # mismo instante que el arranque


def test_copia_de_seguridad_del_archivo_anterior(home: Path) -> None:
    s = make(home)
    s.guardar({"scanner.max_picks": 40})
    out = s.guardar({"scanner.max_picks": 30})
    assert len(out["copias"]) == 1
    backups = list((home / "config" / "copias").glob("scanner.*.yaml"))
    assert len(backups) == 1 and "max_picks: 40" in backups[0].read_text(encoding="utf-8")


def test_riesgo_pide_confirmacion(home: Path) -> None:
    s = make(home)
    with pytest.raises(ConfirmacionNecesariaError) as exc:
        s.guardar({"risk_limits.allow_short": False})
    assert exc.value.cambios[0]["campo"] == "risk_limits.allow_short"
    assert not (home / "config" / "risk_limits.yaml").exists()
    s.guardar({"risk_limits.allow_short": False}, confirmar_riesgo=True)
    assert load_config("risk_limits", home / "config")["allow_short"] is False


def test_validacion_con_cargadores_reales_no_escribe_nada(home: Path) -> None:
    s = make(home)
    with pytest.raises(ConfigBotError, match="Número de activos"):
        s.guardar({"scanner.max_picks": 95})  # fuera del rango permitido
    with pytest.raises(
        ConfigBotError, match="min_probability"
    ):  # min_probability >= full_probability (0,56): lo rechaza params
        s.guardar({"portfolio.min_probability": 0.9, "scanner.enabled": True}, confirmar_riesgo=True)
    assert not (home / "config" / "scanner.yaml").exists() and not (home / "config" / "portfolio.yaml").exists()


def test_cruce_base_risk_mayor_que_tope_da_aviso(home: Path) -> None:
    out = make(home).guardar({"risk_limits.risk_per_trade": 0.01}, confirmar_riesgo=True)
    assert any("recortará" in a for a in out["avisos"])


def test_europa_y_live(home: Path) -> None:
    s = make(home)
    s.guardar({"multiasset.groups.europe_stocks.enabled": False, "live.live_pro.briefings": True})
    assert load_config("multiasset", home / "config")["groups"]["europe_stocks"]["enabled"] is False
    assert load_config("live", home / "config")["live_pro"]["briefings"] is True
    out = s.guardar({"live.live_pro.news": True})
    assert any("Vigilar precios" in a for a in out["avisos"])


def test_tipos_y_rangos() -> None:
    assert coerce(POR_ID["scanner.max_picks"], 20.0) == 20
    for campo, bad in (
        ("scanner.max_picks", True),
        ("scanner.max_picks", 2.5),
        ("scanner.max_picks", 1000),
        ("scanner.enabled", 1),
        ("risk_limits.risk_per_trade", float("nan")),
        ("risk_limits.risk_per_trade", "0.02"),
        ("risk_limits.max_gross_exposure", 2.5),
    ):
        with pytest.raises(ConfigBotError):
            coerce(POR_ID[campo], bad)
    with pytest.raises(ConfigBotError, match="no se puede cambiar"):
        make(Path(".")).guardar({"data.store_path": 1})


def test_edicion_de_linea_y_respaldo_por_volcado() -> None:
    text = "a:\n  b: 1   # nota\n  c: {x: 1}\n"
    assert _edit_line(text, ("a", "b"), 25) == "a:\n  b: 25  # nota\n  c: {x: 1}\n"
    assert _edit_line(text, ("a", "c"), 1) is None
    cand = {"a": {"b": 1, "c": {"x": 1}, "d": True}}
    out = render(text, cand, [(("a", "d"), True)])  # clave inexistente: volcado completo
    assert yaml.safe_load(out) == cand


def test_estrategias_solo_aprobadas(home: Path) -> None:
    path = home / "engine_state" / "strategies_approved.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps({"breakout_v1": {"approved_at": "2026-12-10T00:00:00+00:00", "reason": "ok", "vetoed": False}}),
        encoding="utf-8",
    )
    s = make(home, approvals_path=path)
    est = {e["id"]: e for e in s.estrategias()}
    assert est["breakout_v1"]["activa"] and "votando" in est["breakout_v1"]["estado"]
    s.set_estrategia("breakout_v1", False, "sebas")
    assert json.loads(path.read_text(encoding="utf-8"))["breakout_v1"]["vetoed"] is True
    assert {e["id"]: e for e in s.estrategias()}["breakout_v1"]["estado"] == "Apagada por ti"
    s.set_estrategia("breakout_v1", True)
    assert json.loads(path.read_text(encoding="utf-8"))["breakout_v1"]["vetoed"] is False
    with pytest.raises(ConfigBotError, match="aprobadas"):
        s.set_estrategia("trend_v2", True)
    with pytest.raises(ConfigBotError, match="base"):
        s.set_estrategia("trend_v1", False)


def test_reinicio_automatico_si_hay_gestor(home: Path) -> None:
    calls: list[int] = []

    def restart() -> bool:
        calls.append(1)
        return True

    s = make(home, restart_engine=restart)
    out = s.guardar({"scanner.max_picks": 40})
    assert calls == [1] and out["reiniciado"] and not out["reinicio_necesario"]
    assert s.reiniciar()["reiniciado"] is True
    with pytest.raises(ConfigBotError):
        make(home).reiniciar()


def test_reinicia_el_motor_se_quita_cuando_el_motor_ya_ha_leido_el_cambio(home: Path) -> None:
    """El aviso «Reinicia el motor para aplicar» se quedaba puesto hasta reabrir la app, aunque ya se hubiera
    reiniciado solo; y salía también al elegir qué avisos llegan al móvil, que no lo necesitan."""
    clock = [T0]

    def tick(minutes: int = 1) -> datetime:
        clock[0] += timedelta(minutes=minutes)
        return clock[0]

    def pending(service: ConfigBotService) -> bool:
        return bool(service.snapshot()["pendiente_reinicio"])

    s = make(home, now=lambda: clock[0])
    tick()
    s.set_avisos({"bloqueos": False})
    assert not pending(s)
    tick()
    s.guardar({"scanner.max_picks": 40})  # sin gestor del motor: hay que reiniciarlo a mano
    s.set_avisos({"bloqueos": True})
    assert pending(s)

    running = [False]
    s.restart_engine = lambda: running[0]
    assert s.reiniciar()["reiniciado"] is False and pending(s)  # no se pudo: sigue pendiente
    running[0] = True
    assert s.reiniciar()["reiniciado"] is True and not pending(s)
    tick()
    s.guardar({"scanner.max_picks": 50})  # se reinicia solo al guardar
    assert not pending(s)

    running[0] = False
    tick()
    s.guardar({"scanner.max_picks": 60})
    assert pending(s)
    launched = tick()
    s.engine_since = lambda: launched  # lo ha arrancado una persona, o el vigilante tras una caída
    assert not pending(s)


def test_un_archivo_de_ajustes_danado_se_explica_y_no_tumba_la_pantalla(home: Path) -> None:
    s = make(home)
    (home / "config" / "scanner.yaml").write_text("enabled: true\n\tmax_picks: [", encoding="utf-8")
    fields = {c["id"]: c for sec in s.snapshot()["secciones"] for c in sec["campos"]}
    assert fields["scanner.enabled"]["valor"] is None and fields["risk_limits.risk_per_trade"]["valor"] == 0.02
    with pytest.raises(ConfigBotError, match="No se puede leer config/scanner.yaml"):
        s.guardar({"scanner.enabled": True})


def test_la_ayuda_de_los_topes_por_clase_habla_de_cada_activo() -> None:
    """Decía «tope del conjunto de posiciones en acciones»: quien pusiera ahí un 60 % estaba dejando que UNA sola
    acción se llevara el 60 % del capital (``RiskLimits.exposure_cap`` es por posición)."""
    for kind in ("stock", "etf", "index"):
        field = POR_ID[f"risk_limits.max_exposure_by_class.{kind}"]
        assert "cada" in field.etiqueta and "por activo" in field.ayuda and "conjunto" not in field.ayuda


def test_avisos_prefs_y_filtro_del_notificador(home: Path, tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from product_api.notificaciones import Message, Notifier, NtfyConfig

    s = make(home)
    assert all(s.avisos_prefs().values())
    s.set_avisos({"bloqueos": False})
    with pytest.raises(ConfigBotError):
        s.set_avisos({"otra": True})
    sent: list[str] = []
    msgs = [Message("a", "Op", "x", tags="moneybag"), Message("b", "Blq", "x", tags="shield")]
    n = Notifier(
        NtfyConfig("tema-largo-1234"),
        lambda: [],
        tmp_path / "c.json",
        send=lambda c, m: sent.append(m.title),
        allowed=s.avisos_permitidos,
    )
    import product_api.notificaciones as nt

    orig = nt.messages_from_entries
    nt.messages_from_entries = lambda e: msgs  # type: ignore[assignment]
    try:
        n.run_once()
    finally:
        nt.messages_from_entries = orig
    assert sent == ["Op"]


def test_secretos_nuevos_en_conexiones(tmp_path: Path) -> None:
    from product_api.conexiones import ConexionError, ConexionesService

    env: dict[str, str] = {}
    c = ConexionesService(tmp_path, use_keyring=False, env=env)
    assert c.set_secret("NTFY_TEMA", "ai-trader-carlos-7Hq29")["donde"] == "env"
    assert c.set_secret("IBKR_USUARIO", "carlos_paper")["guardado"]
    for name, value in (("NTFY_TEMA", "corto"), ("API_TOKEN", "con espacios aqui 1234567")):
        with pytest.raises(ConexionError):
            c.set_secret(name, value)
    assert c.stored("API_TOKEN") is None


def test_rutas(home: Path, tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from product_api.app import ApiSettings, create_app
    from product_api.conexiones import ConexionesService

    st = ApiSettings(state_dir=tmp_path, journal_path=tmp_path / "j.jsonl", runs_dir=tmp_path / "runs", token="t" * 20)
    con = ConexionesService(tmp_path / "h", use_keyring=False, env={})
    c = TestClient(create_app(st, conexiones_service=con, config_bot_service=make(home)))
    hdr = {"Authorization": "Bearer " + "t" * 20}
    assert c.get("/config-bot").status_code == 401
    data = c.get("/config-bot", headers=hdr).json()
    assert "claves" in data and data["avisos"]["tema_puesto"] is False
    r = c.put("/config-bot", json={"cambios": {"risk_limits.max_daily_loss": 0.04}}, headers=hdr)
    assert r.status_code == 409 and r.json()["necesita_confirmar"] is True
    r = c.put(
        "/config-bot", json={"cambios": {"risk_limits.max_daily_loss": 0.04}, "confirmar_riesgo": True}, headers=hdr
    )
    assert r.status_code == 200 and r.json()["guardados"][0]["despues"] == 0.04
    assert c.put("/config-bot", json={"cambios": {"x.y": 1}}, headers=hdr).status_code == 422
    assert c.get("/config-bot/historial", headers=hdr).json()["cambios"][0]["accion"] == "config"
    assert (
        c.put("/config-bot/avisos", json={"recibir": {"errores": False}}, headers=hdr).json()["recibir"]["errores"]
        is False
    )
    assert c.post("/config-bot/reiniciar", headers=hdr).status_code in (200, 422)  # con S39 hay gestor del motor
    assert c.put("/config-bot/estrategias", json={"id": "trend_v1", "activa": False}, headers=hdr).status_code == 422
