"""Panel físico del operador (ESP32: botones LÁSER/PARO + OLED + 2 LEDs).

Segundo dispositivo serie de la máquina del operador, OPCIONAL: sin panel,
el cliente opera igual (PARO por teclado). Su hilo es dueño exclusivo del
puerto y NUNCA frena el stream de pose (patrón HiloEsp32/HiloCamara).

CONTRATO (FIJO, validado en hardware): 115200 8N1, líneas \\n.
  Panel→host: PANEL LISTO (al (re)arrancar) · BTN LASER DOWN|UP ·
              BTN PARO DOWN|UP (flancos) ·
              ESTADO LASER=<UP|DOWN> PARO=<UP|DOWN> cada ~250 ms
              (DOWN = presionado) · PONG PANEL (a PING) · ERR <motivo>
  Host→panel: PING · LINEA <0-3> <texto ≤21> · LIMPIAR ·
              LED LASER ON|OFF · LED PARO ON|OFF   (sin ack; inválido→ERR)
  El panel tiene watchdog de ENLACE: sin tráfico del host ~3 s muestra
  "SIN ENLACE" — por eso el refresco periódico de la OLED es obligatorio.

REGLAS DE SEGURIDAD (ADR-028):
- Los FLANCOS son el camino rápido; el ESTADO periódico es LA VERDAD: un
  BTN LASER UP perdido se corrige en ≤250 ms con el siguiente ESTADO — el
  láser jamás se queda pegado en ON por un flanco perdido.
- PARO: se dispara en el flanco DOWN y también por transición UP→DOWN
  vista en ESTADO (flanco perdido). Una vez por pulsación, sin repetir
  cada 250 ms. El rearme NO existe en el panel (deliberado).
- Silencio del panel (> PANEL_SILENCIO_MAX_S, 4× la cadencia del ESTADO):
  si el láser estaba pedido, se manda OFF YA; se reconecta con backoff.
- PANEL LISTO a media sesión (reset del ESP32): los botones físicos
  quedan UP → láser a OFF y repintado completo de OLED+LEDs.
- Los LEDs y la OLED muestran el estado REAL del servidor (broadcast),
  nunca la intención local (mismo principio que ADR-021).

Las pruebas monkeypatchean `_importar_serial` y `_listar_comports`.
"""

import threading
import time

PANEL_BAUDIOS = 115200
PANEL_ESPERA_POST_OPEN_S = 2.0   # abrir el puerto puede resetear el ESP32 (DTR)
PANEL_PING_INTENTOS = 3
PANEL_ESPERA_PONG_S = 0.5
PANEL_TIMEOUT_LECTURA_S = 0.1
PANEL_SILENCIO_MAX_S = 1.0       # 4× la cadencia del ESTADO (250 ms)
PANEL_REFRESCO_S = 1.2           # < watchdog de enlace del panel (~3 s)
PANEL_REINTENTO_S = 2.0
OLED_FILAS = 4
OLED_COLS = 21

# VIDs típicos de placas ESP32 (solo ORDENAN candidatos; decide el protocolo)
VIDS_ESP32 = {0x10C4, 0x1A86}


def _importar_serial():
    """pyserial, tarde (las pruebas monkeypatchean ESTA función)."""
    try:
        import serial
        return serial, ""
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


def _listar_comports():
    """pyserial list_ports (las pruebas monkeypatchean ESTA función)."""
    from serial.tools import list_ports
    return list(list_ports.comports())


# ---------------------------------------------------------------------------
# OLED / LEDs: formato (funciones PURAS, testeables)
# ---------------------------------------------------------------------------

def _ascii_oled(texto: str) -> str:
    """La OLED es ASCII: acentos y rarezas se degradan, nunca rompen."""
    limpio = []
    for c in str(texto):
        if c == "\n":
            c = " "
        limpio.append(c if 32 <= ord(c) < 127 else "?")
    return "".join(limpio)[:OLED_COLS]


