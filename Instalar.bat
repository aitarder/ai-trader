@echo off
rem Windows: doble clic para instalar AI Trader.
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (py -3 tools\instalar.py) else (python tools\instalar.py)
pause
