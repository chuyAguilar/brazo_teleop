#!/usr/bin/env bash
# Arranque plug-and-play del servidor en la Jetson.
#
#   ./arrancar.sh            (usa servidor.config; crea el ejemplo si falta)
#   bash arrancar.sh         (equivalente, por si el bit de ejecución se perdió)
#
# DISEÑO DE SEÑALES (crítico): este script NO gestiona procesos. Hace `exec`
# a python (arranque_jetson.py) y desaparece; en modo local, ese python hace
# a su vez `exec` al servidor. Resultado: Ctrl+C le llega DIRECTO a
# servidor_ws.py y su ceremonia de apagado (torque off avisado) corre
# entera. Aquí no hay ningún kill — no lo agregues.

set -u
cd "$(dirname "$0")"

# --- config local (el token vive SOLO en la Jetson, fuera de git) ---------
if [ ! -f servidor.config ]; then
  if [ -f servidor.config.ejemplo ]; then
    cp servidor.config.ejemplo servidor.config
    echo "Se creó servidor.config a partir del ejemplo."
    echo "EDÍTALO (token y modo) y vuelve a correr:  nano servidor.config"
    exit 1
  fi
  echo "ERROR: no hay servidor.config ni servidor.config.ejemplo en $(pwd)."
  exit 1
fi

# --- conda + env lerobot ---------------------------------------------------
if ! command -v conda >/dev/null 2>&1; then
  for base in "$HOME/miniconda3" "$HOME/anaconda3" "$HOME/miniforge3" \
              "$HOME/mambaforge" /opt/miniconda3; do
    if [ -f "$base/etc/profile.d/conda.sh" ]; then
      # shellcheck disable=SC1091
      . "$base/etc/profile.d/conda.sh"
      break
    fi
  done
fi
if ! command -v conda >/dev/null 2>&1; then
  echo "ERROR: no se encontró conda. En la Jetson debería estar en"
  echo "  ~/miniconda3 (o similar). Si vive en otra ruta, ejecuta antes:"
  echo "  source <ruta>/etc/profile.d/conda.sh"
  exit 1
fi
eval "$(conda shell.bash hook 2>/dev/null)" || true
if ! conda activate lerobot 2>/dev/null; then
  echo "ERROR: no se pudo activar el env 'lerobot' (¿existe?):"
  echo "  conda env list"
  exit 1
fi

# --- entregar el control a python (chequeos de deps y arranque allá) ------
exec python arranque_jetson.py "$@"
