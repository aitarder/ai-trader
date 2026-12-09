@echo off
rem Motor de AI Trader en Windows, siempre encendido (lo lanza el Programador de tareas al iniciar sesion).
rem Ejecuta python -m engine.live --bucle y, si se cae (corte de red, reinicio de IB Gateway, vigilante si se cuelga...), lo vuelve a lanzar
rem al minuto. Hay paradas que NO se repiten porque necesitan a una persona: configuracion (codigo 2) y descuadre de
rem posiciones al arrancar (codigo 4). La conexion (puerto 4002, cuenta DU..., IBKR_IGNORAR) sale de .env.
setlocal
cd /d "%~dp0..\.."
if not exist engine_state mkdir engine_state
set LOG=engine_state\motor.log
set PY=.venv\Scripts\python.exe
rem Salida en UTF-8: la consola de Windows (cp1252) rompe con caracteres como la flecha.
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
if not exist %PY% (
  echo No existe .venv: ejecuta primero Instalar.bat >> %LOG%
  exit /b 2
)

rem Espera a que IB Gateway haya entrado (arranca a la vez al iniciar sesion).
timeout /t 90 /nobreak >nul

:bucle
echo [%date% %time%] Arranca el motor (python -m engine.live --bucle) >> %LOG%
%PY% -m engine.live --bucle >> %LOG% 2>&1
set CODIGO=%errorlevel%
if "%CODIGO%"=="2" goto parado
if "%CODIGO%"=="4" goto parado
echo [%date% %time%] El motor termino con codigo %CODIGO%; se relanza en 60 segundos >> %LOG%
timeout /t 60 /nobreak >nul
goto bucle

:parado
echo [%date% %time%] Motor PARADO (codigo %CODIGO%): configuracion o descuadre de posiciones con IBKR. >> %LOG%
echo Revisa el mensaje de arriba (guia: servidor\GUIA_WINDOWS.md, "Si algo va mal") y reinicia el ordenador o >> %LOG%
echo ejecuta de nuevo la tarea "AI Trader - Motor" en el Programador de tareas. >> %LOG%
exit /b %CODIGO%
