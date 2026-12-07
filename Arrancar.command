#!/bin/bash
# Mac: doble clic para arrancar AI Trader. Se abre en el navegador; cierra esta ventana para pararlo todo.
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "Primero ejecuta Instalar.command."; read -r -p "Pulsa Intro para cerrar..." _; exit 1
fi
.venv/bin/python -m tools.arrancar "$@"
