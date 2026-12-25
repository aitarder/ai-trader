"""Rutas de ``/bot-local`` (S39): el bot dentro de la app. La lógica está en ``bot_local``, ``gateway_local``,
``tailscale_app`` e ``importar``; aquí, el cableado.

Quién puede qué: leer el estado y arrancar/parar/reiniciar el motor vale para cualquier usuario con token (igual que el
kill-switch). Lo que toca archivos o claves del ordenador (preparar IB Gateway, descargar IBC, importar, cambiar la
configuración) solo se acepta desde este mismo ordenador (127.0.0.1): un compañero por Tailscale no puede.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

from product_api import importar, tailscale_app
from product_api.bot_local import BotLocalService
from product_api.competicion import CompetitionRunner
from product_api.conexiones import ConexionesService
from product_api.gateway_local import GatewayError, GatewayManager
from product_api.instalar_app import Installer

LOCAL_CLIENTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})


class BotLocalHub:
    """Motor + IB Gateway + Tailscale + importar, con una sola puerta de entrada."""

    def __init__(
        self,
        home: Path,
        conexiones: ConexionesService,
        *,
        service: BotLocalService | None = None,
        gateway: GatewayManager | None = None,
        listener: tailscale_app.TeamListener | None = None,
        tailscale: Callable[..., dict[str, Any]] = tailscale_app.estado,
        tailscale_installer: Installer | None = None,
    ) -> None:
        self.home = home
        self.service = service or BotLocalService(home)
        self.gateway = gateway or GatewayManager(
            home, get_secret=conexiones.get_secret, set_env=conexiones.set_env_value
        )
        self.listener = listener or tailscale_app.TeamListener()
        self._tailscale = tailscale
        self.tailscale_installer = tailscale_installer or tailscale_app.tailscale_installer(home)
        self.competition = CompetitionRunner(home, lambda: self.service.config.activo)
        self.port = 8765
        self._panel_wake = threading.Event()
        self._panel_stop = threading.Event()

    def tailscale(self) -> dict[str, Any]:
        return self._tailscale(
            port=self.port, panel_equipo=self.service.config.panel_equipo, escuchando=self.listener.listening
        )

    def estado(self) -> dict[str, Any]:
        gw = self.gateway.estado()
        return {
            "activo": self.service.config.activo,
            "config": self.service.config.as_dict(),
            "motor": self.service.motor_status(),
            "gateway": gw,
            "equipo": {
                "escuchando": self.listener.listening,
                "direccion": self.listener.address,
                "problema": self.listener.problem,
            },
        }

    def autostart(self) -> None:
        """Al abrir la app, con el modo «este ordenador es el bot» activo: Gateway (si IBC está listo) y motor."""
        cfg = self.service.config
        if not cfg.activo:
            return
        if cfg.gateway_automatico and self.gateway.ini.exists() and not self.gateway.supervisor.running:
            with contextlib.suppress(GatewayError):
                self.gateway.start()
        self.service.autostart()

    def start_team_listener(self, app: Any, *, port: int, ip: str | None, allowed: bool, why_not: str | None) -> bool:
        self.port = port
        if not self.service.config.panel_equipo:
            return False
        return self.listener.start(app, ip=ip, port=port, allowed=allowed, why_not=why_not)

    def watch_team_listener(self, start: Callable[[], None], every: float = 30.0) -> threading.Thread:
        """Mantiene el panel del equipo y del móvil según ``panel_equipo``: lo abre, lo reintenta y lo cierra.

        Tras reiniciar el ordenador, la app suele arrancar antes que Tailscale: con un solo intento, el móvil se quedaba
        sin acceso hasta volver a abrir la app. También aplica al momento el interruptor de Ajustes y, si la dirección
        deja de contestar (hibernación, Tailscale con otra cuenta), la vuelve a abrir."""

        def loop() -> None:
            while not self._panel_stop.is_set():
                self._panel_wake.clear()
                try:
                    if not self.service.config.panel_equipo:
                        if self.listener.address is not None:
                            self.listener.stop()
                    elif not self.listener.listening or self.listener.lost():
                        start()
                except Exception as exc:  # el panel del móvil nunca debe afectar al bot
                    self.listener.problem = f"No se ha podido abrir el panel a tu red: {exc}"
                self._panel_wake.wait(every)

        thread = threading.Thread(target=loop, name="vigilar-panel-equipo", daemon=True)
        thread.start()
        return thread

    def apply_panel(self) -> None:
        """Que el cambio de ``panel_equipo`` se note ya, sin esperar a la siguiente vuelta."""
        self._panel_wake.set()

    def shutdown(self) -> None:
        self._panel_stop.set()
        self._panel_wake.set()
        self.competition.shutdown()
        self.listener.stop()
        self.gateway.supervisor.stop(timeout=10)
        self.service.shutdown()


class ConfigIn(BaseModel):
    activo: bool | None = None
    mantener_despierto: bool | None = None
    gateway_automatico: bool | None = None
    panel_equipo: bool | None = None


class PrepararIn(BaseModel):
    usuario: str | None = Field(default=None, max_length=80)
    password: str | None = Field(default=None, max_length=200)
    cuenta: str | None = Field(default=None, max_length=40)


class ImportarIn(BaseModel):
    carpeta: str = Field(max_length=500)
    sobrescribir: bool = False
    con_datos: bool = False


def _with_program(state: dict[str, Any], installer: Installer, detect: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Al acabar (listo o manual) vuelve a detectar y añade el estado del programa."""
    if state["fase"] in ("listo", "manual") and not installer.running:
        return {**state, "programa": detect()}
    return state


