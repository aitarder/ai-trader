"""``python -m product_api [--puerto 8765] [--host <ip>] [--silencioso]``: arranca la API.

Por defecto escucha solo en 127.0.0.1. Con ``--host`` (p. ej. la IP de Tailscale) se abre al equipo, pero solo si hay
tokens configurados (``TEAM_USERS`` o ``API_TOKEN`` en el ``.env``); si no, no arranca (S23)."""

from __future__ import annotations

import argparse
import sys

from product_api import equipo, red
from product_api.app import ApiSettings, create_app


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m product_api", description="API local de AI Trader (S6)")
    parser.add_argument("--puerto", type=int, default=8765)
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="dirección donde escuchar (por defecto 127.0.0.1; para el equipo, la IP de Tailscale)",
    )
    parser.add_argument(
        "--silencioso",
        action="store_true",
        help="no apuntar cada petición (para el panel siempre encendido: la app pregunta cada pocos segundos)",
    )
    args = parser.parse_args()
    try:
        settings = ApiSettings.load()
    except ValueError as exc:
        print(f"Configuración del equipo no válida: {exc}", file=sys.stderr)
        return 2
    problem = equipo.check_exposed_host(args.host, users=settings.team_users, api_token=settings.token)
    if problem:
        print(problem, file=sys.stderr)
        return 2
    try:
        import uvicorn  # type: ignore[import-not-found,unused-ignore]
    except ImportError:
        print('falta uvicorn: pip install -e ".[api]"', file=sys.stderr)
        return 2
    if args.host not in equipo.LOCAL_HOSTS:
        who = ", ".join(u.name for u in settings.team_users) or "API_TOKEN único"
        print(f"Modo equipo: escuchando en {args.host}:{args.puerto} (acceso: {who})")
    app = create_app(settings)
    app.state.notifier.start()  # S28: avisos al móvil (ntfy) en segundo plano; sin tema no manda nada
    if settings.ntfy.enabled:
        print(f"Avisos al móvil encendidos (ntfy, tema {settings.ntfy.topic[:4]}…)")
    uvicorn.run(app, host=args.host, port=args.puerto, access_log=not args.silencioso, loop=red.event_loop())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
