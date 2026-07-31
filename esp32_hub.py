"""Hub de salidas ESP32 (láser) — I/O serie en un hilo AISLADO del control.

Patrón camara.py: threading.Thread daemon, dueño EXCLUSIVO de su puerto
serie, estado bajo lock, toda excepción muere dentro del hilo. Nada de este
módulo corre en el bucle de control ni en el loop de red, y no importa nada
del control: quien lo usa solo ve set_laser()/estado()/detener().

Contrato serie (FIJO — esp32/hub_salidas/hub_salidas.ino, BRIEF_Fase1 §2):
    PING          -> PONG
    LASER 1 ON    -> OK       LASER 1 OFF -> OK      STOP -> OK (todo off)
    STATUS        -> STATUS LASER1=ON|OFF WATCHDOG=OK|TRIPPED
    Watchdog del ESP32: 1 s sin línea VÁLIDA -> todo OFF, latch TRIPPED.
    El latch solo lo limpian los comandos de MANDO (ON/OFF/STOP).
    Abrir el puerto RESETEA el ESP32 (DTR): esperar ~2 s tras open().

Fail-safe por diseño: el bucle reenvía el ESTADO DESEADO del láser a
ESP32_HEARTBEAT_HZ — ese comando ES el heartbeat. Si este hilo muere, el
proceso cae, el cable se suelta o el puerto calla, el host deja de mandar
y el watchdog del PROPIO ESP32 apaga el láser en <=1 s. Por eso, ante
cualquier error, la reacción correcta es cerrar y NO comandar nada.
"""

import glob
import os
import threading
import time
import traceback

from config_esp32 import (
    ESP32_BAUDIOS,
    ESP32_BYID_PATRON,
    ESP32_DESEO_FRESCURA_S,
    ESP32_ESPERA_PONG_S,
    ESP32_ESPERA_POST_OPEN_S,
    ESP32_HEARTBEAT_HZ,
    ESP32_INDICE_LASER,
    ESP32_PING_INTENTOS,
    ESP32_REINTENTO_S,
    ESP32_SILENCIO_MAX_S,
    ESP32_STATUS_CADA_S,
    ESP32_TIMEOUT_ESCRITURA_S,
    ESP32_TIMEOUT_LECTURA_S,
)

# Tope de líneas drenadas por tick: un dispositivo que escupe basura continua
# no puede monopolizar el hilo ni impedir que detener() lo saque.
MAX_LINEAS_POR_TICK = 20

# Rutas de Linux; globals para poder simularlas en pruebas.
RUTA_BY_ID = "/dev/serial/by-id"
RUTA_DEV = "/dev"


def _importar_serial():
    """pyserial, importado tarde y protegido (patrón _importar_cv2). Las
    pruebas monkeypatchean ESTA función para inyectar un doble del serial
    (nunca un módulo llamado `serial` que sombree a pyserial)."""
    try:
        import serial
        return serial, ""
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def listar_candidatos() -> list:
    """Rutas candidatas al ESP32. Si hay by-id que casan con el patrón CP2102
    (resueltos a ruta real), se prueban SOLO esos: el probe abre el puerto
    (pulso DTR = reset en muchos dispositivos) y le inyecta texto, así que no
    hay que molestar a otros ttyUSB si ya hay candidatos CP2102 — todo ESP32
    con CP2102 aparece en by-id. El barrido de /dev/ttyUSB* es solo el
    respaldo cuando NO hay ningún by-id CP2102 (udev exótico). NUNCA se toca
    un ttyACM (esa familia es del brazo)."""
    por_byid = []
    for ruta in sorted(glob.glob(os.path.join(RUTA_BY_ID, "*"))):
        if ESP32_BYID_PATRON.lower() in os.path.basename(ruta).lower():
            real = os.path.realpath(ruta)
            if real not in por_byid:
                por_byid.append(real)
    if por_byid:
        return por_byid
    candidatos = []
    for ruta in sorted(glob.glob(os.path.join(RUTA_DEV, "ttyUSB*"))):
        real = os.path.realpath(ruta)
        if real not in candidatos:
            candidatos.append(real)
    return candidatos


