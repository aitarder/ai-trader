@echo off
rem Windows: doble clic para arrancar AI Trader. Cierra esta ventana para pararlo todo.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Primero ejecuta Instalar.bat
  pause
  exit /b 1
)
.venv\Scripts\python.exe -m tools.arrancar %*
