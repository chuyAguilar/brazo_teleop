"""Configuración central del proyecto brazo_teleop.

Todos los valores específicos de ESTE hardware viven aquí.
Contexto y reglas de seguridad: README.md y BRIEF_Teleoperacion_Follower.md.
"""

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

# --- V1: monitor de solo lectura ---

FRECUENCIA_MONITOR_HZ = 10.0
ARCHIVO_RANGOS = "rangos_observados.json"
