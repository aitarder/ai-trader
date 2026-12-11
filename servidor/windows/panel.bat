@echo off
rem Panel de AI Trader abierto a TUS aparatos (Mac, movil) por Tailscale. Lo lanza la tarea "AI Trader - Panel" al
rem iniciar sesion (la crea Preparar_panel_remoto.bat). Escucha solo en la direccion 100.x de Tailscale y pide el
rem token de TEAM_USERS (.env): nada se abre a internet. No toca el motor: solo lee lo que este guarda.
rem Si se cae, se relanza al minuto. Si falta TEAM_USERS (codigo 2) se para: hay que ejecutar el preparador.
setlocal EnableDelayedExpansion
cd /d "%~dp0..\.."
if not exist engine_state mkdir engine_state
set LOG=engine_state\panel.log
set PY=.venv\Scripts\python.exe
rem Salida en UTF-8 (la consola de Windows, cp1252, rompe con caracteres como la flecha de los backtests).
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
if not exist %PY% (
  echo No existe .venv: ejecuta primero Preparar_servidor_Windows.bat >> %LOG%
  exit /b 2
)

:bucle
set IP=
for /f "usebackq delims=" %%i in (`"%ProgramFiles%\Tailscale\tailscale.exe" ip -4 2^>nul`) do if not defined IP set IP=%%i
if not defined IP (
  echo [%date% %time%] Tailscale aun no tiene direccion ^(arrancando o sin sesion^); reintento en 30 s >> %LOG%
  timeout /t 30 /nobreak >nul
  goto bucle
)
echo [%date% %time%] Panel en http://!IP!:8765 >> %LOG%
%PY% -m product_api --host !IP! --silencioso >> %LOG% 2>&1
set CODIGO=!errorlevel!
if "!CODIGO!"=="2" goto parado
echo [%date% %time%] El panel termino con codigo !CODIGO!; se relanza en 60 segundos >> %LOG%
timeout /t 60 /nobreak >nul
goto bucle

:parado
echo [%date% %time%] Panel PARADO: falta TEAM_USERS en .env o no es valido. Ejecuta servidor\windows\Preparar_panel_remoto.bat >> %LOG%
exit /b 2
