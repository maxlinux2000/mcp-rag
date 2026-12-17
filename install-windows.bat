@echo off
rem SPDX-License-Identifier: AGPL-3.0-or-later
rem Copyright (C) 2026 maxlinux2000
rem Instalador de mcp-rag para Windows: doble clic. Ejecuta install.ps1 (sin cambiar la politica de scripts del sistema).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
set RC=%ERRORLEVEL%
echo.
if not "%RC%"=="0" echo El instalador ha terminado con errores (codigo %RC%).
pause
exit /b %RC%
