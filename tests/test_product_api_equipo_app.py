"""S23b: crear el equipo e invitar desde la app. Lógica sin FastAPI + rutas con el cliente de pruebas."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from product_api import equipo
from product_api.equipo import TeamProblemError, TeamStore

T0 = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)
TC = "c" * 20


def store(tmp: Path) -> TeamStore:
    return TeamStore(tmp / "equipo")


def test_crear_equipo_guarda_solo_el_hash(tmp_path: Path) -> None:
    s = store(tmp_path)
    got = s.create_team("Mi equipo", "Carlos", T0)
    assert got["usuario"] == "carlos" and len(got["token"]) >= 16
    raw = (tmp_path / "equipo" / "usuarios.json").read_text(encoding="utf-8")
    assert got["token"] not in raw and "sha" not in raw  # el token no está en claro
    assert s.identify(got["token"]) == "carlos" and s.identify("otro") is None and s.identify("") is None
    assert s.team_name() == "Mi equipo"
    with pytest.raises(TeamProblemError) as e:
        s.create_team("Otro", "sebas")
    assert e.value.status == 409


def test_crear_no_vale_si_hay_usuarios_de_env(tmp_path: Path) -> None:
    s = TeamStore(tmp_path / "equipo", static_users=equipo.parse_team_users(f"carlos:{TC}"))
    assert s.has_team()
    with pytest.raises(TeamProblemError) as e:
        s.create_team("X", "sebas")
    assert e.value.status == 409
    with pytest.raises(TeamProblemError):
        TeamStore(tmp_path / "e2").create_team("", "sebas")  # nombre de equipo vacío


def test_invitacion_un_solo_uso_y_caduca(tmp_path: Path) -> None:
    s = store(tmp_path)
    s.create_team("Eq", "carlos", T0)
    inv = s.create_invite("carlos", T0)
    code = inv["codigo"]
    assert len(code) == 8 and code == code.upper()
    got = s.join(f" {code[:4].lower()}-{code[4:].lower()} ", "Sebas", "1.1.1.1", T0 + timedelta(hours=1))
    assert got["usuario"] == "sebas" and s.identify(got["token"]) == "sebas"
    with pytest.raises(TeamProblemError) as e:
        s.join(code, "otro", "1.1.1.1", T0 + timedelta(hours=2))
    assert e.value.status == 400 and "ya se ha usado" in e.value.detail
    old = s.create_invite("carlos", T0)["codigo"]
    with pytest.raises(TeamProblemError) as e2:
        s.join(old, "tarde", "1.1.1.1", T0 + timedelta(hours=49))
    assert e2.value.status == 400 and "caducado" in e2.value.detail
    estados = {i["codigo"]: i["estado"] for i in s.list_invites(T0 + timedelta(hours=49))}
    assert estados == {code: "usada", old: "caducada"}


def test_revocar_y_nombre_repetido(tmp_path: Path) -> None:
    s = store(tmp_path)
    s.create_team("Eq", "carlos", T0)
    code = s.create_invite("carlos", T0)["codigo"]
    s.revoke_invite(code, T0)
    with pytest.raises(TeamProblemError) as e:
        s.join(code, "sebas", "ip", T0)
    assert e.value.status == 400 and "cancelado" in e.value.detail
    ok = s.create_invite("carlos", T0)["codigo"]
    with pytest.raises(TeamProblemError) as dup:
        s.join(ok, "carlos", "ip", T0)
    assert dup.value.status == 409
    assert s.join(ok, "sebas", "ip", T0)["usuario"] == "sebas"  # el código no se gastó con el nombre repetido
    with pytest.raises(TeamProblemError) as nf:
        s.revoke_invite("ZZZZZZZZ")
    assert nf.value.status == 404


def test_limite_de_intentos_por_ip(tmp_path: Path) -> None:
    s = store(tmp_path)
    s.create_team("Eq", "carlos", T0)
    for _ in range(5):
        with pytest.raises(TeamProblemError) as e:
            s.join("MALMALMA", "x", "9.9.9.9", T0)
        assert e.value.status == 400
    with pytest.raises(TeamProblemError) as blocked:
        s.join("MALMALMA", "x", "9.9.9.9", T0 + timedelta(minutes=5))
    assert blocked.value.status == 429
    with pytest.raises(TeamProblemError) as other:  # otra IP no está bloqueada
        s.join("MALMALMA", "x", "8.8.8.8", T0)
    assert other.value.status == 400
    with pytest.raises(TeamProblemError) as later:  # pasados 15 minutos vuelve a contar como intento normal
        s.join("MALMALMA", "x", "9.9.9.9", T0 + timedelta(minutes=16))
    assert later.value.status == 400


def test_quitar_miembro(tmp_path: Path) -> None:
    s = TeamStore(tmp_path / "equipo", static_users=equipo.parse_team_users(f"env:{TC}"))
    s._add_user("carlos", T0)
    s._add_user("sebas", T0)
    with pytest.raises(TeamProblemError) as me:
        s.remove_member("carlos", "carlos")
    assert me.value.status == 400
    with pytest.raises(TeamProblemError) as env:
        s.remove_member("carlos", "env")
    assert env.value.status == 400
    assert s.remove_member("carlos", "sebas")["quitado"] == "sebas"
    assert [m["usuario"] for m in s.members()] == ["env", "carlos"]
    with pytest.raises(TeamProblemError) as nf:
        s.remove_member("carlos", "sebas")
    assert nf.value.status == 404


def test_un_archivo_ilegible_no_abre_la_puerta_ni_se_pisa(tmp_path: Path) -> None:
    """Se tomaba por «no hay equipo»: entraba cualquiera y el siguiente cambio borraba a los demás usuarios."""
    s = store(tmp_path)
    token = s.create_team("Eq", "carlos", T0)["token"]
    s.create_invite("carlos", T0)
    damaged = b'{"nombre_equipo": "Eq", "usuarios": [{"nom'
    s.users_path.write_bytes(damaged)
    for action in (
        s.has_team,
        lambda: equipo.identify_with_store(None, users=(), store=s, api_token=None),
        lambda: s.identify(token),
        lambda: s.create_team("Otro", "intruso", T0),
    ):
        with pytest.raises(TeamProblemError) as e:
            action()
        assert e.value.status == 503 and "usuarios.json" in e.value.detail
    assert s.users_path.read_bytes() == damaged
    s.invites_path.write_bytes(b"\x00\x00")
    with pytest.raises(TeamProblemError):
        s.create_invite("carlos", T0)
    equipo.TeamService(tmp_path, enabled=False, store=s).log("carlos", "modo")  # apuntar nunca falla


def test_un_archivo_ocupado_un_instante_se_vuelve_a_leer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = store(tmp_path)
    token = s.create_team("Eq", "carlos", T0)["token"]
    real, fails = Path.read_text, [1]

    def busy(self: Path, encoding: str | None = None) -> str:
        if fails.pop() if fails else 0:
            raise PermissionError(13, "Acceso denegado")
        return real(self, encoding=encoding)

    monkeypatch.setattr("core.files.REPLACE_WAIT_S", 0.0)
    monkeypatch.setattr(Path, "read_text", busy)
    assert s.identify(token) == "carlos"


# --- rutas -----------------------------------------------------------------------------------------------------


def client(tmp: Path, *, team: str | None = None, token: str | None = None):  # type: ignore[no-untyped-def]
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from product_api.app import ApiSettings, create_app

    st = ApiSettings(
        state_dir=tmp,
        journal_path=tmp / "j.jsonl",
        runs_dir=tmp / "runs",
        token=token,
        team_users=equipo.parse_team_users(team),
        team_dir=tmp / "equipo",
    )
    return TestClient(create_app(st))


def bearer(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


def test_con_el_archivo_danado_la_api_no_deja_entrar_a_nadie(tmp_path: Path) -> None:
    c = client(tmp_path)
    token = c.post("/equipo/crear", json={"nombre_equipo": "Eq", "usuario": "carlos"}).json()["token"]
    (tmp_path / "equipo" / "usuarios.json").write_text("{", encoding="utf-8")
    for headers in ({}, bearer("lo que sea"), bearer(token)):
        r = c.get("/estado", headers=headers)
        assert r.status_code == 503 and "usuarios.json" in r.json()["detail"]
    assert c.get("/equipo/estado").status_code == 503


def test_flujo_completo_por_rutas(tmp_path: Path) -> None:
    c = client(tmp_path)
    assert c.get("/equipo/estado").json() == {"hay_equipo": False, "nombre_equipo": None}
    assert c.get("/estado").status_code == 200  # sin equipo, abierto como siempre
    assert c.post("/equipo/invitaciones").status_code == 409  # antes hay que crear el equipo

    r = c.post("/equipo/crear", json={"nombre_equipo": "Los dos", "usuario": "Carlos"})
    assert r.status_code == 201
    carlos = r.json()
    assert set(carlos) == {"token", "usuario"} and carlos["usuario"] == "carlos"
    assert c.post("/equipo/crear", json={"nombre_equipo": "Otro", "usuario": "x"}).status_code == 409
    assert c.get("/equipo/estado").json() == {"hay_equipo": True, "nombre_equipo": "Los dos"}

    assert c.get("/estado").status_code == 401  # ya pide token
    assert c.get("/estado", headers=bearer(carlos["token"])).status_code == 200
    assert c.get("/equipo/yo", headers=bearer(carlos["token"])).json()["usuario"] == "carlos"

    assert c.post("/equipo/invitaciones").status_code == 401
    inv = c.post("/equipo/invitaciones", headers=bearer(carlos["token"])).json()
    lista = c.get("/equipo/invitaciones", headers=bearer(carlos["token"])).json()["invitaciones"]
    assert [i["codigo"] for i in lista] == [inv["codigo"]] and lista[0]["estado"] == "activa"

    bad = c.post("/equipo/unirse", json={"codigo": "NOEXISTE", "usuario": "sebas"})
    assert bad.status_code == 400 and "no existe" in bad.json()["detail"]
    ok = c.post("/equipo/unirse", json={"codigo": inv["codigo"], "usuario": "sebas"})
    assert ok.status_code == 200 and ok.json()["usuario"] == "sebas"
    again = c.post("/equipo/unirse", json={"codigo": inv["codigo"], "usuario": "otro"})
    assert again.status_code == 400 and "ya se ha usado" in again.json()["detail"]

    sebas = ok.json()["token"]
    assert c.get("/equipo/yo", headers=bearer(sebas)).json()["equipo"] == ["carlos", "sebas"]
    m = c.get("/equipo/miembros", headers=bearer(sebas)).json()
    assert [x["usuario"] for x in m["miembros"]] == ["carlos", "sebas"] and m["yo"] == "sebas"
    assert c.delete("/equipo/miembros/sebas", headers=bearer(sebas)).status_code == 400
    assert c.delete("/equipo/miembros/sebas", headers=bearer(carlos["token"])).json()["quitado"] == "sebas"
    assert c.get("/estado", headers=bearer(sebas)).status_code == 401  # sin acceso
    # la actividad queda apuntada porque el modo equipo se activó con usuarios de la app
    acciones = [a["accion"] for a in c.get("/equipo/actividad", headers=bearer(carlos["token"])).json()["actividad"]]
    assert "miembro_quitado" in acciones


def test_revocar_por_ruta_y_limite_429(tmp_path: Path) -> None:
    c = client(tmp_path)
    tok = c.post("/equipo/crear", json={"nombre_equipo": "E", "usuario": "carlos"}).json()["token"]
    code = c.post("/equipo/invitaciones", headers=bearer(tok)).json()["codigo"]
    assert c.delete(f"/equipo/invitaciones/{code}", headers=bearer(tok)).json()["estado"] == "revocada"
    assert c.delete("/equipo/invitaciones/NADANADA", headers=bearer(tok)).status_code == 404
    codes = [c.post("/equipo/unirse", json={"codigo": "MALMALMA", "usuario": "x"}).status_code for _ in range(6)]
    assert codes == [400] * 5 + [429]


def test_con_team_users_de_hoy_sigue_igual_y_se_suman(tmp_path: Path) -> None:
    c = client(tmp_path, team=f"carlos:{TC}")
    assert c.get("/equipo/estado").json()["hay_equipo"] is True
    assert c.post("/equipo/crear", json={"nombre_equipo": "E", "usuario": "sebas"}).status_code == 409
    assert c.get("/estado", headers=bearer(TC)).status_code == 200
    code = c.post("/equipo/invitaciones", headers=bearer(TC)).json()["codigo"]
    new = c.post("/equipo/unirse", json={"codigo": code, "usuario": "sebas"}).json()
    assert c.get("/equipo/yo", headers=bearer(new["token"])).json()["usuario"] == "sebas"
    assert c.get("/equipo/yo", headers=bearer(TC)).json()["usuario"] == "carlos"  # el de .env sigue valiendo
    m = c.get("/equipo/miembros", headers=bearer(TC)).json()["miembros"]
    assert {x["usuario"]: x["origen"] for x in m} == {"carlos": "configuracion", "sebas": "app"}
    assert c.delete("/equipo/miembros/carlos", headers=bearer(new["token"])).status_code == 400  # viene del .env


def test_api_token_unico_protege_crear(tmp_path: Path) -> None:
    c = client(tmp_path, token="viejo-token")
    body = {"nombre_equipo": "E", "usuario": "carlos"}
    assert c.post("/equipo/crear", json=body).status_code == 401
    assert c.post("/equipo/crear", json=body, headers=bearer("viejo-token")).status_code == 201
    assert c.get("/estado", headers=bearer("viejo-token")).status_code == 200  # el token único sigue valiendo (admin)


def test_sin_carpeta_de_equipo_nada_cambia(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from product_api.app import ApiSettings, create_app

    c = TestClient(create_app(ApiSettings(state_dir=tmp_path, journal_path=tmp_path / "j.jsonl", runs_dir=tmp_path)))
    assert c.get("/equipo/estado").json() == {"hay_equipo": False, "nombre_equipo": None}
    assert c.post("/equipo/crear", json={"nombre_equipo": "E", "usuario": "c"}).status_code == 503
    assert c.get("/estado").status_code == 200
    assert not list(Path(tmp_path).glob("**/usuarios.json"))
