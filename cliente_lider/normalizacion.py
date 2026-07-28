"""Normalización EXACTA de lerobot para el cliente ligero del líder.

REGLA (BRIEF Fase 2 §2.2 y orden del usuario): esto NO es una aproximación.
Las fórmulas están COPIADAS VERBATIM de lerobot v0.4.4 (la versión de la
Jetson) — si el cliente normalizara distinto, el líder y el follower no
empatarían. Fuentes exactas (leídas del tag v0.4.4):
  - src/lerobot/motors/motors_bus.py  -> SerialMotorsBus._normalize
  - src/lerobot/motors/encoding_utils.py -> encode/decode_sign_magnitude
  - src/lerobot/motors/feetech/tables.py -> registros y bits de signo sts3215

Datos duros que fijan el comportamiento (verificados en ese código):
  - El servo STS3215 aplica ÉL MISMO el homing offset (vive en su EEPROM,
    escrito al calibrar con lerobot): Present_Position llega YA ajustada.
    Por eso aquí el homing_offset del JSON NO se aplica a las lecturas —
    solo se usa para VERIFICAR que la EEPROM del líder coincide con el JSON
    (bus_lider.py). Aplicarlo dos veces sería un bug de frame.
  - Orden del read() de lerobot: crudo -> decode_sign_magnitude -> normalize.
  - Bits de signo del sts3215: Present_Position = bit 15, Homing_Offset = bit 11.
  - Modos de normalización del SO101 (config del teleoperador so101_leader):
    gripper = RANGE_0_100; el resto (incluido wrist_roll) = RANGE_M100_100.
  - drive_mode invierte el signo (en esta calibración es 0 en los 6).
"""

import json
import os

# Los 6 motores en orden de id de bus (1..6) — mismo orden y nombres que el
# servidor (config.MOTORES de brazo_teleop).
MOTORES = ["shoulder_pan", "shoulder_lift", "elbow_flex",
           "wrist_flex", "wrist_roll", "gripper"]

# Modo de normalización por motor (config so101 de lerobot; confirmado por el
# usuario en hardware: wrist_roll es RANGE_M100_100 como los demás).
RANGE_M100_100 = "RANGE_M100_100"
RANGE_0_100 = "RANGE_0_100"
MODOS_NORM = {m: RANGE_M100_100 for m in MOTORES}
MODOS_NORM["gripper"] = RANGE_0_100

# Registros del STS3215 (tables.py de lerobot v0.4.4).
REG_PRESENT_POSITION = 56   # 2 bytes, signo-magnitud bit 15
REG_HOMING_OFFSET = 31      # 2 bytes, signo-magnitud bit 11
REG_TORQUE_ENABLE = 40      # 1 byte
BIT_SIGNO_PRESENT_POSITION = 15
BIT_SIGNO_HOMING_OFFSET = 11


# --- Copia verbatim de lerobot v0.4.4: src/lerobot/motors/encoding_utils.py ---

def encode_sign_magnitude(value: int, sign_bit_index: int):
    """
    https://en.wikipedia.org/wiki/Signed_number_representations#Sign%E2%80%93magnitude
    """
    max_magnitude = (1 << sign_bit_index) - 1
    magnitude = abs(value)
    if magnitude > max_magnitude:
        raise ValueError(f"Magnitude {magnitude} exceeds {max_magnitude} (max for {sign_bit_index=})")

    direction_bit = 1 if value < 0 else 0
    return (direction_bit << sign_bit_index) | magnitude


def decode_sign_magnitude(encoded_value: int, sign_bit_index: int):
    """
    https://en.wikipedia.org/wiki/Signed_number_representations#Sign%E2%80%93magnitude
    """
    direction_bit = (encoded_value >> sign_bit_index) & 1
    magnitude_mask = (1 << sign_bit_index) - 1
    magnitude = encoded_value & magnitude_mask
    return -magnitude if direction_bit else magnitude


# --- Copia de lerobot v0.4.4: SerialMotorsBus._normalize, reducida a los dos
#     modos que usa el SO101. La aritmética es VERBATIM (incluido el bounded
#     con min/max y la inversión por drive_mode). ---

def normalizar(motor: str, valor_decodificado: int, calibracion: dict) -> float:
    """raw (ya decodificado de signo-magnitud) -> unidades normalizadas.

    Equivale a MotorsBus._normalize de lerobot v0.4.4 para RANGE_M100_100 y
    RANGE_0_100. `calibracion` es la entrada del JSON para ese motor.
    """
    cal = calibracion[motor]
    min_ = cal["range_min"]
    max_ = cal["range_max"]
    drive_mode = cal["drive_mode"]
    if max_ == min_:
        raise ValueError(f"Invalid calibration for motor '{motor}': min and max are equal.")

    bounded_val = min(max_, max(min_, valor_decodificado))
    if MODOS_NORM[motor] == RANGE_M100_100:
        norm = (((bounded_val - min_) / (max_ - min_)) * 200) - 100
        return -norm if drive_mode else norm
    elif MODOS_NORM[motor] == RANGE_0_100:
        norm = ((bounded_val - min_) / (max_ - min_)) * 100
        return 100 - norm if drive_mode else norm
    raise NotImplementedError(f"modo de normalización desconocido para {motor!r}")


def leer_posicion_normalizada(motor: str, crudo_2_bytes: int, calibracion: dict) -> float:
    """El camino COMPLETO del read() de lerobot para Present_Position:
    crudo de 2 bytes -> decode_sign_magnitude(bit 15) -> _normalize."""
    decodificado = decode_sign_magnitude(crudo_2_bytes, BIT_SIGNO_PRESENT_POSITION)
    return normalizar(motor, decodificado, calibracion)


# --- Carga y validación del JSON de calibración ---

RUTA_CALIBRACION_DEFECTO = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "teleoperators", "so_leader", "my_awesome_leader_arm.json")

_CLAVES_REQUERIDAS = ("id", "drive_mode", "homing_offset", "range_min", "range_max")


def cargar_calibracion(ruta: str = RUTA_CALIBRACION_DEFECTO) -> dict:
    """Carga el JSON y FALLA FUERTE si algo no cuadra: con una calibración a
    medias el follower iría a poses equivocadas — mejor no arrancar."""
    with open(ruta, encoding="utf-8") as f:
        datos = json.load(f)
    if set(datos) != set(MOTORES):
        faltan = set(MOTORES) - set(datos)
        sobran = set(datos) - set(MOTORES)
        raise ValueError(
            f"calibración inválida en {ruta}: faltan {sorted(faltan)}, "
            f"sobran {sorted(sobran)}")
    for motor, cal in datos.items():
        for clave in _CLAVES_REQUERIDAS:
            if clave not in cal or not isinstance(cal[clave], int):
                raise ValueError(
                    f"calibración inválida: {motor}.{clave} falta o no es entero")
        if cal["range_max"] == cal["range_min"]:
            raise ValueError(f"calibración inválida: {motor} con rango vacío")
        if cal["id"] != MOTORES.index(motor) + 1:
            raise ValueError(
                f"calibración inválida: {motor} con id {cal['id']} "
                f"(se esperaba {MOTORES.index(motor) + 1})")
    return datos
