"""Fuente de comandos por TECLADO: stdin en modo crudo, sin dependencias.

Funciona en cualquier terminal (incluida una sesión SSH): no usa X11 ni
librerías de eventos de teclado. Solo Linux/Unix (termios).

El parseo de bytes está separado en `interpretar_bytes()` (función pura)
para poder probarlo sin terminal. El movimiento continuo sale del
autorepetir del propio terminal al mantener una tecla pulsada.

Esquema (fila superior = +, fila del medio = −), aprobado en el plan:
    Q/A shoulder_pan   W/S shoulder_lift   E/D elbow_flex
    R/F wrist_flex     T/G wrist_roll      Y/H gripper
    ESPACIO = PARO de emergencia | X = rearmar | ESC o Ctrl+C = salir
    1 / 2 = paso ÷2 / ×2
"""

import os
import select
import sys

try:
    import termios
except ImportError:  # Windows: solo para poder importar y probar el parseo
    termios = None

from config import (
    MAX_EVENTOS_POR_TICK,
    MOTORES,
    PASO_FACTOR,
    PASO_INICIAL,
    PASO_MAX,
    PASO_MIN,
)
from nucleo import Comando, EstadoBrazo, FuenteDeComandos

TECLAS_MAS = {
    "q": "shoulder_pan",
    "w": "shoulder_lift",
    "e": "elbow_flex",
    "r": "wrist_flex",
    "t": "wrist_roll",
    "y": "gripper",
}
TECLAS_MENOS = {
    "a": "shoulder_pan",
    "s": "shoulder_lift",
    "d": "elbow_flex",
    "f": "wrist_flex",
    "g": "wrist_roll",
    "h": "gripper",
}

AYUDA_TECLAS = """Teclas (mantén pulsada una tecla para movimiento continuo):
  Q/A shoulder_pan +/-    W/S shoulder_lift +/-   E/D elbow_flex +/-
  R/F wrist_flex  +/-     T/G wrist_roll   +/-    Y/H gripper    +/-
  ESPACIO = PARO de emergencia | X = rearmar | ESC o Ctrl+C = salir
  1 / 2 = paso ÷2 / ×2
Nota gripper: Y sube hacia 100 y H baja hacia 0; en la primera prueba
confirma cuál es abrir y cuál cerrar (depende de la calibración)."""


def interpretar_bytes(datos: bytes, paso: float) -> tuple[Comando, float]:
    """Convierte los bytes pendientes de stdin en un Comando (función pura).

    Devuelve (comando, paso_actualizado). Las secuencias de escape (flechas,
    F-keys) se descartan; solo un ESC suelto significa salir.
    """
    cmd = Comando()
    if not datos:
        return cmd, paso

    eventos = {motor: 0 for motor in MOTORES}
    i = 0
    while i < len(datos):
        byte = datos[i:i + 1]
        if byte == b"\x1b":
            if i + 1 >= len(datos):
                cmd.salir = True  # ESC suelto
                i += 1
                continue
            # Secuencia de escape (p. ej. flechas: ESC [ A): descartarla
            i += 1
            if datos[i:i + 1] in (b"[", b"O"):
                i += 2  # descarta '[' u 'O' y el byte final de la secuencia
            continue
        car = byte.decode("utf-8", "ignore").lower()
        i += 1
        if not car:
            continue
        if car == " ":
            cmd.paro = True
        elif car == "x":
            cmd.rearmar = True
        elif car == "1":
            paso = max(PASO_MIN, paso / 2)
        elif car == "2":
            paso = min(PASO_MAX, paso * 2)
        elif car in TECLAS_MAS:
            eventos[TECLAS_MAS[car]] += 1
        elif car in TECLAS_MENOS:
            eventos[TECLAS_MENOS[car]] -= 1
        # cualquier otra tecla se ignora

    for motor, cuenta in eventos.items():
        if cuenta:
            cuenta = max(-MAX_EVENTOS_POR_TICK, min(MAX_EVENTOS_POR_TICK, cuenta))
            cmd.deltas[motor] = cuenta * paso * PASO_FACTOR.get(motor, 1.0)
    return cmd, paso


class FuenteTeclado(FuenteDeComandos):
    """Lee stdin en modo crudo (sin línea, sin eco) mediante un context manager
    que SIEMPRE restaura el terminal al salir. Ctrl+C sigue vivo (ISIG on)."""

    def __init__(self, paso: float = PASO_INICIAL):
        if termios is None:
            raise RuntimeError("FuenteTeclado requiere Linux/Unix (módulo termios).")
        if not sys.stdin.isatty():
            raise RuntimeError("FuenteTeclado necesita una terminal interactiva (TTY).")
        self.fd = sys.stdin.fileno()
        self.paso = paso
        self._attrs_previos = None

    def __enter__(self):
        self._attrs_previos = termios.tcgetattr(self.fd)
        nuevo = termios.tcgetattr(self.fd)
        nuevo[3] &= ~(termios.ICANON | termios.ECHO)  # sin modo línea ni eco
        nuevo[6][termios.VMIN] = 0   # lecturas no bloqueantes
        nuevo[6][termios.VTIME] = 0
        termios.tcsetattr(self.fd, termios.TCSADRAIN, nuevo)
        return self

    def __exit__(self, *exc):
        if self._attrs_previos is not None:
            termios.tcsetattr(self.fd, termios.TCSADRAIN, self._attrs_previos)
            self._attrs_previos = None
        return False

    def _leer_pendiente(self) -> bytes:
        datos = b""
        while select.select([self.fd], [], [], 0)[0]:
            trozo = os.read(self.fd, 1024)
            if not trozo:
                break
            datos += trozo
            if len(datos) > 4096:  # tope defensivo
                break
        return datos

    def sondear(self, estado: EstadoBrazo) -> Comando:
        cmd, self.paso = interpretar_bytes(self._leer_pendiente(), self.paso)
        return cmd

    def descripcion_paso(self) -> str:
        return f"paso {self.paso:.2f}"
