#!/bin/bash
# Mando a distancia del bot en el servidor. El instalador lo deja como la orden "bot" (escribe: bot ayuda).
set -euo pipefail

[ "$(id -u)" -eq 0 ] || exec sudo "$(readlink -f "${BASH_SOURCE[0]}")" "$@"   # Docker necesita administrador

SERVIDOR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
REPO="$(dirname "$SERVIDOR")"
cd "$SERVIDOR"
dc() { docker compose "$@"; }

ayuda() {
  cat <<'TXT'
Uso: bot <orden>

  estado              Qué está corriendo, dinero y posiciones (según la última foto del motor)
  logs                Ver lo que hace el motor en directo (salir: Ctrl+C)
  logs-gateway        Ver IB Gateway (login, aviso de 2FA en el móvil...). Salir: Ctrl+C
  arrancar            Arranca IB Gateway y el motor (también arrancan solos al encender el servidor)
  parar               Para los dos (no se borra nada). Para volver: bot arrancar
  reiniciar           Reinicia los dos (p. ej. tras cambiar servidor/.env)
  kill-switch MOTIVO  Freno de emergencia: no entra nada nuevo y cierra las posiciones del bot en el siguiente paso
  reanudar QUIEN      Quita el freno de emergencia (queda apuntado quién)
  actualizar [ZIP]    Instala una versión nueva desde el ZIP de GitHub (por defecto ai-trader-main.zip, el que
                      subiste junto a la carpeta ai-trader-main)
  ayuda               Esta ayuda
TXT
}

mandar_orden() {  # escribe una orden en el buzón del motor (engine_state/commands.jsonl); la recoge en segundos
  dc run --rm --no-deps -T --entrypoint python motor -c '
import sys
from pathlib import Path
from engine.control import CommandInbox
CommandInbox(Path("engine_state/commands.jsonl")).send(sys.argv[1], {sys.argv[2]: sys.argv[3]})
' "$1" "$2" "$3"
}

estado() {
  dc ps
  echo
  python3 - "$REPO/engine_state/status.json" <<'PY'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
if not p.exists():
    print("El motor aún no ha dado ningún paso (normal con los mercados cerrados o recién instalado).")
    raise SystemExit
s = json.loads(p.read_text(encoding="utf-8"))
ks = s.get("kill_switch") or {}
print(f"Última foto del motor: {s.get('as_of')}  (modo {s.get('mode')})")
print(f"Equity {s.get('equity', 0):,.2f} · cash {s.get('cash', 0):,.2f} · capital asignado {s.get('allocated_capital', 0):,.2f}")
print("Kill-switch: " + (f"ACTIVO ({ks.get('reason')})" if ks.get("active") else "apagado"))
pos = s.get("positions") or []
print(f"Posiciones del bot: {len(pos)}")
for x in pos:
    print(f"  {x['symbol']}: {x['quantity']:g} a {x['avg_price']:.2f} (último {x.get('last_price') or 0:.2f}, stop {x.get('stop')})")
PY
  echo
  echo "Últimas líneas del motor:"
  dc logs --tail 8 motor
}

actualizar() {
  local zip="${1:-$(dirname "$REPO")/ai-trader-main.zip}"
  [ -f "$zip" ] || { echo "No encuentro $zip. Súbelo primero (guía, apartado 'Actualizar')."; exit 1; }
  local tmp
  tmp="$(mktemp -d)"
  python3 -m zipfile -e "$zip" "$tmp"
  local nuevo
  nuevo="$(find "$tmp" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
  [ -f "$nuevo/servidor/docker-compose.yml" ] || { echo "Ese ZIP no parece AI Trader."; rm -rf "$tmp"; exit 1; }
  # Copia encima: servidor/.env, engine_state/, data_store/ y var/ no vienen en el ZIP, así que no se tocan.
  cp -a "$nuevo/." "$REPO/"
  rm -rf "$tmp"
  chmod +x "$SERVIDOR/bot.sh" "$SERVIDOR/instalar.sh" "$SERVIDOR/arrancar_motor.sh"
  dc pull ib-gateway
  dc up -d --build
  echo "Actualizado. Comprueba con: bot estado"
}

case "${1:-ayuda}" in
  estado) estado ;;
  logs) dc logs -f --tail 100 motor ;;
  logs-gateway) dc logs -f --tail 100 ib-gateway ;;
  arrancar) dc up -d --build ;;
  parar) dc stop ;;
  # «docker compose restart» arranca los mismos contenedores con los valores viejos: para que lo cambiado en
  # servidor/.env cuente hay que volver a crearlos (los datos y los ajustes del Gateway viven fuera de ellos).
  reiniciar) dc up -d --build --force-recreate ;;
  kill-switch)
    shift; motivo="${*:-desde el servidor}"
    mandar_orden kill_switch_on reason "$motivo"
    echo "Kill-switch pedido: '$motivo'. El motor lo aplica en segundos (compruébalo con: bot logs)." ;;
  reanudar)
    shift; quien="${*:-}"
    [ -n "$quien" ] || { echo "Di quién lo reanuda, p. ej.: bot reanudar Sebastian"; exit 1; }
    mandar_orden kill_switch_off who "$quien"
    echo "Reanudación pedida por $quien." ;;
  actualizar) shift; actualizar "${1:-}" ;;
  ayuda|-h|--help) ayuda ;;
  *) echo "Orden desconocida: $1"; echo; ayuda; exit 1 ;;
esac
