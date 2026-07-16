"""Configuración central del proyecto brazo_teleop.

Todos los valores específicos de ESTE hardware viven aquí.
Contexto y reglas de seguridad: README.md y BRIEF_Teleoperacion_Follower.md.
"""

import os

# --- Identificación del hardware ---

# Serial USB de la placa driver del FOLLOWER (Seeed SKU 100011625, chip WCH CH343).
# Los /dev/ttyACM* se reordenan entre arranques: el puerto se resuelve SIEMPRE
# por este serial en /dev/serial/by-id/ (ver puerto.py).
SERIAL_PLACA_FOLLOWER = "5AAF219006"

# Id de la calibración existente
# (~/.cache/huggingface/lerobot/calibration/robots/so_follower/<id>.json).
# NO recalibrar: siempre connect(calibrate=False).
ID_CALIBRACION = "my_awesome_follower_arm"

# Los 6 motores del SO-ARM101, en orden de ID de bus (1..6).
MOTORES = [
    "shoulder_pan",   # id 1: rotación de la base
    "shoulder_lift",  # id 2: hombro (sube/baja el brazo)
    "elbow_flex",     # id 3: codo
    "wrist_flex",     # id 4: muñeca arriba/abajo
    "wrist_roll",     # id 5: giro de la muñeca sobre su eje
    "gripper",        # id 6: garra
]

# Bus de servos Feetech STS3215.
BAUDRATE = 1_000_000
MODELO_SERVO_ESPERADO = 777  # model_number del STS3215

# --- Seguridad ---

# Cap de desplazamiento por paso que LeRobot aplica dentro de send_action()
# (unidades normalizadas). Capa de seguridad adicional al clamp propio; bajo.
MAX_RELATIVE_TARGET = 8.0

# Rango razonable de alimentación del follower (12V). Fuera de esto se avisa.
VOLTAJE_MIN_V = 10.5
VOLTAJE_MAX_V = 13.0

# Temperatura de servo a partir de la cual se alerta en pantalla (el STS3215
# protege por hardware alrededor de los 70°C).
TEMP_MAX_C = 65

# --- V1: monitor de solo lectura ---

FRECUENCIA_MONITOR_HZ = 10.0

# El JSON de rangos se escribe SIEMPRE junto al código, no en el cwd desde el
# que se lance el monitor (para que no se extravíe si se corre sin `cd`).
ARCHIVO_RANGOS = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "rangos_observados.json"
)

# Cada cuántas muestras se leen voltaje/temperatura en caliente por el bus.
VITALES_CADA_MUESTRAS = 20

# Fallos de lectura consecutivos tolerados antes de abortar la sesión
# (un paquete perdido ocasional es normal en un bus half-duplex a 1 Mbaud
# mientras se flexionan los cables moviendo el brazo a mano).
FALLOS_LECTURA_MAX = 3

# Pausa usada en lugar de "pulsa Enter" cuando stdin no es interactivo.
PAUSA_SIN_TTY_S = 3.0

# Pausa tras el preflight para que el puerto quede bien liberado antes de que
# LeRobot lo abra (confirmado necesario en hardware, 2026-07-15).
PAUSA_TRAS_PREFLIGHT_S = 0.3

# Reintentos de connect(): el bus Feetech half-duplex da transitorios
# ocasionales ("no status packet") que se resuelven reintentando
# (confirmado en hardware, 2026-07-15).
CONEXION_INTENTOS = 3
CONEXION_REINTENTO_S = 0.5

# --- Rangos REALES observados con la V1 (validados en hardware, 2026-07-15) ---
# Unidades normalizadas de LeRobot: articulaciones -100..100, gripper 0..100.
RANGOS_OBSERVADOS = {
    "shoulder_pan": (-100.0, 100.0),
    "shoulder_lift": (-100.0, 87.4),
    "elbow_flex": (-95.78, 98.72),
    "wrist_flex": (-100.0, 100.0),
    # wrist_roll: rotación CONTINUA, excluida de la calibración. Su rango
    # observado (-0.27..0.17) NO sirve como límite (la dejaría inmóvil):
    # se trata aparte (sin clamp duro, paso reducido; ver LIMITES/PASO_FACTOR).
    "gripper": (0.2, 100.0),
}

# Margen de seguridad hacia el centro en cada extremo (fracción de la amplitud).
# El gripper lleva un margen mínimo: recortarle recorrido de cierre le quita
# capacidad de agarre (la correa ya acota el apriete).
MARGEN_SEGURIDAD = 0.05
MARGEN_SEGURIDAD_POR_MOTOR = {"gripper": 0.01}


def _con_margen(motor: str, minimo: float, maximo: float) -> tuple[float, float]:
    margen = (maximo - minimo) * MARGEN_SEGURIDAD_POR_MOTOR.get(motor, MARGEN_SEGURIDAD)
    return (round(minimo + margen, 2), round(maximo - margen, 2))


# Límites efectivos de la V2 por articulación; None = sin clamp duro
# (wrist_roll: la correa del bucle sigue acotando el objetivo a la posición real).
LIMITES: dict = {m: _con_margen(m, *r) for m, r in RANGOS_OBSERVADOS.items()}
LIMITES["wrist_roll"] = None

# --- V2: control por teclado ---

FRECUENCIA_CONTROL_HZ = 15.0

# Incremento por pulsación, en unidades normalizadas (ajustable con 1/2).
PASO_INICIAL = 1.0
PASO_MIN = 0.25
PASO_MAX = 2.0  # techo de velocidad comandada: con 3 eventos/tick y 15 Hz, <=90 u/s

# Factor de paso por motor. wrist_roll: su escala real es DESCONOCIDA (los
# datos de V1 sugieren ~0.2-0.4 unidades por vuelta): paso muy reducido
# hasta confirmarla en hardware.
PASO_FACTOR = {"wrist_roll": 0.05}

# Tope de pulsaciones acumuladas por tick y por motor (ráfagas del terminal).
MAX_EVENTOS_POR_TICK = 3

# Un sondeo del teclado que traiga más bytes que esto no es tecleo humano
# (texto pegado en la terminal): se descarta entero.
RAFAGA_MAX_BYTES = 32

# Correa: máximo |objetivo - posición real| permitido. Si una articulación
# no sigue (atascada, obstáculo), el objetivo no se le adelanta más que esto.
# wrist_roll: correa mínima mientras su escala real siga sin confirmar
# (12 unidades podrían ser decenas de vueltas de arrastre pendiente).
CORREA_MAX = 12.0
CORREA_POR_MOTOR = {"wrist_roll": 1.0}
