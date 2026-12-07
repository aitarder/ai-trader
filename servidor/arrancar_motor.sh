#!/bin/sh
# Arranque del motor dentro del contenedor "motor" (lo llama la imagen de servidor/Dockerfile).
# Monta la orden python -m engine.live --bucle con las opciones de servidor/.env y la ejecuta.
#
# Docker relanza el contenedor si el motor se cae (p. ej. un corte de red). Pero hay paradas que NO deben repetirse
# en bucle: un error de configuración (código 2) o un descuadre de posiciones al arrancar (código 4) necesitan a una
# persona. En esos casos el contenedor se queda quieto y explica qué pasa en los logs (./bot.sh logs).
set -u

esperar_a_una_persona() {
  echo "$1" >&2
  echo "El motor queda PARADO hasta que lo arregles y ejecutes: ./bot.sh reiniciar" >&2
  # Quieto para siempre (sin relanzar ni mandar órdenes). "exec sleep" para que ./bot.sh parar lo pare al momento.
  exec sleep infinity
}

# Seguridad: este servidor solo opera en paper. La cuenta debe empezar por DU (además, execution/settings.py
# rechaza los puertos de dinero real y el broker comprueba la cuenta al conectar).
case "${IBKR_ACCOUNT:-}" in
  DU*|DF*) ;;
  *) esperar_a_una_persona "ERROR: IB_CUENTA='${IBKR_ACCOUNT:-}' no es una cuenta paper (DU...). No arranco." ;;
esac

opciones="--bucle"

# --ignorar: posiciones de IBKR que el sistema no toca ni cuenta (p. ej. las 1000 NVDA previas). Vacío = ninguna.
if [ -n "${IB_IGNORAR:-}" ]; then
  if python -m engine.live --help 2>/dev/null | grep -q -- "--ignorar"; then
    opciones="$opciones --ignorar $IB_IGNORAR"
  else
    echo "AVISO: IB_IGNORAR=$IB_IGNORAR, pero esta versión del motor no tiene --ignorar; se ignora." >&2
  fi
fi

# --adoptar-posiciones: solo si el usuario lo pidió (ADOPTAR_POSICIONES=si) y esta versión del motor lo tiene.
case "${ADOPTAR_POSICIONES:-no}" in
  si|sí|SI|Si|yes|true|1)
    if python -m engine.live --help 2>/dev/null | grep -q -- "--adoptar-posiciones"; then
      opciones="$opciones --adoptar-posiciones"
    else
      echo "AVISO: ADOPTAR_POSICIONES=si, pero esta versión del motor no tiene --adoptar-posiciones; se ignora." >&2
    fi
    ;;
esac

# Opciones extra escritas a mano en servidor/.env (p. ej. --capital 10000). Vacío = ninguna.
if [ -n "${BOT_OPCIONES:-}" ]; then
  opciones="$opciones $BOT_OPCIONES"
fi

echo "Motor: python -m engine.live $opciones (cuenta ${IBKR_ACCOUNT}, Gateway ${IBKR_HOST:-?}:${IBKR_PORT:-?})"
# shellcheck disable=SC2086  # las opciones se separan por espacios a propósito
python -m engine.live $opciones
codigo=$?

case "$codigo" in
  2) esperar_a_una_persona "El motor no pudo arrancar por la configuración (código 2): mira el mensaje de arriba." ;;
  4) esperar_a_una_persona "Descuadre de posiciones con IBKR al arrancar (código 4). Pon el símbolo en IB_IGNORAR
o usa ADOPTAR_POSICIONES=si en servidor/.env (lee la guía, apartado 'Posiciones que ya tenías')." ;;
esac
exit "$codigo"   # cualquier otro final: Docker lo vuelve a lanzar