def parsear_status(linea: str):
    """'STATUS LASER1=ON WATCHDOG=TRIPPED' -> (laser_on|None, watchdog|None).
    Función pura, tolerante a mayúsculas/espacios; campos ausentes -> None."""
    partes = linea.split()
    if not partes or partes[0].upper() != "STATUS":
        return None, None
    laser_on = None
    watchdog = None
    clave_laser = f"LASER{ESP32_INDICE_LASER}="
    for parte in partes[1:]:
        mayus = parte.upper()
        if mayus.startswith(clave_laser):
            valor = mayus.split("=", 1)[1]
            if valor in ("ON", "OFF"):
                laser_on = (valor == "ON")
        elif mayus.startswith("WATCHDOG="):
            valor = mayus.split("=", 1)[1]
            if valor in ("OK", "TRIPPED"):
                watchdog = valor
    return laser_on, watchdog


# ---------------------------------------------------------------------------
# OLED del hub (v2): formato puro, testeable — espejo de la del panel del
# operador (cliente_lider/panel.py). ≤21 chars, ASCII.
# ---------------------------------------------------------------------------

OLED_FILAS = 4
OLED_COLS = 21
ESP32_OLED_REFRESCO_S = 1.2   # < watchdog de enlace de la OLED del hub (~3 s)


def _ascii_oled(texto: str) -> str:
    limpio = []
    for c in str(texto):
        if c == "\n":
            c = " "
        limpio.append(c if 32 <= ord(c) < 127 else "?")
    return "".join(limpio)[:OLED_COLS]


def formatear_lineas_hub(app: dict) -> list:
    """Estado del hub -> 4 líneas de SU OLED. Todo es estado REAL:
    app: controlador (bool|None: hay operador conectado al servidor),
         laser_real (bool: confirmado por el propio firmware),
         paro (bool: latcheado del núcleo), watchdog ("OK"|"TRIPPED"|None).
    """
    ctrl = app.get("controlador")
    if ctrl is None:
        l0 = "SERVIDOR OK"
    else:
        l0 = "CONECTADO" if ctrl else "SIN CONTROLADOR"
    laser = "on" if app.get("laser_real") else "off"
    paro = "ACTIVO" if app.get("paro") else "ok"
    wd = app.get("watchdog") or "--"
    return [
        _ascii_oled(l0),
        _ascii_oled(f"LASER:{laser:<3} PARO:{paro}"),
        _ascii_oled(f"HUB WD:{wd}"),
        _ascii_oled(app.get("mensaje", "")),
    ]