def formatear_lineas(app: dict) -> list:
    """Estado del cliente -> las 4 líneas de la OLED (≤21 chars, ASCII).

    app: conexion ('CONECTADO'|'CONECTANDO...'|'SIN SERVIDOR'),
         laser_real (bool|None: None = sin hub en el servidor),
         paro (bool|None), hz (float|None), fallos (int), mensaje (str).
    La distinción CLAVE: si el servidor se cae pero el cliente vive, L0
    dice SIN SERVIDOR y el refresco continúa — la pantalla "SIN ENLACE"
    del panel queda reservada para "el cliente murió".
    """
    laser = app.get("laser_real")
    laser_txt = "--" if laser is None else ("on" if laser else "off")
    paro = app.get("paro")
    paro_txt = "ACTIVO" if paro else ("ok" if paro is not None else "--")
    hz = app.get("hz")
    hz_txt = f"{hz:.0f}Hz" if hz else "--"
    return [
        _ascii_oled(app.get("conexion", "ARRANCANDO...")),
        _ascii_oled(f"LASER:{laser_txt:<3} PARO:{paro_txt}"),
        _ascii_oled(f"POSE {hz_txt} FALLOS:{app.get('fallos', 0)}"),
        _ascii_oled(app.get("mensaje", "")),
    ]


def leds_de(app: dict):
    """(led_laser, led_paro) desde el estado REAL del servidor: el LED del
    láser refleja `laser_real` (lo que confirmó el firmware del follower),
    el del paro el latch del núcleo (se apaga al rearmar)."""
    return (bool(app.get("laser_real")), bool(app.get("paro")))


# ---------------------------------------------------------------------------
# Detección del puerto (probe por protocolo: PONG PANEL)
# ---------------------------------------------------------------------------

def _probar_panel(ruta: str, serial_mod) -> bool:
    """¿Responde `PONG PANEL` en esta ruta? El brazo líder habla Feetech
    binario a 1 Mbaud: jamás responde eso. NUNCA lanza (puerto ocupado o
    ajeno = False y se sigue)."""
    s = None
    try:
        s = serial_mod.Serial(ruta, baudrate=PANEL_BAUDIOS,
                              timeout=PANEL_TIMEOUT_LECTURA_S,
                              write_timeout=1.0)
        # Abrir puede resetear el ESP32 (DTR): darle su arranque. Un
        # "PANEL LISTO" del boot también lo identifica, pero se confirma
        # con PING→PONG (el LISTO podría ser residuo viejo del buffer).
        fin_arranque = time.monotonic() + PANEL_ESPERA_POST_OPEN_S
        visto_listo = False
        while time.monotonic() < fin_arranque:
            linea = s.readline().decode("ascii", "replace").strip()
            if linea == "PANEL LISTO":
                visto_listo = True
                break
        if not visto_listo:
            try:
                s.reset_input_buffer()
            except Exception:
                pass
        for _ in range(PANEL_PING_INTENTOS):
            s.write(b"PING\n")
            fin = time.monotonic() + PANEL_ESPERA_PONG_S
            while time.monotonic() < fin:
                linea = s.readline().decode("ascii", "replace").strip()
                if linea == "PONG PANEL":
                    return True
        return False
    except Exception:
        return False
    finally:
        if s is not None:
            try:
                s.close()
            except Exception:
                pass


def detectar_panel(excluir=(), forzado=None):
    """Ruta del panel o None (el panel es OPCIONAL: None no es error...
    salvo con `forzado`, que se valida con el mismo probe y sí lanza:
    forzar un puerto sin panel no debe operar a ciegas)."""
    serial_mod, detalle = _importar_serial()
    if serial_mod is None:
        if forzado:
            raise RuntimeError(f"no se pudo importar pyserial ({detalle})")
        print(f"[panel] sin pyserial ({detalle}): se sigue sin panel")
        return None

    if forzado:
        if forzado in excluir:
            raise RuntimeError(
                f"panel={forzado} es el puerto del BRAZO líder — revisa "
                "config.txt")
        if _probar_panel(forzado, serial_mod):
            return forzado
        raise RuntimeError(
            f"en panel={forzado} nadie respondió 'PONG PANEL'. ¿Es el "
            "puerto correcto? Quita panel= del config para autodetectar.")

    candidatos = [p for p in _listar_comports() if p.device not in excluir]
    # VIDs de ESP32 primero (solo ordenan; el protocolo decide)
    candidatos.sort(key=lambda p: 0 if getattr(p, "vid", None) in VIDS_ESP32
                    else 1)
    for p in candidatos:
        if _probar_panel(p.device, serial_mod):
            print(f"[panel] panel encontrado en {p.device} (PONG PANEL)")
            return p.device
    return None


# ---------------------------------------------------------------------------
# El hilo del panel
# ---------------------------------------------------------------------------

