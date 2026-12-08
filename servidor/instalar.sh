#!/bin/bash
# Instala AI Trader en un servidor Ubuntu recién creado (24.04, Intel/AMD o ARM; en la nube o un ordenador de casa).
# Se ejecuta UNA vez:
#     sudo bash servidor/instalar.sh
# Hace: actualiza el sistema, instala Docker, cierra el cortafuegos (solo SSH), te pide los datos de IBKR paper,
# los guarda en servidor/.env y servidor/ib_password.txt (solo los lee root) y arranca IB Gateway + el motor.
# Se puede repetir sin miedo.
set -euo pipefail

SERVIDOR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
REPO="$(dirname "$SERVIDOR")"
ENV_FILE="$SERVIDOR/.env"

paso() { echo; echo "==> $*"; }

[ "$(id -u)" -eq 0 ] || exec sudo bash "$0" "$@"   # necesita ser administrador
command -v apt-get >/dev/null || { echo "Este instalador es para Ubuntu/Debian."; exit 1; }

paso "1/6 Actualizando el sistema (unos minutos)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get upgrade -y
apt-get install -y ca-certificates curl ufw unattended-upgrades

paso "2/6 Instalando Docker"
if ! docker compose version >/dev/null 2>&1; then
  apt-get install -y docker.io docker-compose-v2 || {
    # Si la versión de Ubuntu no trae docker-compose-v2, el instalador oficial de Docker.
    curl -fsSL https://get.docker.com | sh
  }
fi
systemctl enable --now docker

paso "3/6 Cortafuegos: solo se puede entrar por SSH; nada del bot queda abierto a internet"
if [ "$(cat /sys/class/dmi/id/chassis_asset_tag 2>/dev/null)" = "OracleCloud.com" ]; then
  # Oracle Cloud ya trae un cortafuegos (iptables) que solo deja pasar SSH, y avisa de que activar ufw encima
  # puede dejar el servidor sin arrancar. No se toca.
  echo "Oracle Cloud: se mantiene su cortafuegos (solo SSH)."
else
  ufw allow OpenSSH >/dev/null
  ufw --force enable >/dev/null
  ufw status | head -n 5
fi

if [ "$(systemd-detect-virt 2>/dev/null || true)" = "none" ]; then
  paso "Ordenador propio: que no se duerma nunca y que el Mac lo encuentre como aitrader.local"
  # Sin suspensión ni hibernación (en un portátil, tampoco al cerrar la tapa).
  systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target >/dev/null 2>&1 || true
  mkdir -p /etc/systemd/logind.conf.d
  printf '[Login]\nHandleLidSwitch=ignore\nHandleLidSwitchExternalPower=ignore\nHandleLidSwitchDocked=ignore\n' \
    > /etc/systemd/logind.conf.d/aitrader-sin-suspender.conf
  systemctl restart systemd-logind || true
  # Nombre en la red de casa: desde el Mac basta con  ssh USUARIO@NOMBRE.local
  apt-get install -y avahi-daemon
  systemctl enable --now avahi-daemon
  ufw allow 5353/udp comment 'nombre .local en la red de casa' >/dev/null 2>&1 || true
  echo "Este ordenador se llama $(hostname).local en tu red."
fi

paso "4/6 Memoria de reserva (swap de 2 GB, por si acaso)"
if ! swapon --show | grep -q .; then
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  echo "swap creada"
else
  echo "ya había swap"
fi

paso "5/6 Tus datos de IBKR PAPER (se guardan solo en este servidor, en servidor/.env)"
if [ -f "$ENV_FILE" ] && grep -q '^IB_USUARIO=.\+' "$ENV_FILE" && [ -s "$SERVIDOR/ib_password.txt" ]; then
  echo "servidor/.env ya existe: lo dejo como está (para cambiarlo: nano $ENV_FILE y luego: bot reiniciar)."
else
  cp "$SERVIDOR/plantilla.env" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  read -r -p "Usuario de la cuenta PAPER de IBKR: " usuario
  read -r -s -p "Contraseña de la cuenta PAPER (no se ve al escribir): " clave; echo
  read -r -p "Número de cuenta paper [DUR933797]: " cuenta
  cuenta="${cuenta:-DUR933797}"
  case "$cuenta" in DU*|DF*) ;; *) echo "La cuenta debe empezar por DU (paper). Vuelve a ejecutar el instalador."; rm -f "$ENV_FILE"; exit 1 ;; esac
  # La contraseña va a su propio archivo (sin salto de línea): así ningún símbolo ($, #, comillas...) se rompe.
  ( umask 077; printf '%s' "$clave" > "$SERVIDOR/ib_password.txt" )
  # El Gateway corre dentro de su contenedor con el usuario 1000: solo él (y el administrador) pueden leerlo.
  chown 1000:1000 "$SERVIDOR/ib_password.txt"
  sed -i "s/^IB_USUARIO=.*/IB_USUARIO=${usuario//\//\\/}/; s/^IB_CUENTA=[^ #]*/IB_CUENTA=$cuenta/" "$ENV_FILE"
  echo "Guardado en servidor/.env y servidor/ib_password.txt (nadie más del servidor puede leerlos)."
fi

paso "6/6 Arrancando IB Gateway y el motor (la primera vez tarda 3-5 minutos en construir)"
mkdir -p "$REPO/engine_state" "$REPO/data_store" "$REPO/var"
chmod +x "$SERVIDOR/bot.sh" "$SERVIDOR/arrancar_motor.sh"
ln -sf "$SERVIDOR/bot.sh" /usr/local/bin/bot
cd "$SERVIDOR"
docker compose pull ib-gateway
docker compose up -d --build

cat <<'TXT'

=====================================================================
 Listo. AHORA MIRA EL MÓVIL: si IBKR te manda un aviso de inicio de
 sesión (IBKR Mobile / IB Key), apruébalo.
 Ver el login del Gateway:   bot logs-gateway   (salir: Ctrl+C)
 Ver el motor:               bot logs
 Resumen:                    bot estado
 Todas las órdenes:          bot ayuda
=====================================================================
TXT
