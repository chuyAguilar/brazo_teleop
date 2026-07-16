"""Fuente de comandos por TECLADO: stdin en modo crudo, sin dependencias.

Funciona en cualquier terminal (incluida una sesión SSH): no usa X11 ni
librerías de eventos de teclado. Solo Linux/Unix (termios).

El parseo está separado en funciones puras (`interpretar_bytes`,
`procesar_lote`) para poder probarlo sin terminal. El movimiento continuo
sale del autorepetir del propio terminal al mantener una tecla pulsada.

Robustez del parseo (cada punto responde a un fallo real detectado):
- Secuencias CSI completas (flechas CON modificadores, F-keys, Supr...):
  se consumen enteras (parámetros 0x20-0x3F hasta el byte final 0x40-0x7E),
  nunca dejan bytes residuales que muevan el brazo o cambien el paso.
- Secuencia partida entre sondeos (jitter de SSH): la cola incompleta se
  retiene como residuo y se antepone al siguiente lote; un ESC suelto solo
  significa "salir" cuando en el siguiente sondeo no llegó continuación.
- ESC seguido de una tecla normal (p. ej. ESC en medio del autorepeat):
  cuenta como salir, no se traga.
- PARO absoluto: si el lote contiene ESPACIO, se anulan los deltas y el
  rearme de ese mismo lote.
- Ráfagas no humanas (texto pegado): un lote de más de RAFAGA_MAX_BYTES
  se descarta entero con aviso.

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
    RAFAGA_MAX_BYTES,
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
  ESPACIO = PARO DE EMERGENCIA (corta el torque: el brazo queda SUELTO y CAE)
  X = rearmar tras un paro | ESC o Ctrl+C = salir | 1 / 2 = paso ÷2 / ×2
Notas: gripper: Y sube hacia 100 y H baja hacia 0 (confirma en la primera
prueba cuál es abrir y cuál cerrar). No uses las flechas (se ignoran).
Si la pantalla se congela, pulsa Ctrl+Q (control de flujo del terminal)."""

_ESC = 0x1B


def interpretar_bytes(datos: bytes, paso: float,
                      purgar_residuo: bool = False) -> tuple[Comando, float, bytes]:
    """Convierte bytes de stdin en un Comando (función pura).

    Devuelve (comando, paso_actualizado, residuo). El residuo es una
    secuencia de escape incompleta al final del lote, que el llamador debe
    anteponer al siguiente lote. Con purgar_residuo=True (no llegó nada
    nuevo en todo un tick), un ESC suelto se interpreta como salir y una
    CSI incompleta se descarta.
    """
    cmd = Comando()
    residuo = b""
    eventos = {motor: 0 for motor in MOTORES}
    i, n = 0, len(datos)

    while i < n:
        if datos[i] == _ESC:
            if i + 1 >= n:
                if purgar_residuo:
                    cmd.salir = True  # ESC suelto confirmado (sin continuación)
                else:
                    residuo = datos[i:]
                break
            siguiente = datos[i + 1:i + 2]
            if siguiente == b"[":
                # CSI: parámetros/intermedios 0x20-0x3F, byte final 0x40-0x7E
                j = i + 2
                while j < n and 0x20 <= datos[j] <= 0x3F:
                    j += 1
                if j < n and 0x40 <= datos[j] <= 0x7E:
                    i = j + 1  # secuencia completa: descartar entera
                else:
                    if not purgar_residuo:
                        residuo = datos[i:]  # incompleta: retener para el próximo lote
                    i = n
                continue
            if siguiente == b"O":
                # SS3 (algunas flechas/F-keys): ESC O <byte final>
                if i + 2 < n:
                    i += 3
                else:
                    if not purgar_residuo:
                        residuo = datos[i:]
                    i = n
                continue
            # ESC seguido de una tecla normal: el usuario pulsó ESC (salir)
            # en medio de otro tecleo; la tecla siguiente se procesa aparte.
            cmd.salir = True
            i += 1
            continue

        car = datos[i:i + 1].decode("utf-8", "ignore").lower()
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

    if cmd.paro:
        # El PARO tiene prioridad absoluta sobre lo demás del mismo lote.
        eventos = {}
        cmd.rearmar = False

    for motor, cuenta in eventos.items():
        if cuenta:
            cuenta = max(-MAX_EVENTOS_POR_TICK, min(MAX_EVENTOS_POR_TICK, cuenta))
            cmd.deltas[motor] = cuenta * paso * PASO_FACTOR.get(motor, 1.0)
    return cmd, paso, residuo


def procesar_lote(nuevos: bytes, residuo: bytes,
                  paso: float) -> tuple[Comando, float, bytes]:
    """Capa previa al parseo: descarta ráfagas no humanas (texto pegado) y
    resuelve el residuo de secuencias partidas entre sondeos."""
    if len(nuevos) > RAFAGA_MAX_BYTES:
        cmd = Comando()
        cmd.avisos.append(
            f"⚠ Entrada masiva descartada ({len(nuevos)} bytes): "
            "¿pegaste texto en la terminal?"
        )
        return cmd, paso, b""
    purgar = bool(residuo) and not nuevos
    return interpretar_bytes(residuo + nuevos, paso, purgar_residuo=purgar)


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
        self._residuo = b""

    def __enter__(self):
        self._attrs_previos = termios.tcgetattr(self.fd)
        nuevo = termios.tcgetattr(self.fd)
        nuevo[0] &= ~termios.IXON  # sin Ctrl+S/Ctrl+Q: un Ctrl+S accidental
        #   congelaría el display y bloquearía el bucle (y el paro) en el write
        nuevo[3] &= ~(termios.ICANON | termios.ECHO)  # sin modo línea ni eco
        nuevo[6][termios.VMIN] = 0   # lecturas no bloqueantes
        nuevo[6][termios.VTIME] = 0
        termios.tcsetattr(self.fd, termios.TCSADRAIN, nuevo)
        # Descartar lo tecleado durante preflight/conexión: que ninguna tecla
        # vieja mueva el brazo o dispare un paro en el primer tick.
        termios.tcflush(self.fd, termios.TCIFLUSH)
        return self

    def __exit__(self, *exc):
        if self._attrs_previos is not None:
            # TCSAFLUSH: restaura y DESCARTA la entrada pendiente (autorepeat
            # residual), para que no ensucie el prompt de seguridad del cierre.
            termios.tcsetattr(self.fd, termios.TCSAFLUSH, self._attrs_previos)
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
        cmd, self.paso, self._residuo = procesar_lote(
            self._leer_pendiente(), self._residuo, self.paso
        )
        return cmd

    def descripcion_paso(self) -> str:
        return f"paso {self.paso:.2f}"
