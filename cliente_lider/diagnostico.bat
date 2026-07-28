@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul

if not exist ".venv\Scripts\python.exe" (
  echo Falta instalar: doble clic primero en  instalar.bat
  pause
  exit /b 1
)

echo Modo DIAGNOSTICO (--solo-leer): no se conecta a ningun servidor.
echo Detecta el COM del lider y muestra la pose normalizada en vivo.
echo Es la herramienta del cross-check contra lerobot (paso 5).
echo.
".venv\Scripts\python" lider_main.py --solo-leer %*
echo.
pause
