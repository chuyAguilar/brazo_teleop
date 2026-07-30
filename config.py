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
    # wrist_roll: rotación CONTINUA (sin topes mecánicos), excluida de la
    # calibración, pero confirmada en la misma escala -100..100 (norm mode
    # RANGE_M100_100, validado en hardware 2026-07-15). Su rango V1 observado
    # (-0.27..0.17) reflejaba solo el giro de prueba, no un tope: NO se usa.
    # El límite se fija a mano en LIMITES_MANUALES (una vuelta casi completa).
    "gripper": (0.2, 100.0),
}

# Límites fijados a mano (no derivados de RANGOS_OBSERVADOS). wrist_roll es
# rotación continua sin topes: -100..100 ~ una vuelta; (-95, 95) le da casi
# una vuelta completa de forma segura y consistente con las demás.
LIMITES_MANUALES = {
    "wrist_roll": (-95.0, 95.0),
}

# Margen de seguridad hacia el centro en cada extremo (fracción de la amplitud).
# El gripper lleva un margen mínimo: recortarle recorrido de cierre le quita
# capacidad de agarre (la correa ya acota el apriete).
MARGEN_SEGURIDAD = 0.05
MARGEN_SEGURIDAD_POR_MOTOR = {"gripper": 0.01}


def _con_margen(motor: str, minimo: float, maximo: float) -> tuple[float, float]:
    margen = (maximo - minimo) * MARGEN_SEGURIDAD_POR_MOTOR.get(motor, MARGEN_SEGURIDAD)
    return (round(minimo + margen, 2), round(maximo - margen, 2))


# Límites efectivos de la V2 por articulación (clamp duro). Derivados del
# rango observado con margen, más los fijados a mano (wrist_roll).
LIMITES: dict = {m: _con_margen(m, *r) for m, r in RANGOS_OBSERVADOS.items()}
LIMITES.update(LIMITES_MANUALES)

# --- V2: control por teclado ---

FRECUENCIA_CONTROL_HZ = 15.0

# Incremento por pulsación, en unidades normalizadas (ajustable con 1/2).
PASO_INICIAL = 1.0
PASO_MIN = 0.25
PASO_MAX = 2.0  # techo de velocidad comandada: con 3 eventos/tick y 15 Hz, <=90 u/s

# Factor de paso por motor (1.0 por defecto). Vacío: todas las articulaciones,
# incluida wrist_roll (escala -100..100 confirmada), usan el mismo paso.
PASO_FACTOR: dict = {}

# Tope de pulsaciones acumuladas por tick y por motor (ráfagas del terminal).
MAX_EVENTOS_POR_TICK = 3

# Un sondeo del teclado que traiga más bytes que esto no es tecleo humano
# (texto pegado en la terminal): se descarta entero.
RAFAGA_MAX_BYTES = 32

# Correa: máximo |objetivo - posición real| permitido. Si una articulación
# no sigue (atascada, obstáculo), el objetivo no se le adelanta más que esto.
#
# REGLA (ADR-027, 2026-07-30): la correa vive POR DEBAJO de
# MAX_RELATIVE_TARGET (8.0), con margen. El valor histórico 12.0 nunca
# aportó autoridad real (LeRobot recortaba cada envío a ±8 de todos modos):
# solo producía el WARNING "Relative goal position magnitude had to be
# clamped" en cada tick del modo pose, y un residuo de atasco MAYOR. El
# margen de 0.5 bajo el 8 existe porque LeRobot compara contra SU lectura
# fresca (ms posterior a la nuestra): en el borde exacto, una articulación
# moviéndose contra el goal aún dispararía el aviso. Tras esta regla, si la
# capa de LeRobot llega a sonar, es SEÑAL REAL, no ruido. (Si en hardware
# aparecieran avisos residuales bajo carga, el fallback acordado es 7.0.)
# Vacío: todas las articulaciones, incluida wrist_roll, usan CORREA_MAX.
CORREA_MAX = 7.5
CORREA_POR_MOTOR: dict = {}
