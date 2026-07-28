@echo off
setlocal
cd /d "%~dp0"
echo ============================================================
echo  Instalador del cliente del brazo LIDER (una sola vez)
echo  Sin torch, sin lerobot: 3 dependencias puras-Python.
echo ============================================================

rem -- localizar Python 3.10+ (python o el lanzador py) --------
set "PY=python"
where python >nul 2>nul
if errorlevel 1 (
  where py >nul 2>nul
  if errorlevel 1 (
    echo.
    echo ERROR: no se encontro Python. Instala Python 3.10 o mas nuevo
    echo desde https://www.python.org/downloads/  y MARCA la casilla
    echo "Add python.exe to PATH" durante la instalacion.
    pause
    exit /b 1
  )
  set "PY=py -3"
)
call %PY% -c "import sys; raise SystemExit(0 if sys.version_info >= (3,10) else 1)"
if errorlevel 1 (
  echo.
  echo ERROR: tu Python es demasiado viejo. Se necesita 3.10 o mas nuevo.
  pause
  exit /b 1
)

rem -- venv local ----------------------------------------------
if not exist ".venv\Scripts\python.exe" (
  echo Creando el entorno virtual .venv ...
  call %PY% -m venv .venv
  if errorlevel 1 (
    echo ERROR: no se pudo crear el venv.
    pause
    exit /b 1
  )
)

echo Instalando dependencias (segundos, nada que compilar)...
".venv\Scripts\python" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo.
  echo ERROR: fallo la instalacion de dependencias. ^(sin internet?^)
  pause
  exit /b 1
)

rem -- config local (el token JAMAS va en el codigo) -----------
if not exist "config.txt" (
  copy /y config.ejemplo.txt config.txt >nul
  echo.
  echo Se creo config.txt — EDITALO con la URL del servidor y el token.
  start "" notepad config.txt
)

echo.
echo ============================================================
echo  LISTO. Para operar: doble clic en  correr.bat
echo  (Diagnostico sin servidor: doble clic en  diagnostico.bat)
echo ============================================================
pause
