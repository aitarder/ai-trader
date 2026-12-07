#!/bin/bash
# Linux: ./arrancar.sh  (o ./arrancar.sh --sin-motor)
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then
  echo "Primero ejecuta Instalar.command."; read -r -p "Pulsa Intro para cerrar..." _; exit 1
fi
.venv/bin/python -m tools.arrancar "$@"
