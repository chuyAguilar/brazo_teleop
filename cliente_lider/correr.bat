@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul

if not exist ".venv\Scripts\python.exe" (
  echo Falta instalar: doble clic primero en  instalar.bat
  pause
  exit /b 1
)
if not exist "config.txt" (
  copy /y config.ejemplo.txt config.txt >nul
  echo Se creo config.txt — EDITALO con la URL del servidor y el token,
  echo guarda, y vuelve a dar doble clic en correr.bat
  start "" notepad config.txt
  exit /b 1
)

echo SEGURIDAD: lider a 5V (nunca el eliminador de 12V del follower).
echo El lider va SIN torque: sostenlo, si lo sueltas cae.
echo Teclas: ESPACIO=PARO   X=rearmar   ESC=salir
echo.
".venv\Scripts\python" lider_main.py --config config.txt %*
echo.
pause
