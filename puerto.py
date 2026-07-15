"""Resolución del puerto serie del follower por su serial USB.

Los /dev/ttyACM* se reordenan entre arranques; /dev/serial/by-id/ es estable.
Si la placa del follower no aparece, se ABORTA con un mensaje útil. A propósito
NO hay caída de respaldo a un ttyACM fijo: podría ser la placa del leader
(que se alimenta a 5V) y hablarle como follower sería peligroso.
"""

import glob
import os

from config import SERIAL_PLACA_FOLLOWER

RUTA_BY_ID = "/dev/serial/by-id"


def resolver_puerto(serial: str = SERIAL_PLACA_FOLLOWER) -> str:
    """Devuelve la ruta real (/dev/ttyACM*) de la placa cuyo by-id contiene `serial`.

    Lanza RuntimeError con diagnóstico si no hay exactamente una coincidencia.
    """
    candidatos = sorted(glob.glob(os.path.join(RUTA_BY_ID, "*")))
    coincidencias = [p for p in candidatos if serial in os.path.basename(p)]

    if len(coincidencias) == 1:
        return os.path.realpath(coincidencias[0])

    if not candidatos:
        raise RuntimeError(
            f"No hay ningún dispositivo serie en {RUTA_BY_ID}/.\n"
            "¿Está conectado el cable USB de la placa del follower?\n"
            "(La alimentación de 12V es aparte: también debe estar puesta para leer los servos.)"
        )
    if not coincidencias:
        listado = "\n  ".join(candidatos)
        raise RuntimeError(
            f"Ningún dispositivo con serial {serial} en {RUTA_BY_ID}/.\n"
            f"Dispositivos presentes:\n  {listado}\n"
            "Verifica con: ls -l /dev/serial/by-id/"
        )
    listado = "\n  ".join(coincidencias)
    raise RuntimeError(
        f"Varios dispositivos coinciden con el serial {serial} (anómalo):\n  {listado}"
    )
