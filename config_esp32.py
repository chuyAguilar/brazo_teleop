"""Configuración del hub de salidas ESP32 (láser).

Separada de config.py (brazo) y config_ws.py (red/cámara), como el resto de
capas. El contrato serie con el firmware es FIJO (ver
esp32/hub_salidas/hub_salidas.ino y BRIEF_Fase1 §2): si algo de aquí cambia
la semántica del protocolo, hay que cambiar el firmware a la par.
"""

# Identificación del puerto. El ESP32 (chip CP2102 de Silicon Labs) aparece
# como /dev/ttyUSB* — familia DISTINTA de los /dev/ttyACM* del brazo, así que
# no hay colisión posible con la placa del follower. Muchos CP2102 comparten
# el serial de fábrica ("0001"): el by-id ayuda a ordenar candidatos, pero la
# identificación FINAL es por protocolo (PING -> PONG).
ESP32_BYID_PATRON = "CP2102"

ESP32_BAUDIOS = 115200

# El watchdog del firmware apaga todo tras 1000 ms sin línea válida: el
# heartbeat del host debe ir CLARAMENTE más rápido (5x de margen). El código
# impone un piso de 2 Hz: a 1 Hz exacto el gap real (periodo + jitter) queda
# >= el watchdog y el láser parpadearía en vez de quedar encendido.
ESP32_HEARTBEAT_HZ = 5.0

# Frescura de la intención: set_laser(True) caduca si quien decide
# (bucle_control, que reafirma en cada tick de ~66 ms) deja de llamarlo en
# este lapso — un decisor muerto o colgado NUNCA deja el láser encendido.
# Muy por encima del tick y de los reintentos del bus; muy por debajo de un
# cuelgue real.
ESP32_DESEO_FRESCURA_S = 2.0

# Índice de la salida del láser en la tabla del firmware ("LASER 1 ...").
ESP32_INDICE_LASER = 1

# Abrir el puerto serie RESETEA el ESP32 (pulso DTR); el firmware tarda
# ~1-2 s en arrancar. Se espera esto tras open() antes del primer comando.
ESP32_ESPERA_POST_OPEN_S = 2.0

# Timeouts y ritmos del hilo.
ESP32_TIMEOUT_LECTURA_S = 0.2   # readline del puerto
ESP32_TIMEOUT_ESCRITURA_S = 1.0
ESP32_REINTENTO_S = 2.0         # backoff entre intentos de (re)conexión
ESP32_PING_INTENTOS = 3         # PING->PONG confirmatorio tras abrir
ESP32_ESPERA_PONG_S = 0.5       # ventana de espera del PONG por intento
ESP32_STATUS_CADA_S = 1.0       # sondeo de telemetría real (STATUS)

# Sin NINGUNA respuesta del ESP32 en este lapso (con el puerto "abierto") se
# trata como desconexión: cubre el cable medio muerto donde write no falla.
ESP32_SILENCIO_MAX_S = 2.0
