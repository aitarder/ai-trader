@echo off
rem Doble clic: abre el panel de AI Trader (la app en el navegador) SIN lanzar otro motor: el motor ya corre solo.
cd /d "%~dp0..\.."
.venv\Scripts\python.exe -m tools.arrancar --sin-motor
pause