class HiloEsp32(threading.Thread):
    """Dueño del serial del ESP32. API thread-safe y NO bloqueante:

        hub.set_laser(bool)   # intención final (la fija bucle_control)
        hub.set_paro(bool)    # paro LATCHEADO del núcleo (LED de paro, hub v2)
        hub.set_app(**campos) # extras para la OLED (controlador=bool)
        hub.estado() -> (conectado, laser_confirmado, watchdog_esp32, detalle)
        hub.detener()         # manda STOP y cierra

    laser_confirmado sale del STATUS REAL del ESP32 (no del deseo): es lo
    que la UI muestra como "encendido de verdad". El LED de paro y la OLED
    (hub v2) reflejan también estado REAL: el paro que reafirma el núcleo
    cada tick y el láser confirmado por el propio firmware.
    """

    def __init__(self, puerto=None):
        super().__init__(name="esp32", daemon=True)
        self._lock = threading.Lock()
        self._terminar = threading.Event()
        self._puerto_forzado = puerto
        self._laser_deseado = False
        self._laser_deseado_ts = 0.0     # última reafirmación (frescura/TTL)
        self._deseo_rancio_avisado = False
        self._paro_deseado = False       # nivel del LED de paro (hub v2)
        self._app = {}                   # extras de la OLED (controlador=...)
        self._conectado = False
        self._laser_confirmado = False
        self._watchdog_esp32 = None      # "OK" | "TRIPPED" | None (sin dato)
        self._status_inicial_pendiente = False  # 1er STATUS tras (re)conectar
        self._detalle = "arrancando"
        self._oled_escritas = None       # None = toca LIMPIAR + repintado
        self._oled_proximo = 0.0

    # ------------------------------------------------------------------
    # API thread-safe (para el núcleo y el servidor)
    # ------------------------------------------------------------------

    def set_laser(self, encendido) -> None:
        """Fija la intención del láser. IMPORTANTE: la intención CADUCA
        (ESP32_DESEO_FRESCURA_S): el llamador debe reafirmarla en cada tick
        (bucle_control lo hace a ~15 Hz). Un decisor muerto o colgado deja
        de reafirmar y el hub pasa a mandar OFF solo — el hub jamás mantiene
        encendido un láser que nadie está decidiendo mantener encendido."""
        with self._lock:
            self._laser_deseado = bool(encendido)
            self._laser_deseado_ts = time.monotonic()

    def set_paro(self, activo) -> None:
        """Nivel del LED de paro (hub v2). Es el paro LATCHEADO del núcleo,
        que bucle_control reafirma en CADA tick junto al láser: viaja en el
        mismo heartbeat (`LED PARO ON|OFF` con cada `LASER 1 ...`), así que
        una línea perdida se corrige en el tick siguiente. Sin TTL: es
        display de un estado latcheado, no una intención que dispara."""
        with self._lock:
            self._paro_deseado = bool(activo)

    def set_app(self, **campos) -> None:
        """Extras para la OLED del hub (p. ej. controlador=True/False, lo
        alimenta publicar_estado del servidor). No bloqueante."""
        with self._lock:
            self._app.update(campos)

    def estado(self):
        with self._lock:
            return (self._conectado, self._laser_confirmado,
                    self._watchdog_esp32, self._detalle)

    def detener(self) -> None:
        """Pide terminar. Para un apagado ORDENADO (que el STOP salga por el
        cable antes de morir el proceso), el llamador debe hacer:
            hub.detener(); hub.join(timeout=1.0)
        — el hilo es daemon: si el proceso sale sin el join, el STOP puede no
        enviarse y el láser tarda ~1 s extra (watchdog del ESP32) en apagar."""
        self._terminar.set()

    # ------------------------------------------------------------------
    # Interno (solo el hilo)
    # ------------------------------------------------------------------

    def _marcar(self, conectado, detalle) -> None:
        with self._lock:
            cambio = (conectado != self._conectado or detalle != self._detalle)
            self._conectado = conectado
            self._detalle = detalle
            if not conectado:
                # Sin enlace no hay telemetría creíble: no afirmar nada.
                self._laser_confirmado = False
                self._watchdog_esp32 = None
                # CLAVE fail-safe: al perder el enlace se descarta también la
                # INTENCIÓN. Una reconexión JAMÁS re-enciende el láser sola
                # (mismo principio que el firmware: nada se reenciende solo);
                # el decisor legítimo la re-afirma en <=1 tick si sigue vivo.
                self._laser_deseado = False
                # El LED de paro igual: el núcleo lo reafirma en <=1 tick.
                self._paro_deseado = False
        if cambio:  # un aviso por transición, sin spam
            print(f"[esp32] {'conectado' if conectado else 'desconectado'} — {detalle}")

    def _cerrar(self, puerto_serie) -> None:
        try:
            puerto_serie.close()
        except Exception:
            pass

    def run(self):
        try:
            self._bucle()
        except Exception:
            # Última red: NADA sale de este hilo (regla del patrón camara.py).
            traceback.print_exc()
            self._marcar(False, "fallo interno del hilo del ESP32")

    def _bucle(self):
        serial_mod, detalle = _importar_serial()
        if serial_mod is None:
            self._marcar(False, f"pyserial no disponible ({detalle}); "
                                "láser deshabilitado, el control sigue")
            return
        if not hasattr(serial_mod, "Serial"):
            # El paquete PyPI llamado "serial" NO es pyserial y no trae
            # Serial: mejor un diagnóstico claro que un AttributeError.
            self._marcar(False, "el módulo 'serial' instalado no es pyserial "
                                "(pip install pyserial); láser deshabilitado")
            return

        # Piso de 2 Hz: a 1 Hz exacto el gap real (periodo + jitter) iguala o
        # supera el watchdog de 1 s del firmware y el láser PARPADEARÍA.
        if ESP32_HEARTBEAT_HZ < 2.0:
            print(f"[esp32] AVISO: ESP32_HEARTBEAT_HZ={ESP32_HEARTBEAT_HZ} viola "
                  "el margen del watchdog (1 s); se usa el piso de 2 Hz")
        periodo = 1.0 / max(2.0, ESP32_HEARTBEAT_HZ)
        puerto_serie = None
        ultima_respuesta = 0.0
        proximo_status = 0.0

        while not self._terminar.is_set():
            # ---- (re)conexión ----
            if puerto_serie is None:
                puerto_serie = self._conectar(serial_mod)
                if puerto_serie is None:
                    if self._terminar.wait(ESP32_REINTENTO_S):
                        break
                    continue
                ultima_respuesta = time.monotonic()
                proximo_status = 0.0  # STATUS temprano tras conectar
                self._oled_escritas = None   # (re)conexión: repintado completo
                self._oled_proximo = 0.0

            # ---- tick: mandar el estado DESEADO (esto ES el heartbeat) ----
            t0 = time.monotonic()
            with self._lock:
                fresco = (t0 - self._laser_deseado_ts) <= ESP32_DESEO_FRESCURA_S
                deseado = self._laser_deseado and fresco
                rancio = self._laser_deseado and not fresco
                if rancio:
                    avisar_rancio = not self._deseo_rancio_avisado
                    self._deseo_rancio_avisado = True
                else:
                    self._deseo_rancio_avisado = False
                    avisar_rancio = False
            if avisar_rancio:
                # El decisor dejó de reafirmar la intención (¿murió/colgado?):
                # se manda OFF — sin callar, para conservar heartbeat y
                # telemetría — hasta que alguien vivo vuelva a pedir ON.
                print("[esp32] intención de láser RANCIA (nadie la reafirma "
                      f"desde hace más de {ESP32_DESEO_FRESCURA_S:.0f}s): "
                      "se manda OFF")
            try:
                accion = "ON" if deseado else "OFF"
                puerto_serie.write(
                    f"LASER {ESP32_INDICE_LASER} {accion}\n".encode("ascii"))
                # LED de paro (hub v2): viaja en CADA tick junto al láser —
                # mismo heartbeat, robusto ante líneas perdidas. Alimenta el
                # watchdog del hub pero NO limpia el latch (contrato).
                with self._lock:
                    paro_led = self._paro_deseado
                puerto_serie.write(b"LED PARO ON\n" if paro_led
                                   else b"LED PARO OFF\n")
                # OLED del hub: on-change + refresco periódico (~1.2 s)
                self._pintar_oled(puerto_serie, t0, paro_led)
                if t0 >= proximo_status:
                    puerto_serie.write(b"STATUS\n")
                    proximo_status = t0 + ESP32_STATUS_CADA_S
                if self._leer_respuestas(puerto_serie):
                    ultima_respuesta = time.monotonic()
                elif time.monotonic() - ultima_respuesta > ESP32_SILENCIO_MAX_S:
                    # El puerto "funciona" pero el ESP32 calla: cable medio
                    # muerto u otro dispositivo. Tratar como desconexión.
                    raise OSError(
                        f"sin respuesta del ESP32 en {ESP32_SILENCIO_MAX_S:.0f}s")
            except Exception as e:
                self._cerrar(puerto_serie)
                puerto_serie = None
                # Fail-safe: desconectados NO comandamos nada; el watchdog
                # del propio ESP32 apaga el láser en <=1 s.
                self._marcar(False, f"{type(e).__name__}: {e} — el watchdog "
                                    "del ESP32 apaga el láser solo")
                if self._terminar.wait(ESP32_REINTENTO_S):
                    break
                continue

            restante = periodo - (time.monotonic() - t0)
            if restante > 0:
                self._terminar.wait(restante)

        # ---- salida limpia: apagar todo y cerrar ----
        if puerto_serie is not None:
            try:
                puerto_serie.write(b"STOP\n")
            except Exception:
                pass
            self._cerrar(puerto_serie)
            self._marcar(False, "detenido (STOP enviado)")

    def _pintar_oled(self, puerto_serie, t0, paro_led) -> None:
        """OLED del hub: diffs al cambiar + reescritura COMPLETA en cada
        refresco (~1.2 s, auto-reparadora de líneas perdidas). LINEA/LIMPIAR
        alimentan el watchdog del hub pero no limpian el latch (contrato).
        Todo lo mostrado es estado REAL (láser confirmado, paro latcheado)."""
        with self._lock:
            app = dict(self._app)
            app["laser_real"] = self._laser_confirmado
            app["watchdog"] = self._watchdog_esp32
        app["paro"] = paro_led
        lineas = formatear_lineas_hub(app)
        if self._oled_escritas is None:
            puerto_serie.write(b"LIMPIAR\n")
            self._oled_escritas = [None] * OLED_FILAS
        refresco = t0 >= self._oled_proximo
        if refresco:
            self._oled_proximo = t0 + ESP32_OLED_REFRESCO_S
        for n, texto in enumerate(lineas):
            if refresco or self._oled_escritas[n] != texto:
                puerto_serie.write(
                    f"LINEA {n} {texto}\n".encode("ascii", "replace"))
                self._oled_escritas[n] = texto

    def _conectar(self, serial_mod):
        """Prueba candidatos y devuelve un puerto con PONG confirmado, o None.
        La identificación FINAL es por protocolo: solo nos quedamos con un
        puerto que responda PONG (no le hablamos a desconocidos)."""
        if self._puerto_forzado is not None:
            # El puerto forzado también respeta el invariante: JAMÁS un
            # ttyACM (familia del brazo) — ni siquiera se abre (el open
            # pulsa DTR y corrompería el bus de los servos).
            real = os.path.realpath(self._puerto_forzado)
            if "ttyacm" in os.path.basename(real).lower():
                self._marcar(False, f"puerto forzado inválido: {real} es un "
                                    "ttyACM (familia del brazo); no se abre")
                return None
            candidatos = [self._puerto_forzado]
        else:
            candidatos = listar_candidatos()
        if not candidatos:
            self._marcar(False, f"sin candidatos ({RUTA_DEV}/ttyUSB*); "
                                "¿ESP32 conectado?")
            return None

        motivos = []
        for ruta in candidatos:
            puerto_serie = None
            try:
                # exclusive=True (TIOCEXCL): una instancia zombi del servidor
                # no puede compartir el puerto y comandar el láser intercalado
                # anulando la telemetría y el watchdog.
                puerto_serie = serial_mod.Serial(
                    ruta, ESP32_BAUDIOS,
                    timeout=ESP32_TIMEOUT_LECTURA_S,
                    write_timeout=ESP32_TIMEOUT_ESCRITURA_S,
                    exclusive=True)
                # Abrir resetea el ESP32 (DTR): darle tiempo de arrancar.
                # wait() en vez de sleep(): detener() interrumpe al instante.
                if self._terminar.wait(ESP32_ESPERA_POST_OPEN_S):
                    self._cerrar(puerto_serie)
                    return None
                try:
                    puerto_serie.reset_input_buffer()  # basura de arranque
                except Exception:
                    pass
                if self._ping(puerto_serie):
                    with self._lock:
                        self._status_inicial_pendiente = True
                    self._marcar(True, f"ESP32 en {ruta}")
                    # STATUS ANTES del primer mando: telemetría temprana. El
                    # TRIPPED que se ve aquí es el auto-disparo POST-RESET
                    # (el open resetea el ESP32 por DTR y borra el historial;
                    # nuestra espera de 2 s ya supera su watchdog): esperado,
                    # no alarmante. El primer LASER ... del bucle lo limpia.
                    try:
                        puerto_serie.write(b"STATUS\n")
                        fin = time.monotonic() + 3 * ESP32_TIMEOUT_LECTURA_S
                        while time.monotonic() < fin:
                            if self._leer_respuestas(puerto_serie):
                                break
                            # sin busy-wait: dormir e interrumpible por detener()
                            if self._terminar.wait(0.02):
                                break
                    except Exception:
                        pass
                    return puerto_serie
                self._cerrar(puerto_serie)
                motivos.append(f"{os.path.basename(ruta)}: sin PONG")
            except Exception as e:
                # Permisos (dialout), puerto ocupado, paquete 'serial'
                # equivocado…: el motivo REAL debe llegar al operador, no
                # esconderse tras "sin PONG".
                motivos.append(f"{os.path.basename(ruta)}: "
                               f"{type(e).__name__}: {e}")
                if puerto_serie is not None:
                    self._cerrar(puerto_serie)
            if self._terminar.is_set():
                return None

        resumen = "; ".join(motivos)[:220] or "sin motivo registrado"
        self._marcar(False, f"ningún candidato sirvió ({resumen})")
        return None

    def _ping(self, puerto_serie) -> bool:
        """PING -> PONG, drenando la basura de arranque que hubiera."""
        for _ in range(ESP32_PING_INTENTOS):
            if self._terminar.is_set():
                return False
            try:
                puerto_serie.write(b"PING\n")
            except Exception:
                return False
            fin = time.monotonic() + ESP32_ESPERA_PONG_S
            while time.monotonic() < fin:
                try:
                    cruda = puerto_serie.readline()
                except Exception:
                    return False
                if not cruda:
                    continue
                if cruda.decode("ascii", "replace").strip().upper() == "PONG":
                    return True
                # otra cosa (basura, banner de arranque): seguir drenando
        return False

    def _leer_respuestas(self, puerto_serie) -> bool:
        """Drena líneas pendientes (acotado) y devuelve True SOLO si llegó
        alguna línea DEL PROTOCOLO (PONG/OK/STATUS/ERR): el ruido de un cable
        dañado no cuenta como 'el ESP32 está vivo'. Acotado a
        MAX_LINEAS_POR_TICK y al Event de terminar: un dispositivo que escupe
        basura continua no puede monopolizar el hilo ni bloquear detener().
        Los errores de I/O suben al bucle (que los trata como desconexión)."""
        hubo_protocolo = False
        leidas = 0
        while (getattr(puerto_serie, "in_waiting", 0) > 0
               and leidas < MAX_LINEAS_POR_TICK
               and not self._terminar.is_set()):
            cruda = puerto_serie.readline()
            if not cruda:
                break
            leidas += 1
            if self._procesar_linea(cruda.decode("ascii", "replace").strip()):
                hubo_protocolo = True
        return hubo_protocolo

    def _procesar_linea(self, linea: str) -> bool:
        """Procesa una línea; devuelve True si es una respuesta RECONOCIBLE
        del protocolo (cuenta como viveza del ESP32)."""
        if not linea:
            return False
        mayus = linea.upper()
        if mayus in ("OK", "PONG"):
            return True  # acks
        if mayus.startswith("STATUS"):
            laser_on, watchdog = parsear_status(linea)
            disparo_en_sesion = False
            with self._lock:
                if laser_on is not None:
                    self._laser_confirmado = laser_on
                if watchdog is not None:
                    if watchdog == "TRIPPED" and self._watchdog_esp32 != "TRIPPED":
                        # El PRIMER status tras (re)conectar SIEMPRE trae
                        # TRIPPED: el open resetea el ESP32 (DTR) y nuestra
                        # propia espera de 2 s post-open supera su watchdog.
                        # Ese es esperado; el alarmante es el de EN SESIÓN.
                        disparo_en_sesion = not self._status_inicial_pendiente
                    self._watchdog_esp32 = watchdog
                self._status_inicial_pendiente = False
                # Un ERR viejo en el detalle deja de ser actual: restaurarlo.
                if self._conectado and self._detalle.startswith("ESP32: ERR"):
                    self._detalle = "ESP32 respondiendo con normalidad"
            if disparo_en_sesion:
                # El latch TRIPPED es transitorio en la telemetría (nuestro
                # propio mando lo limpia al tick siguiente, por contrato):
                # dejar evidencia PEGAJOSA en la consola del operador.
                print("[esp32] el watchdog del ESP32 se DISPARÓ EN SESIÓN "
                      "(el host tardó >1 s entre líneas válidas); todo quedó "
                      "apagado en el hub y se reanuda el mando")
            return True
        if mayus.startswith("ERR"):
            # Telemetría, no fatal: el firmware rechazó una línea (ruido).
            # Cuenta como viveza: es el FIRMWARE respondiendo.
            with self._lock:
                self._detalle = f"ESP32: {linea}"
            return True
        return False  # basura no-protocolo: NO es viveza