def add_routes(
    app: FastAPI,
    hub: BotLocalHub,
    deps: Sequence[Any],
    log: Callable[[Request, str, dict[str, Any]], None] | None = None,
) -> None:
    guard = list(deps)

    def only_local(request: Request) -> None:
        host = request.client.host if request.client else ""
        if host not in LOCAL_CLIENTS:
            raise HTTPException(403, "Esto solo se puede hacer desde el ordenador del bot, no a distancia.")

    def note(request: Request, action: str, detail: dict[str, Any]) -> None:
        if log:
            log(request, action, detail)

    @app.get("/bot-local/estado", dependencies=guard)
    def estado() -> dict[str, Any]:
        return hub.estado()

    @app.put("/bot-local/config", dependencies=guard)
    def config(body: ConfigIn, request: Request) -> dict[str, Any]:
        only_local(request)
        patch = body.model_dump(exclude_none=True)
        try:
            data = hub.service.set_config(patch)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        hub.apply_panel()
        note(request, "bot_local_config", patch)
        return {"config": data}

    @app.post("/bot-local/motor/{accion}", dependencies=guard)
    def motor(accion: str, request: Request) -> dict[str, Any]:
        actions = {
            "arrancar": hub.service.start_motor,
            "parar": hub.service.stop_motor,
            "reiniciar": hub.service.restart_motor,
        }
        if accion not in actions:
            raise HTTPException(404, "Acciones: arrancar, parar, reiniciar.")
        try:
            data = actions[accion]()
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        note(request, f"motor_{accion}", {})
        return data

    @app.get("/bot-local/motor/log", dependencies=guard)
    def motor_log(lineas: int = 200) -> dict[str, Any]:
        return {"lineas": hub.service.motor_log_lines(lineas)}

    @app.get("/bot-local/gateway", dependencies=guard)
    def gateway() -> dict[str, Any]:
        return hub.gateway.estado()

    @app.get("/bot-local/gateway/log", dependencies=guard)
    def gateway_log(lineas: int = 200) -> dict[str, Any]:
        return {"lineas": hub.gateway.log_lines(lineas)}

    @app.post("/bot-local/gateway/preparar", dependencies=guard)
    def preparar(body: PrepararIn, request: Request) -> dict[str, Any]:
        only_local(request)
        try:
            out = hub.gateway.configure(body.usuario, body.password, body.cuenta)
        except GatewayError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(422, f"No se ha podido descargar o escribir IBC: {exc}") from exc
        note(request, "gateway_preparar", {})  # nunca el usuario ni la contraseña
        return out

    @app.post("/bot-local/gateway/instalar", dependencies=guard)
    def gateway_instalar(request: Request) -> dict[str, Any]:
        only_local(request)
        out = hub.gateway.installer.start()
        note(request, "gateway_instalar", {})
        return _with_program(out, hub.gateway.installer, hub.gateway.estado)

    @app.get("/bot-local/gateway/instalar/estado", dependencies=guard)
    def gateway_instalar_estado() -> dict[str, Any]:
        return _with_program(hub.gateway.installer.estado(), hub.gateway.installer, hub.gateway.estado)

    @app.post("/bot-local/tailscale/instalar", dependencies=guard)
    def tailscale_instalar(request: Request) -> dict[str, Any]:
        only_local(request)
        out = hub.tailscale_installer.start()
        note(request, "tailscale_instalar", {})
        return _with_program(out, hub.tailscale_installer, hub.tailscale)

    @app.get("/bot-local/tailscale/instalar/estado", dependencies=guard)
    def tailscale_instalar_estado() -> dict[str, Any]:
        return _with_program(hub.tailscale_installer.estado(), hub.tailscale_installer, hub.tailscale)

    @app.post("/bot-local/gateway/{accion}", dependencies=guard)
    def gateway_accion(accion: str, request: Request) -> dict[str, Any]:
        actions = {"arrancar": hub.gateway.start, "parar": hub.gateway.stop, "reiniciar": hub.gateway.restart}
        if accion not in actions:
            raise HTTPException(404, "Acciones: preparar, arrancar, parar, reiniciar.")
        try:
            out = actions[accion]()
        except GatewayError as exc:
            raise HTTPException(422, str(exc)) from exc
        note(request, f"gateway_{accion}", {})
        return out

    @app.get("/bot-local/tailscale", dependencies=guard)
    def tailscale() -> dict[str, Any]:
        return hub.tailscale()

    @app.get("/bot-local/importar", dependencies=guard)
    def importar_detectar() -> dict[str, Any]:
        return {"encontrados": importar.detect(), "destino": str(hub.home), "importado": importar.imported(hub.home)}

    @app.post("/bot-local/importar", dependencies=guard)
    def importar_ahora(body: ImportarIn, request: Request) -> dict[str, Any]:
        only_local(request)
        try:
            out = importar.import_bot(
                Path(body.carpeta), hub.home, overwrite=body.sobrescribir, with_data=body.con_datos
            )
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(422, f"No se ha podido copiar: {exc}") from exc
        note(request, "importar_bot", {"origen": out["origen"], "copiados": len(out["copiados"])})
        return out
