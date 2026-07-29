"""Configuración de la capa de RED (paso 3: servidor WebSocket).

Separada de config.py (que es del núcleo/hardware) a propósito: esta capa
puede cambiar con el túnel público (paso 5) sin tocar el núcleo.
"""

# --- Red ---

# Default seguro: solo el propio laptop. Exponer al tailnet requiere
# --host explícito (p. ej. --host 100.72.226.69). NUNCA 0.0.0.0 por defecto.
HOST_POR_DEFECTO = "127.0.0.1"
PUERTO_POR_DEFECTO = 8765

# --- Watchdog / hombre-muerto (regla #1) ---

# Sin mensajes del CONTROLADOR en este lapso -> deltas cero: el brazo se
# CONGELA en su lugar (el torque sigue activo sosteniendo la posición).
# El watchdog NUNCA corta el torque; eso es solo del PARO explícito.
WATCHDOG_MS = 500
WATCHDOG_MS_MIN = 200
WATCHDOG_MS_MAX = 2000

# Cadencia recomendada de heartbeat del cliente (5x más rápido que el
# watchdog: tolera pérdidas de paquetes sin disparar el congelado).
HEARTBEAT_MS = 100

# Heartbeat de PROTOCOLO WebSocket (PING/PONG de aiohttp, automático en
# navegadores y clientes aiohttp). Detecta peers cuya red murió EN SILENCIO
# (sin FIN/RST: wifi caído, laptop suspendido) y libera su conexión en
# segundos — sin él, un controlador fantasma bloquearía el relevo ~15 min.
# NO interfiere con el watchdog de mando (que se alimenta del ping JSON).
WS_HEARTBEAT_S = 5.0

# --- Publicación de estado al cliente ---

ESTADO_CADA_MS = 100  # ~10 mensajes "estado" por segundo

# Un envío a un socket medio muerto no puede bloquear el broadcast: si no
# completa en este lapso, se cierra esa conexión.
ENVIO_TIMEOUT_S = 1.0

# --- Token de acceso ---

ENV_TOKEN = "BRAZO_TOKEN"
TOKEN_MIN_CARACTERES = 8  # un token trivial no protege nada

# Segundos para que el cliente se autentique tras abrir el WS.
AUTH_TIMEOUT_S = 3.0

# --- Defensas varias ---

MENSAJE_MAX_BYTES = 1024   # ningún mensaje legítimo se acerca a esto
MAX_ESPECTADORES = 5

# Al apagar el servidor con torque activo, aviso + espera fija antes de
# desconectar (nadie sostiene el brazo en remoto; ver README: dejarlo en
# posición segura antes de apagar).
PAUSA_APAGADO_S = 3.0

# --- Modo pose (Fase 2: brazo líder remoto) ---

# Tope del delta POR TICK que la fuente emite en modo pose. Es el límite de
# VELOCIDAD del seguimiento del líder: máx = POSE_TOPE_POR_TICK × hz
# (a 15 Hz, 8.0 ⇒ ~120 u/s: todo el rango de una articulación en ~1.7 s).
# Es la red de seguridad contra un movimiento brusco del líder (o soltarlo
# y que caiga por gravedad): el follower lo persigue GRADUALMENTE, nunca de
# golpe. El núcleo aplica ADEMÁS correa, clamp y max_relative_target — esto
# solo define qué tan rápido se persigue la pose.
# VALIDADO EN HARDWARE (paso 5 de la Fase 2, 2026-07-29): 8.0 — con 6.0 el
# seguimiento se sentía "a pasitos"; con 8.0 quedó suave y la red de
# seguridad (brusco→acotado, soltar→baja acotado) siguió comportándose.
POSE_TOPE_POR_TICK = 8.0

# --- Cámara (paso 4) ---
# Regla #1: el video NUNCA afecta al control. Valores modestos a propósito:
# el stream pasa por el túnel (a veces con datos móviles). Ajustables aquí.
CAMARA_ANCHO = 640
CAMARA_ALTO = 480
CAMARA_FPS = 15
CAMARA_CALIDAD_JPEG = 70
CAMARA_REINTENTO_S = 3.0    # reapertura suave tras un fallo de captura
CAMARA_MAX_STREAMS = 3      # streams MJPEG simultáneos como máximo
CAMARA_TIMEOUT_ENVIO_S = 5.0  # un cliente de video colgado libera su hueco
