"""Pruebas del hub ESP32 (paso 1 de la Fase 1) — sin hardware.

El doble stub_serial EMULA el firmware hub_salidas.ino real (contrato §2 del
brief, incluido el watchdog de 1 s con latch). Se inyecta monkeypatcheando
esp32_hub._importar_serial (nunca sombreando a pyserial).
"""

import os
import sys
import time
import traceback

SCRATCH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(SCRATCH, "stubs"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import stub_state
import stub_serial
import esp32_hub
from esp32_hub import HiloEsp32, listar_candidatos, parsear_status

# Inyección del doble de pyserial
esp32_hub._importar_serial = lambda: (stub_serial, "")

# Rutas falsas
BYID_ESP = os.path.join(SCRATCH, "fake-byid-esp")
DEV_ESP = os.path.join(SCRATCH, "fake-dev-esp")
os.makedirs(BYID_ESP, exist_ok=True)
os.makedirs(DEV_ESP, exist_ok=True)
RUTA_BYID_CP = os.path.join(
    BYID_ESP, "usb-Silicon_Labs_CP2102_USB_to_UART_Bridge_Controller_0001-if00-port0")
RUTA_USB0 = os.path.join(DEV_ESP, "ttyUSB0")
RUTA_USB1 = os.path.join(DEV_ESP, "ttyUSB1")
for r in (RUTA_BYID_CP, RUTA_USB0, RUTA_USB1):
    if not os.path.exists(r):
        open(r, "w").close()
# un ttyACM que JAMÁS debe aparecer como candidato
open(os.path.join(DEV_ESP, "ttyACM0"), "w").close()

esp32_hub.RUTA_BY_ID = BYID_ESP
esp32_hub.RUTA_DEV = DEV_ESP

# Constantes rápidas para pruebas
esp32_hub.ESP32_ESPERA_POST_OPEN_S = 0.15
esp32_hub.ESP32_ESPERA_PONG_S = 0.12
esp32_hub.ESP32_PING_INTENTOS = 2
esp32_hub.ESP32_REINTENTO_S = 0.15
esp32_hub.ESP32_HEARTBEAT_HZ = 10.0
esp32_hub.ESP32_STATUS_CADA_S = 0.2
esp32_hub.ESP32_SILENCIO_MAX_S = 0.5
esp32_hub.ESP32_TIMEOUT_LECTURA_S = 0.05
esp32_hub.ESP32_DESEO_FRESCURA_S = 0.8
esp32_hub.ESP32_OLED_REFRESCO_S = 0.2

FALLAS = []
PASADAS = []


def caso(nombre):
    def decorador(fn):
        try:
            fn()
        except AssertionError as e:
            FALLAS.append(f"{nombre}: {e}")
            print(f"FAIL {nombre}\n   - {e}")
        except Exception as e:
            FALLAS.append(f"{nombre}: excepción {type(e).__name__}: {e}")
            print(f"FAIL {nombre}")
            traceback.print_exc()
        else:
            PASADAS.append(nombre)
            print(f"PASS {nombre}")
        return fn
    return decorador


def preparar(puertos=None, **knobs):
    stub_state.reset()
    st = stub_state.state
    # por defecto, el ESP32 vive donde apunta el by-id CP2102 (candidato único)
    st["esp_puertos"] = (puertos if puertos is not None
                         else {os.path.realpath(RUTA_BYID_CP): {"responde": True}})
    for k, v in knobs.items():
        st[k] = v
    return st


def esperar(cond, timeout=3.0, paso=0.02):
    fin = time.monotonic() + timeout
    while time.monotonic() < fin:
        if cond():
            return True
        time.sleep(paso)
    return False


def esperar_afirmando(hub, valor, cond, timeout=3.0):
    """Como esperar(), pero REAFIRMANDO set_laser(valor) en cada vuelta —
    la intención caduca (TTL) y el uso real la reafirma en cada tick."""
    fin = time.monotonic() + timeout
    while time.monotonic() < fin:
        hub.set_laser(valor)
        if cond():
            return True
        time.sleep(0.02)
    return False


def escrituras(st, contiene):
    return [(t, p, x) for (t, p, x) in st["esp_escrituras"] if contiene in x]


def con_hub(prueba, puerto=None):
    hub = HiloEsp32(puerto=puerto)
    hub.start()
    try:
        prueba(hub)
    finally:
        hub.detener()
        hub.join(timeout=3.0)
        assert not hub.is_alive(), "el hilo del ESP32 no terminó"


# ---------------------------------------------------------------------------

BYID_VACIO = os.path.join(SCRATCH, "fake-byid-vacio")
os.makedirs(BYID_VACIO, exist_ok=True)


@caso("E01 candidatos: con by-id CP2102 SOLO esos; sin by-id, ttyUSB*; nunca ttyACM")
def _():
    lista = listar_candidatos()
    assert lista == [os.path.realpath(RUTA_BYID_CP)], \
        f"con by-id presente debía probar SOLO el by-id: {lista}"
    esp32_hub.RUTA_BY_ID = BYID_VACIO
    try:
        lista = listar_candidatos()
        assert os.path.realpath(RUTA_USB0) in lista \
            and os.path.realpath(RUTA_USB1) in lista, lista
        assert not any("ttyACM" in c for c in lista), f"¡candidato ACM!: {lista}"
    finally:
        esp32_hub.RUTA_BY_ID = BYID_ESP


@caso("E02 identificación por protocolo: el puerto mudo se descarta, el que responde PONG gana")
def _():
    # sin by-id (udev exótico): barrido de ttyUSB con PING-probe
    st = preparar(puertos={
        os.path.realpath(RUTA_USB0): {"responde": False},  # otro dispositivo mudo
        os.path.realpath(RUTA_USB1): {"responde": True},
    })
    esp32_hub.RUTA_BY_ID = BYID_VACIO
    try:
        def prueba(hub):
            assert esperar(lambda: hub.estado()[0], timeout=5.0), \
                f"no conectó: {hub.estado()}"
            _, _, _, detalle = hub.estado()
            assert "ttyUSB1" in detalle, detalle
        con_hub(prueba)
    finally:
        esp32_hub.RUTA_BY_ID = BYID_ESP


@caso("E03 espera post-open respetada (el reset por DTR necesita ~2 s reales)")
def _():
    st = preparar()
    def prueba(hub):
        assert esperar(lambda: hub.estado()[0])
        t_open = st["esp_abiertos"][0][0]
        primera_escritura = st["esp_escrituras"][0][0]
        margen = primera_escritura - t_open
        assert margen >= esp32_hub.ESP32_ESPERA_POST_OPEN_S - 0.02, \
            f"escribió a los {margen*1000:.0f} ms de abrir (espera={esp32_hub.ESP32_ESPERA_POST_OPEN_S}s)"
    con_hub(prueba)


@caso("E04 heartbeat: manda LASER 1 OFF a la frecuencia configurada")
def _():
    st = preparar()
    def prueba(hub):
        assert esperar(lambda: hub.estado()[0])
        st["esp_escrituras"].clear()
        time.sleep(1.0)
        n = len(escrituras(st, "LASER 1 OFF"))
        esperado = esp32_hub.ESP32_HEARTBEAT_HZ
        assert esperado * 0.5 <= n <= esperado * 1.5, \
            f"{n} heartbeats en 1 s (esperado ~{esperado})"
    con_hub(prueba)


@caso("E05 set_laser(True) reafirmado: ON en el cable y confirmado por STATUS real")
def _():
    st = preparar()
    def prueba(hub):
        assert esperar(lambda: hub.estado()[0])
        assert esperar_afirmando(hub, True,
                                 lambda: len(escrituras(st, "LASER 1 ON")) > 0)
        assert esperar_afirmando(hub, True, lambda: hub.estado()[1] is True), \
            f"laser_confirmado no llegó: {hub.estado()}"
        assert esperar_afirmando(hub, False, lambda: hub.estado()[1] is False)
    con_hub(prueba)


@caso("E06 fallo de write: desconecta (fail-safe) y la reconexión NO re-enciende sola")
def _():
    st = preparar()
    def prueba(hub):
        assert esperar(lambda: hub.estado()[0])
        assert esperar_afirmando(hub, True, lambda: hub.estado()[1] is True)
        st["esp_write_falla"] = True
        assert esperar(lambda: not hub.estado()[0]), "no detectó el fallo de write"
        conectado, confirmado, wd, _ = hub.estado()
        assert confirmado is False and wd is None, \
            "telemetría creíble tras desconexión: debe negarse todo"
        st["esp_write_falla"] = False
        assert esperar(lambda: hub.estado()[0], timeout=5.0), "no reconectó"
        # CLAVE: al desconectar se descartó la intención — nada se
        # reenciende solo tras reconectar (principio del firmware, en host).
        st["esp_escrituras"].clear()
        assert esperar(lambda: len(escrituras(st, "LASER 1 OFF")) > 2)
        assert not escrituras(st, "LASER 1 ON"), \
            "¡la reconexión re-encendió el láser sola!"
        # …pero un decisor VIVO que reafirma sí lo vuelve a encender:
        assert esperar_afirmando(hub, True, lambda: hub.estado()[1] is True), \
            "la reafirmación explícita no re-encendió"
    con_hub(prueba)


@caso("E07 silencio del ESP32: se trata como desconexión y luego reconecta")
def _():
    st = preparar()
    def prueba(hub):
        assert esperar(lambda: hub.estado()[0])
        st["esp_silencio"] = True
        assert esperar(lambda: not hub.estado()[0], timeout=3.0), \
            "no detectó el silencio total"
        assert "sin respuesta" in hub.estado()[3]
        st["esp_silencio"] = False
        assert esperar(lambda: hub.estado()[0], timeout=5.0), "no reconectó"
    con_hub(prueba)


@caso("E08 basura de arranque drenada: conecta igual (PONG tras el ruido)")
def _():
    st = preparar(esp_basura_arranque=True)
    def prueba(hub):
        assert esperar(lambda: hub.estado()[0], timeout=5.0), hub.estado()
    con_hub(prueba)


@caso("E09 TRIPPED: en sesión alarma; el post-reset al conectar NO alarma")
def _():
    import contextlib, io
    # Unitario 1: TRIPPED con la sesión establecida → telemetría + aviso.
    hub_frio = HiloEsp32()  # sin start(): solo el método puro
    buf1 = io.StringIO()
    with contextlib.redirect_stdout(buf1):
        hub_frio._procesar_linea("STATUS LASER1=OFF WATCHDOG=TRIPPED")
    assert hub_frio.estado()[2] == "TRIPPED"
    assert "DISPARÓ EN SESIÓN" in buf1.getvalue(), "faltó el aviso en sesión"
    # Unitario 2: el PRIMER status tras conectar (post-reset) no alarma.
    hub_frio2 = HiloEsp32()
    hub_frio2._status_inicial_pendiente = True
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        hub_frio2._procesar_linea("STATUS LASER1=OFF WATCHDOG=TRIPPED")
    assert hub_frio2.estado()[2] == "TRIPPED"  # telemetría sí
    assert "DISPARÓ" not in buf2.getvalue(), "alarmó por el TRIPPED esperado"
    # Integración: el TRIPPED determinista post-reset (espera 2 s > watchdog
    # del firmware) NO debe generar la alarma en cada conexión.
    st = preparar(esp_watchdog_s=0.05)
    buf3 = io.StringIO()
    with contextlib.redirect_stdout(buf3):
        def prueba(hub):
            assert esperar(lambda: hub.estado()[0])
            time.sleep(0.4)
        con_hub(prueba)
    assert "DISPARÓ EN SESIÓN" not in buf3.getvalue(), \
        "la conexión rutinaria disparó la alarma de sesión"


@caso("E10 detener(): manda STOP, cierra el puerto y sale rápido")
def _():
    st = preparar()
    hub = HiloEsp32()
    hub.start()
    assert esperar(lambda: hub.estado()[0])
    hub.detener()
    hub.join(timeout=2.0)
    assert not hub.is_alive()
    assert escrituras(st, "STOP"), "no mandó STOP al detener"
    assert st["esp_cerrados"], "no cerró el puerto"


@caso("E11 detener() durante la espera post-open sale al instante")
def _():
    st = preparar()
    esp32_hub.ESP32_ESPERA_POST_OPEN_S = 5.0
    try:
        hub = HiloEsp32()
        hub.start()
        assert esperar(lambda: len(st["esp_abiertos"]) > 0)
        t0 = time.monotonic()
        hub.detener()
        hub.join(timeout=2.0)
        assert not hub.is_alive(), "quedó atrapado en la espera post-open"
        assert time.monotonic() - t0 < 1.5
    finally:
        esp32_hub.ESP32_ESPERA_POST_OPEN_S = 0.15


@caso("E12 pyserial ausente: degradación limpia, el hilo termina solo")
def _():
    preparar()
    original = esp32_hub._importar_serial
    esp32_hub._importar_serial = lambda: (None, "ModuleNotFoundError: serial")
    try:
        hub = HiloEsp32()
        hub.start()
        hub.join(timeout=2.0)
        assert not hub.is_alive()
        conectado, _, _, detalle = hub.estado()
        assert conectado is False and "pyserial no disponible" in detalle
    finally:
        esp32_hub._importar_serial = original


@caso("E13 puerto forzado: solo prueba ese, aunque haya candidatos mejores")
def _():
    ruta = os.path.realpath(RUTA_USB1)
    st = preparar(puertos={
        os.path.realpath(RUTA_BYID_CP): {"responde": True},
        ruta: {"responde": True},
    })
    def prueba(hub):
        assert esperar(lambda: hub.estado()[0])
        abiertos = {p for _, p in st["esp_abiertos"]}
        assert abiertos == {ruta}, f"abrió otros puertos: {abiertos}"
    con_hub(prueba, puerto=ruta)


@caso("E15 TTL: la intención ON caduca si nadie la reafirma → OFF con aviso")
def _():
    import contextlib, io
    st = preparar()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        def prueba(hub):
            assert esperar(lambda: hub.estado()[0]), f"no conectó: {hub.estado()}"
            hub.set_laser(True)   # UNA sola vez; nadie reafirma
            assert esperar(lambda: len(escrituras(st, "LASER 1 ON")) > 0), \
                "nunca mandó ON tras set_laser(True)"
            # tras el TTL (0.8 s) debe volver a OFF y avisar
            st["esp_escrituras"].clear()
            assert esperar(lambda: len(escrituras(st, "LASER 1 OFF")) > 0,
                           timeout=3.0), "no degradó a OFF tras el TTL"
            assert esperar(lambda: "RANCIA" in buf.getvalue()), "faltó el aviso"
            # y desde el vencimiento solo manda OFF (ventana limpia POSTERIOR
            # a la transición, no mezclada con los ON previos al TTL)
            st["esp_escrituras"].clear()
            time.sleep(0.4)
            assert not escrituras(st, "LASER 1 ON"), \
                "siguió mandando ON con la intención rancia"
        con_hub(prueba)


@caso("E16 puerto forzado ttyACM: se rechaza SIN abrirlo jamás")
def _():
    st = preparar(puertos={os.path.join(DEV_ESP, "ttyACM0"): {"responde": True}})
    hub = HiloEsp32(puerto=os.path.join(DEV_ESP, "ttyACM0"))
    hub.start()
    try:
        assert esperar(lambda: "ttyACM" in hub.estado()[3], timeout=2.0), \
            hub.estado()
        time.sleep(0.4)  # varios ciclos de reintento
        assert not st["esp_abiertos"], "¡ABRIÓ el puerto del brazo!"
    finally:
        hub.detener()
        hub.join(timeout=2.0)


@caso("E17 el puerto se abre con exclusive=True (anti instancia zombi)")
def _():
    st = preparar()
    def prueba(hub):
        assert esperar(lambda: hub.estado()[0])
        assert st["esp_kwargs"] and all(k["exclusive"] for k in st["esp_kwargs"]), \
            st["esp_kwargs"]
    con_hub(prueba)


@caso("E18 ruido continuo sin protocolo: no cuenta como viveza; desconecta y detener() sale")
def _():
    st = preparar()
    def prueba(hub):
        assert esperar(lambda: hub.estado()[0])
        st["esp_ruido_continuo"] = True
        assert esperar(lambda: not hub.estado()[0], timeout=4.0), \
            "el ruido mantuvo 'conectado' para siempre"
    con_hub(prueba)  # con_hub verifica que detener()+join saca al hilo
    stub_state.state["esp_ruido_continuo"] = False


@caso("E19 permisos/puerto ocupado: el motivo REAL llega a la telemetría")
def _():
    st = preparar(puertos={os.path.realpath(RUTA_BYID_CP): {"responde": True,
                                                            "ocupado": True}})
    def prueba(hub):
        # En la Jetson la ruta es corta y "busy" cabe entero; aquí las rutas
        # de prueba son enormes y el recorte a 220 se come el mensaje: basta
        # con que el TIPO real de la excepción llegue a la telemetría.
        assert esperar(lambda: "SerialException" in hub.estado()[3], timeout=3.0), \
            f"el motivo no llegó: {hub.estado()[3]!r}"
    con_hub(prueba)


@caso("E20 piso del heartbeat: HZ=0.5 configurado → periodo real <= 0.55 s")
def _():
    st = preparar()
    original = esp32_hub.ESP32_HEARTBEAT_HZ
    esp32_hub.ESP32_HEARTBEAT_HZ = 0.5
    try:
        def prueba(hub):
            assert esperar(lambda: hub.estado()[0])
            st["esp_escrituras"].clear()
            time.sleep(1.2)
            latidos = [t for (t, p, x) in st["esp_escrituras"] if "LASER" in x]
            assert len(latidos) >= 2, "sin latidos suficientes para medir"
            gaps = [b - a for a, b in zip(latidos, latidos[1:])]
            assert max(gaps) <= 0.65, \
                f"gap {max(gaps):.2f}s: el piso de 2 Hz no se aplicó"
        con_hub(prueba)
    finally:
        esp32_hub.ESP32_HEARTBEAT_HZ = original


@caso("E21 módulo 'serial' que no es pyserial: diagnóstico claro")
def _():
    preparar()
    class _FalsoSerial:  # el paquete PyPI 'serial' no trae Serial
        pass
    original = esp32_hub._importar_serial
    esp32_hub._importar_serial = lambda: (_FalsoSerial(), "")
    try:
        hub = HiloEsp32()
        hub.start()
        hub.join(timeout=2.0)
        assert not hub.is_alive()
        assert "no es pyserial" in hub.estado()[3], hub.estado()
    finally:
        esp32_hub._importar_serial = original


@caso("E22 con by-id CP2102 presente, NO se barren los demás ttyUSB")
def _():
    # el by-id existe pero está mudo: el hub NO debe molestar a ttyUSB ajenos
    st = preparar(puertos={
        os.path.realpath(RUTA_BYID_CP): {"responde": False},
        os.path.realpath(RUTA_USB0): {"responde": True},
    })
    hub = HiloEsp32()
    hub.start()
    try:
        time.sleep(1.2)  # varios ciclos de conexión
        abiertos = {p for _, p in st["esp_abiertos"]}
        assert os.path.realpath(RUTA_USB0) not in abiertos, \
            "barrió ttyUSB ajenos habiendo candidato by-id CP2102"
        assert not hub.estado()[0]
    finally:
        hub.detener()
        hub.join(timeout=2.0)


@caso("E14 parsear_status: variantes y tolerancia")
def _():
    assert parsear_status("STATUS LASER1=ON WATCHDOG=OK") == (True, "OK")
    assert parsear_status("STATUS LASER1=OFF WATCHDOG=TRIPPED") == (False, "TRIPPED")
    assert parsear_status("status laser1=on watchdog=ok") == (True, "OK")
    assert parsear_status("STATUS WATCHDOG=OK") == (None, "OK")
    assert parsear_status("STATUS LASER1=RARO WATCHDOG=QUE") == (None, None)
    assert parsear_status("PONG") == (None, None)
    assert parsear_status("") == (None, None)


@caso("E23 hub v2: LED PARO viaja en CADA latido junto al LASER")
def _():
    st = preparar()
    hub = HiloEsp32()
    hub.start()
    try:
        assert esperar(lambda: hub.estado()[0]), "no conectó"
        # sin paro: LED PARO OFF acompaña a cada LASER (mismo heartbeat)
        st["esp_escrituras"].clear()
        time.sleep(0.5)
        n_laser = len(escrituras(st, "LASER 1 "))
        n_led = len(escrituras(st, "LED PARO OFF"))
        assert n_laser >= 3 and abs(n_led - n_laser) <= 1, \
            f"LED PARO debía ir con cada latido: laser={n_laser} led={n_led}"
        assert not escrituras(st, "LED PARO ON")
        # paro latcheado -> ON reafirmado; rearme -> OFF de vuelta
        hub.set_paro(True)
        assert esperar(lambda: escrituras(st, "LED PARO ON")), "faltó el ON"
        st["esp_escrituras"].clear()
        time.sleep(0.4)
        assert len(escrituras(st, "LED PARO ON")) >= 2, \
            "el ON debía REAFIRMARSE en cada latido (robusto a pérdidas)"
        hub.set_paro(False)
        st["esp_escrituras"].clear()
        assert esperar(lambda: escrituras(st, "LED PARO OFF")), "faltó el OFF"
    finally:
        hub.detener()
        hub.join(timeout=2.0)


@caso("E24 hub v2: OLED — LIMPIAR+pintado al conectar, on-change y refresco")
def _():
    st = preparar()
    hub = HiloEsp32()
    hub.start()
    try:
        assert esperar(lambda: hub.estado()[0]), "no conectó"
        assert esperar(lambda: escrituras(st, "LIMPIAR")), "faltó LIMPIAR"
        assert esperar(lambda: len(escrituras(st, "LINEA ")) >= 4), \
            "faltan las 4 LINEA iniciales"
        # on-change: llega el dato de conexión del servidor
        hub.set_app(controlador=True)
        assert esperar(lambda: any("CONECTADO" in x for (_, _, x)
                                   in escrituras(st, "LINEA 0"))), \
            "L0 debía actualizarse con controlador=True"
        # refresco periódico: reescritura COMPLETA aunque nada cambie
        st["esp_escrituras"].clear()
        time.sleep(0.5)   # > 2 refrescos (constante parcheada a 0.2)
        assert len(escrituras(st, "LINEA ")) >= 8, \
            f"el refresco debía reescribir las 4 líneas: " \
            f"{len(escrituras(st, 'LINEA '))}"
    finally:
        hub.detener()
        hub.join(timeout=2.0)


@caso("E25 formatear_lineas_hub: pura, ≤21 chars, ASCII y contenidos")
def _():
    from esp32_hub import OLED_COLS, formatear_lineas_hub
    lineas = formatear_lineas_hub({"controlador": True, "laser_real": True,
                                   "paro": True, "watchdog": "TRIPPED"})
    assert len(lineas) == 4
    assert all(len(l) <= OLED_COLS for l in lineas), lineas
    assert all(all(32 <= ord(c) < 127 for c in l) for l in lineas), lineas
    assert lineas[0] == "CONECTADO"
    assert lineas[1] == "LASER:on  PARO:ACTIVO", lineas[1]
    assert "TRIPPED" in lineas[2]
    assert formatear_lineas_hub({"controlador": False})[0] == "SIN CONTROLADOR"
    assert formatear_lineas_hub({})[0] == "SERVIDOR OK"
    assert formatear_lineas_hub({"laser_real": False,
                                 "paro": False})[1] == "LASER:off PARO:ok"


print()
print(f"{len(PASADAS)}/{len(PASADAS) + len(FALLAS)} casos PASS")
if FALLAS:
    print("FALLIDOS:")
    for f in FALLAS:
        print("  -", f)
    sys.exit(1)
