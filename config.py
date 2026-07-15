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