class HiloPanel(threading.Thread):
    """Dueño del serie del panel. API no bloqueante:
        set_app(**campos)  -> qué mostrar (OLED/LEDs)
        nivel_laser()      -> deseo actual del botón (para re-aplicar tras
                              una reconexión del WS)
        conectado()/detalle()
        detener()
    `destino` debe ofrecer .paro() y .laser(bool), thread-safe (los llama
    ESTE hilo para latencia mínima del PARO)."""

    def __init__(self, puerto: str, destino):
        super().__init__(daemon=True, name="panel-operador")
        self.puerto = puerto
        self._destino = destino
        self._terminar = threading.Event()
        self._lock = threading.Lock()
        self._app = {"conexion": "ARRANCANDO..."}
        self._sucio = True
        self._conectado = False
        self._detalle = "sin conectar"
        # deseo del botón del láser (nivel) y último estado visto del paro
        self._btn_laser = False
        self._paro_abajo = False

    # ---------------- API (cualquier hilo) ----------------

    def set_app(self, **campos) -> None:
        with self._lock:
            cambia = any(self._app.get(k) != v for k, v in campos.items())
            self._app.update(campos)
            if cambia:
                self._sucio = True

    def nivel_laser(self) -> bool:
        with self._lock:
            return self._btn_laser

    def conectado(self) -> bool:
        with self._lock:
            return self._conectado

    def detalle(self) -> str:
        with self._lock:
            return self._detalle

    def detener(self) -> None:
        self._terminar.set()

    # ---------------- interno (solo este hilo) ----------------

    def _marcar(self, conectado: bool, detalle: str) -> None:
        with self._lock:
            self._conectado = conectado
            self._detalle = detalle

    def run(self) -> None:
        try:
            self._bucle()
        except Exception as e:
            self._soltar_laser()
            self._marcar(False, f"fallo interno del hilo del panel: "
                                f"{type(e).__name__}: {e}")
            print(f"[panel] {self._detalle} — el cliente sigue sin panel")

    def _bucle(self) -> None:
        serial_mod, detalle = _importar_serial()
        if serial_mod is None:
            self._marcar(False, f"pyserial no disponible ({detalle})")
            return
        while not self._terminar.is_set():
            s = None
            try:
                s = self._conectar(serial_mod)
                self._operar(s)
            except Exception as e:
                # CLAVE: al perder el panel, el láser no se queda pegado.
                self._soltar_laser()
                self._marcar(False, f"{type(e).__name__}: {e}")
                if not self._terminar.is_set():
                    print(f"[panel] desconectado ({self._detalle}) — "
                          f"reintento en {PANEL_REINTENTO_S:.0f} s; el brazo "
                          "y el teclado siguen")
            finally:
                if s is not None:
                    try:
                        s.close()
                    except Exception:
                        pass
            if self._terminar.wait(PANEL_REINTENTO_S):
                break
        # Salida ORDENADA (detener()): si el operador venía sosteniendo el
        # botón, su deseo muere con este hilo — no se delega en el cierre
        # del WS (defensa en profundidad; además el servidor tiene su
        # hombre-muerto y el hub del follower su TTL).
        self._soltar_laser()

    def _soltar_laser(self) -> None:
        """El botón físico ya no nos habla: su deseo muere con él."""
        with self._lock:
            estaba = self._btn_laser
            self._btn_laser = False
        if estaba:
            try:
                self._destino.laser(False)
            except Exception:
                pass

    def _conectar(self, serial_mod):
        s = serial_mod.Serial(self.puerto, baudrate=PANEL_BAUDIOS,
                              timeout=PANEL_TIMEOUT_LECTURA_S,
                              write_timeout=1.0)
        # arranque post-DTR: esperar interrumpible y confirmar identidad
        fin = time.monotonic() + PANEL_ESPERA_POST_OPEN_S
        while time.monotonic() < fin and not self._terminar.is_set():
            linea = s.readline().decode("ascii", "replace").strip()
            if linea == "PANEL LISTO":
                break
        vivo = False
        for _ in range(PANEL_PING_INTENTOS):
            s.write(b"PING\n")
            tope = time.monotonic() + PANEL_ESPERA_PONG_S
            while time.monotonic() < tope:
                linea = s.readline().decode("ascii", "replace").strip()
                if linea == "PONG PANEL":
                    vivo = True
                    break
            if vivo:
                break
        if not vivo:
            s.close()
            raise OSError(f"sin PONG PANEL en {self.puerto}")
        self._marcar(True, f"panel en {self.puerto}")
        print(f"[panel] conectado — {self._detalle}")
        return s

    # ---- pintado OLED + LEDs ----

    def _pintar(self, s, completo: bool) -> None:
        with self._lock:
            app = dict(self._app)
            self._sucio = False
        lineas = formatear_lineas(app)
        led_laser, led_paro = leds_de(app)
        if completo:
            s.write(b"LIMPIAR\n")
            self._lineas_escritas = [None] * OLED_FILAS
            self._leds_escritos = (None, None)
        for n, texto in enumerate(lineas):
            if self._lineas_escritas[n] != texto:
                s.write(f"LINEA {n} {texto}\n".encode("ascii", "replace"))
                self._lineas_escritas[n] = texto
        deseo = (led_laser, led_paro)
        if self._leds_escritos != deseo:
            s.write(b"LED LASER ON\n" if led_laser else b"LED LASER OFF\n")
            s.write(b"LED PARO ON\n" if led_paro else b"LED PARO OFF\n")
            self._leds_escritos = deseo

    def _operar(self, s) -> None:
        self._lineas_escritas = [None] * OLED_FILAS
        self._leds_escritos = (None, None)
        self._pintar(s, completo=True)
        ultima_rx = time.monotonic()
        proximo_refresco = time.monotonic() + PANEL_REFRESCO_S

        while not self._terminar.is_set():
            cruda = s.readline()
            ahora = time.monotonic()
            if cruda:
                linea = cruda.decode("ascii", "replace").strip()
                if linea:
                    ultima_rx = ahora
                    if self._procesar(linea, s):
                        proximo_refresco = ahora + PANEL_REFRESCO_S
                        continue
            elif ahora - ultima_rx > PANEL_SILENCIO_MAX_S:
                # el ESTADO viene cada ~250 ms: 4 perdidos = panel caído
                raise OSError(
                    f"panel en silencio > {PANEL_SILENCIO_MAX_S:.1f} s")

            with self._lock:
                sucio = self._sucio
            if sucio or ahora >= proximo_refresco:
                # el refresco periódico también alimenta el watchdog de
                # ENLACE del panel (~3 s): siempre escribe algo
                self._pintar(s, completo=False)
                if ahora >= proximo_refresco:
                    s.write(b"PING\n")   # tráfico garantizado aunque nada cambie
                proximo_refresco = ahora + PANEL_REFRESCO_S

    def _procesar(self, linea: str, s) -> bool:
        """True si la línea exigió repintado completo (reset del panel)."""
        if linea == "PONG PANEL":
            return False
        if linea == "PANEL LISTO":
            # reset del ESP32 a media sesión: botones físicamente UP
            print("[panel] el panel se reinició: re-sincronizando")
            self._soltar_laser()
            with self._lock:
                self._paro_abajo = False
            self._pintar(s, completo=True)
            return True
        if linea.startswith("BTN LASER "):
            self._aplicar_laser(linea.endswith(" DOWN"))
            return False
        if linea.startswith("BTN PARO "):
            if linea.endswith(" DOWN"):
                self._aplicar_paro()
            else:
                with self._lock:
                    self._paro_abajo = False
            return False
        if linea.startswith("ESTADO "):
            estados = dict(p.split("=", 1) for p in linea.split()[1:]
                           if "=" in p)
            # LA VERDAD: el ESTADO manda sobre los flancos (flanco perdido
            # del láser corregido en <=250 ms; paro por transición).
            if "LASER" in estados:
                self._aplicar_laser(estados["LASER"] == "DOWN")
            if "PARO" in estados:
                if estados["PARO"] == "DOWN":
                    self._aplicar_paro()
                else:
                    with self._lock:
                        self._paro_abajo = False
            return False
        if linea.startswith("ERR "):
            print(f"[panel] ERR del panel: {linea[4:][:120]}")
            return False
        return False   # basura: ignorar (el contrato es de dos lados)

    def _aplicar_laser(self, abajo: bool) -> None:
        """Nivel deseado del botón. Solo habla al servidor si CAMBIA (los
        ESTADO concordantes cada 250 ms no generan tráfico)."""
        with self._lock:
            if self._btn_laser == abajo:
                return
            self._btn_laser = abajo
        self._destino.laser(abajo)

    def _aplicar_paro(self) -> None:
        """Una vez por pulsación (transición UP→DOWN, venga de flanco o de
        ESTADO); un DOWN sostenido no re-manda cada 250 ms."""
        with self._lock:
            if self._paro_abajo:
                return
            self._paro_abajo = True
        self._destino.paro()
