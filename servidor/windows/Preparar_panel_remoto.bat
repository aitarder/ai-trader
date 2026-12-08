@echo off
rem Doble clic: deja el panel de AI Trader siempre encendido y visible desde tu Mac y tu movil por Tailscale
rem (guia: servidor\GUIA_WINDOWS.md, "Ver el panel desde el Mac y el movil"). No para el motor ni IB Gateway.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0preparar_panel.ps1"
