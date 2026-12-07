#!/bin/bash
# Mac: doble clic para instalar AI Trader (la primera vez puede que tengas que hacer clic derecho → Abrir).
cd "$(dirname "$0")" || exit 1
PY=""
for c in python3.13 python3.12 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 12))'; then PY="$c"; break; fi
done
if [ -z "$PY" ]; then
  echo "Hace falta Python 3.12 o más nuevo: https://www.python.org/downloads/"
  read -r -p "Pulsa Intro para cerrar..." _; exit 1
fi
"$PY" tools/instalar.py
read -r -p "Pulsa Intro para cerrar..." _
