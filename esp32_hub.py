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
    """Rutas candidatas al ESP32: primero los by-id que casan con el patrón
    CP2102 (resueltos a ruta real), luego el resto de /dev/ttyUSB*. NUNCA se
    toca un ttyACM (esa familia es del brazo)."""
    candidatos = []
    for ruta in sorted(glob.glob(os.path.join(RUTA_BY_ID, "*"))):
        if ESP32_BYID_PATRON.lower() in os.path.basename(ruta).lower():
            real = os.path.realpath(ruta)
            if real not in candidatos:
                candidatos.append(real)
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


class HiloEsp32(threading.Thread):
    """Dueño del serial del ESP32. API thread-safe y NO bloqueante:

        hub.set_laser(bool)   # intención final (la fija bucle_control)
        hub.estado() -> (conectado, laser_confirmado, watchdog_esp32, detalle)
        hub.detener()         # manda STOP y cierra

    laser_confirmado sale del STATUS REAL del ESP32 (no del deseo): es lo
    que la UI muestra como "encendido de verdad".
    """

    def __init__(self, puerto=None):
        super().__init__(name="esp32", daemon=True)
        self._lock = threading.Lock()
        self._terminar = threading.Event()
        self._puerto_forzado = puerto
        self._laser_deseado = False
        self._conectado = False
        self._laser_confirmado = False
        self._watchdog_esp32 = None      # "OK" | "TRIPPED" | None (sin dato)
        self._detalle = "arrancando"
        self._puerto = None              # ruta activa (telemetría)

    # ------------------------------------------------------------------
    # API thread-safe (para el núcleo y el servidor)
    # ------------------------------------------------------------------

    def set_laser(self, encendido) -> None:
        with self._lock:
            self._laser_deseado = bool(encendido)

    def estado(self):
        with self._lock:
            return (self._conectado, self._laser_confirmado,
                    self._watchdog_esp32, self._detalle)

    def detener(self) -> None:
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

        periodo = 1.0 / max(1.0, ESP32_HEARTBEAT_HZ)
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

            # ---- tick: mandar el estado DESEADO (esto ES el heartbeat) ----
            t0 = time.monotonic()
            with self._lock:
                deseado = self._laser_deseado
            try:
                accion = "ON" if deseado else "OFF"
                puerto_serie.write(
                    f"LASER {ESP32_INDICE_LASER} {accion}\n".encode("ascii"))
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

    def _conectar(self, serial_mod):
        """Prueba candidatos y devuelve un puerto con PONG confirmado, o None.
        La identificación FINAL es por protocolo: solo nos quedamos con un
        puerto que responda PONG (no le hablamos a desconocidos)."""
        if self._puerto_forzado is not None:
            candidatos = [self._puerto_forzado]
        else:
            candidatos = listar_candidatos()
        if not candidatos:
            self._marcar(False, f"sin candidatos ({RUTA_DEV}/ttyUSB*); "
                                "¿ESP32 conectado?")
            return None

        for ruta in candidatos:
            puerto_serie = None
            try:
                puerto_serie = serial_mod.Serial(
                    ruta, ESP32_BAUDIOS,
                    timeout=ESP32_TIMEOUT_LECTURA_S,
                    write_timeout=ESP32_TIMEOUT_ESCRITURA_S)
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
                        self._puerto = ruta
                    self._marcar(True, f"ESP32 en {ruta}")
                    # STATUS ANTES del primer mando: si el watchdog del ESP32
                    # se disparó mientras estuvimos fuera, el latch TRIPPED
                    # se ve aquí (el primer LASER ... del bucle lo limpiará).
                    try:
                        puerto_serie.write(b"STATUS\n")
                        fin = time.monotonic() + 3 * ESP32_TIMEOUT_LECTURA_S
                        while time.monotonic() < fin:
                            if self._leer_respuestas(puerto_serie):
                                break
                    except Exception:
                        pass
                    return puerto_serie
                self._cerrar(puerto_serie)
            except Exception:
                if puerto_serie is not None:
                    self._cerrar(puerto_serie)
            if self._terminar.is_set():
                return None

        self._marcar(False, f"ningún candidato respondió PONG "
                            f"({len(candidatos)} probado(s))")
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
        """Drena las líneas pendientes; True si llegó alguna. Los errores de
        I/O suben al bucle (que los trata como desconexión)."""
        hubo = False
        while getattr(puerto_serie, "in_waiting", 0) > 0:
            cruda = puerto_serie.readline()
            if not cruda:
                break
            hubo = True
            self._procesar_linea(cruda.decode("ascii", "replace").strip())
        return hubo

    def _procesar_linea(self, linea: str) -> None:
        if not linea:
            return
        mayus = linea.upper()
        if mayus in ("OK", "PONG"):
            return  # acks: la viveza ya la cuenta _leer_respuestas
        if mayus.startswith("STATUS"):
            laser_on, watchdog = parsear_status(linea)
            disparo_nuevo = False
            with self._lock:
                if laser_on is not None:
                    self._laser_confirmado = laser_on
                if watchdog is not None:
                    disparo_nuevo = (watchdog == "TRIPPED"
                                     and self._watchdog_esp32 != "TRIPPED")
                    self._watchdog_esp32 = watchdog
            if disparo_nuevo:
                # El latch TRIPPED es transitorio en la telemetría (nuestro
                # propio mando lo limpia al tick siguiente, por contrato):
                # dejar evidencia PEGAJOSA en la consola del operador.
                print("[esp32] el watchdog del ESP32 se DISPARÓ (todo quedó "
                      "apagado en el hub); se reanuda el mando")
        elif mayus.startswith("ERR"):
            # Telemetría, no fatal: el firmware rechazó una línea (ruido).
            with self._lock:
                self._detalle = f"ESP32: {linea}"
