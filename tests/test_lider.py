"""Pruebas del cliente ligero del LÍDER (Fase 2, paso 3) — sin hardware.

Tres capas:
  LN) normalización: fórmula EXACTA de lerobot contra valores calculados a
      mano del JSON real de calibración (incluye signo-magnitud y clamps)
  LB/LP) bus y probe del puerto con el stub de scservo_sdk (inyectado por
      monkeypatch de bus_lider._importar_scs — jamás un serial.py falso)
  LR) full-stack REAL: servidor aiohttp + bucle de control (robot stub) +
      RedLider con websocket-client DE VERDAD sobre 127.0.0.1
"""

import asyncio
import json
import os
import sys
import threading
import time
import traceback
from types import SimpleNamespace

SCRATCH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(SCRATCH, "stubs"))
sys.path.insert(0, os.path.join(os.path.dirname(SCRATCH), "cliente_lider"))
sys.path.insert(0, os.path.dirname(SCRATCH))

import aiohttp
from aiohttp import web

import stub_state
import scservo_sdk as scs_stub          # el stub (stubs/ va primero en el path)
import brazo as modulo_brazo
import servidor_ws
from fuente_ws import FuenteWebSocket
from nucleo import bucle_control

import normalizacion
import bus_lider
import puerto_lider
from bus_lider import BusLider
from normalizacion import (
    BIT_SIGNO_HOMING_OFFSET,
    MOTORES,
    cargar_calibracion,
    decode_sign_magnitude,
    encode_sign_magnitude,
    leer_posicion_normalizada,
)
from red_lider import RedLider

# inyección del stub del SDK (nunca sombreando al real)
bus_lider._importar_scs = lambda: (scs_stub, "")

CALIB = cargar_calibracion()   # el JSON REAL que viaja con el cliente

TOKEN = "token-lider-prueba-1234"
HOST = "127.0.0.1"
_puerto_ws = [19400]

FALLAS = []
PASADAS = []


def caso(nombre):
    def decorador(corrutina):
        async def envuelto():
            try:
                await corrutina()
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
        return envuelto
    return decorador


def preparar_lider_ok(puerto="COM7"):
    """stub_state listo: líder completo en `puerto`, EEPROM = JSON."""
    stub_state.reset()
    st = stub_state.state
    st["lider_puertos"] = {puerto: True}
    for motor, cal in CALIB.items():
        st["lider_homing"][cal["id"]] = encode_sign_magnitude(
            cal["homing_offset"], BIT_SIGNO_HOMING_OFFSET)
        st["lider_pos"][cal["id"]] = (cal["range_min"] + cal["range_max"]) // 2
    return st


# ---------------------------------------------------------------------------
# LN) normalización exacta (la prueba de aceptación en software; el
#     cross-check contra lerobot en la Jetson es el paso 5)
# ---------------------------------------------------------------------------

@caso("LN01 fórmula exacta de lerobot contra valores calculados del JSON real")
async def ln01():
    # extremos y centro de shoulder_pan (RANGE_M100_100, rango 758..3456)
    assert leer_posicion_normalizada("shoulder_pan", 758, CALIB) == -100.0
    assert leer_posicion_normalizada("shoulder_pan", 3456, CALIB) == 100.0
    # centro exacto: (758+3456)/2 = 2107 -> 0.0 clavado
    assert leer_posicion_normalizada("shoulder_pan", 2107, CALIB) == 0.0
    # gripper (RANGE_0_100, rango 1570..2866): 0, 100 y 50 exactos
    assert leer_posicion_normalizada("gripper", 1570, CALIB) == 0.0
    assert leer_posicion_normalizada("gripper", 2866, CALIB) == 100.0
    assert leer_posicion_normalizada("gripper", 2218, CALIB) == 50.0
    # wrist_roll (M100_100 con rango 0..4095, confirmado en hardware)
    assert leer_posicion_normalizada("wrist_roll", 0, CALIB) == -100.0
    assert leer_posicion_normalizada("wrist_roll", 4095, CALIB) == 100.0
    v = leer_posicion_normalizada("wrist_roll", 2048, CALIB)
    assert abs(v - ((2048 / 4095) * 200 - 100)) < 1e-12, v
    # fuera de rango: lerobot ACOTA antes de normalizar (bounded_val)
    assert leer_posicion_normalizada("shoulder_pan", 200, CALIB) == -100.0
    assert leer_posicion_normalizada("shoulder_pan", 4000, CALIB) == 100.0
    # signo-magnitud del Present_Position (bit 15): un valor negativo
    # decodifica y luego acota al mínimo del rango
    crudo_negativo = (1 << 15) | 10        # = -10 decodificado
    assert leer_posicion_normalizada("shoulder_pan", crudo_negativo, CALIB) == -100.0


@caso("LN02 signo-magnitud verbatim: el homing del JSON viaja bien (bit 11)")
async def ln02():
    # -1874 (shoulder_pan del JSON real) codifica con el bit 11
    cod = encode_sign_magnitude(-1874, 11)
    assert cod == (1 << 11) | 1874, hex(cod)
    assert decode_sign_magnitude(cod, 11) == -1874
    # positivo intacto; ida y vuelta
    assert decode_sign_magnitude(encode_sign_magnitude(961, 11), 11) == 961
    # magnitud imposible -> ValueError (verbatim de lerobot)
    try:
        encode_sign_magnitude(5000, 11)
        assert False, "debía lanzar ValueError"
    except ValueError:
        pass


@caso("LN03 cargar_calibracion falla FUERTE ante un JSON malo")
async def ln03():
    import tempfile
    def escribir(datos):
        f = tempfile.NamedTemporaryFile("w", suffix=".json", dir=SCRATCH,
                                        delete=False, encoding="utf-8")
        json.dump(datos, f)
        f.close()
        return f.name
    malos = []
    d = {m: dict(c) for m, c in CALIB.items()}
    d.pop("gripper")
    malos.append((escribir(d), "faltan"))
    d = {m: dict(c) for m, c in CALIB.items()}
    d["shoulder_pan"]["id"] = 3
    malos.append((escribir(d), "id"))
    d = {m: dict(c) for m, c in CALIB.items()}
    d["elbow_flex"]["range_min"] = d["elbow_flex"]["range_max"]
    malos.append((escribir(d), "rango"))
    d = {m: dict(c) for m, c in CALIB.items()}
    d["wrist_flex"]["homing_offset"] = "961"
    malos.append((escribir(d), "entero"))
    try:
        for ruta, motivo in malos:
            try:
                cargar_calibracion(ruta)
                assert False, f"debía fallar ({motivo})"
            except ValueError:
                pass
    finally:
        for ruta, _ in malos:
            os.unlink(ruta)


# ---------------------------------------------------------------------------
# LB) el bus del líder con el SDK simulado
# ---------------------------------------------------------------------------

@caso("LB01 abrir(): ping 6, torque OFF en los 6 y EEPROM verificada")
async def lb01():
    st = preparar_lider_ok()
    bus = BusLider("COM7", CALIB)
    bus.abrir()
    apagados = [(sid, v) for (_, sid, addr, v) in st["lider_torque"] if addr == 40]
    assert apagados == [(i, 0) for i in range(1, 7)], \
        f"el torque debía apagarse en los 6: {apagados}"
    bus.cerrar()


@caso("LB02 EEPROM ≠ JSON aborta con diagnóstico (frame equivocado = poses erróneas)")
async def lb02():
    st = preparar_lider_ok()
    st["lider_homing"][3] = encode_sign_magnitude(999, BIT_SIGNO_HOMING_OFFSET)
    bus = BusLider("COM7", CALIB)
    try:
        bus.abrir()
        assert False, "debía abortar por el homing desajustado"
    except RuntimeError as e:
        assert "NO coincide" in str(e) and "elbow_flex" in str(e), e
    # y un servo mudo tampoco pasa
    st = preparar_lider_ok()
    st["ping_fail"].add(4)
    try:
        BusLider("COM7", CALIB).abrir()
        assert False, "debía abortar por servo mudo"
    except RuntimeError as e:
        assert "wrist_flex" in str(e) and "5V" in str(e), e


@caso("LB03 leer_pose normaliza; un fallo transitorio salta el ciclo ENTERO")
async def lb03():
    st = preparar_lider_ok()
    bus = BusLider("COM7", CALIB)
    bus.abrir()
    st["lider_pos"][1] = 2107      # centro exacto -> 0.0
    st["lider_pos"][6] = 2218      # gripper 50.0
    pose = bus.leer_pose()
    assert pose is not None and set(pose) == set(MOTORES)
    assert pose["shoulder_pan"] == 0.0 and pose["gripper"] == 50.0, pose
    # transitorio en UN motor -> None (nada de poses parciales) y contador
    st["lider_read_fail"].add(5)
    assert bus.leer_pose() is None and bus.fallos_seguidos == 1
    st["lider_read_fail"].clear()
    assert bus.leer_pose() is not None and bus.fallos_seguidos == 0
    bus.cerrar()


# ---------------------------------------------------------------------------
# LP) resolución del puerto por PROBE (el serial del WCH cambia por replug)
# ---------------------------------------------------------------------------

def _comports(*puertos):
    return [SimpleNamespace(device=d, vid=v) for d, v in puertos]


@caso("LP01 probe: elige el COM donde responden LOS 6 (no por serial)")
async def lp01():
    st = preparar_lider_ok(puerto="COM7")
    original = puerto_lider._listar_comports
    try:
        # dos placas WCH (una sin servos) y un puerto ajeno
        puerto_lider._listar_comports = lambda: _comports(
            ("COM1", 0x2341), ("COM3", 0x1A86), ("COM7", 0x1A86))
        assert puerto_lider.resolver_puerto_lider() == "COM7"
        # sin VID reportado en ningún puerto: se prueban todos igual
        puerto_lider._listar_comports = lambda: _comports(
            ("COM3", None), ("COM7", None))
        assert puerto_lider.resolver_puerto_lider() == "COM7"
        # ninguno con el líder completo -> diagnóstico con conteos
        st["lider_puertos"] = {"COM9": True}
        puerto_lider._listar_comports = lambda: _comports(("COM3", 0x1A86))
        try:
            puerto_lider.resolver_puerto_lider()
            assert False, "debía fallar sin líder completo"
        except RuntimeError as e:
            assert "0/6" in str(e) and "5V" in str(e), e
    finally:
        puerto_lider._listar_comports = original


@caso("LP02 --puerto forzado se valida con el mismo probe")
async def lp02():
    preparar_lider_ok(puerto="COM5")
    assert puerto_lider.resolver_puerto_lider("COM5") == "COM5"
    try:
        puerto_lider.resolver_puerto_lider("COM8")   # ahí no hay líder
        assert False, "el puerto forzado sin líder debía fallar"
    except RuntimeError as e:
        assert "COM8" in str(e), e


# ---------------------------------------------------------------------------
# LR) full-stack: servidor + núcleo reales; websocket-client real
# ---------------------------------------------------------------------------

class EntornoLider:
    """Servidor aiohttp + hilo de control (robot stub) + líder simulado."""

    def __init__(self, watchdog_ms=500, hz=50.0, hub=None):
        self.watchdog_ms = watchdog_ms
        self.hz = hz
        self.hub = hub
        _puerto_ws[0] += 1
        self.puerto = _puerto_ws[0]
        self.url = f"ws://{HOST}:{self.puerto}/ws"

    async def __aenter__(self):
        st = preparar_lider_ok()
        st["modo_fisica"] = True
        st["obs_limit"] = 10 ** 9
        self.st = st
        self.brazo = modulo_brazo.BrazoFollower("puerto-falso")
        self.brazo.conectar()
        self.fuente = FuenteWebSocket(paso=1.0, watchdog_ms=self.watchdog_ms)
        self.app = servidor_ws.crear_app(self.fuente, TOKEN, self.watchdog_ms,
                                         hub=self.hub)
        self.estado_srv = self.app["estado"]
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.sitio = web.TCPSite(self.runner, HOST, self.puerto)
        await self.sitio.start()
        self.excepciones = []

        def correr():
            try:
                bucle_control(self.brazo, self.fuente, hz=self.hz,
                              mostrar_display=False)
            except BaseException as e:
                self.excepciones.append(e)

        self.hilo = threading.Thread(target=correr, name="control-lider-test")
        self.hilo.start()
        for _ in range(100):
            if self.fuente.instantanea() is not None:
                break
            await asyncio.sleep(0.02)
        return self

    async def __aexit__(self, *exc):
        self.fuente.pedir_salir()
        self.hilo.join(timeout=5.0)
        await self.runner.cleanup()
        if self.hilo.is_alive():
            raise AssertionError("el hilo de control no terminó")
        if self.excepciones:
            raise AssertionError(f"el bucle lanzó: {self.excepciones[0]!r}")
        return False

    def pos(self, motor):
        return self.st["fisica_pos"][motor]


def _stream_en_hilo(env, resultado, segundos=3.0, hz=30.0):
    """El CLIENTE de verdad, en un hilo: bus stub + RedLider real."""
    try:
        bus = BusLider("COM7", CALIB)
        bus.abrir()
        red = RedLider(env.url, TOKEN)
        rol = red.conectar()
        resultado["rol"] = rol
        if rol != "controlador":
            red.cerrar()
            return
        # el líder "se mueve" a shoulder_pan=+20 (crudo del centro hacia arriba)
        objetivo_crudo = 2107 + int((3456 - 758) * 0.1)   # +20 normalizado
        stub_state.state["lider_pos"][1] = objetivo_crudo
        fin = time.monotonic() + segundos
        while time.monotonic() < fin and red.viva:
            pose = bus.leer_pose()
            if pose is not None:
                red.enviar_pose(pose)
                resultado["ultima_pose"] = pose
            if abs(env.pos("shoulder_pan") - pose["shoulder_pan"]) < 0.5 \
                    and abs(pose["shoulder_pan"] - 20.0) < 0.5:
                break
            time.sleep(1.0 / hz)
        resultado["estado"] = red.estado()
        red.enviar_paro()
        time.sleep(0.3)
        resultado["estado_tras_paro"] = red.estado()
        red.cerrar()
        bus.cerrar()
        resultado["ok"] = True
    except BaseException as e:
        resultado["error"] = f"{type(e).__name__}: {e}"


@caso("LR01 full-stack real: el follower sigue al líder; el PARO del cliente corta")
async def lr01():
    async with EntornoLider() as env:
        resultado = {}
        hilo = threading.Thread(target=_stream_en_hilo, args=(env, resultado))
        hilo.start()
        while hilo.is_alive():
            await asyncio.sleep(0.05)
        hilo.join()
        assert "error" not in resultado, resultado.get("error")
        assert resultado.get("rol") == "controlador"
        # el follower (física del stub) llegó a la pose del líder (~+20)
        assert abs(env.pos("shoulder_pan") - 20.0) < 1.0, \
            f"el follower no siguió: {env.pos('shoulder_pan')}"
        # el PARO del cliente entró de verdad al núcleo
        assert (resultado.get("estado_tras_paro") or {}).get("paro") is True, \
            resultado.get("estado_tras_paro")
        # y al cerrar, el servidor soltó al controlador
        for _ in range(50):
            if env.estado_srv.controlador is None:
                break
            await asyncio.sleep(0.05)
        assert env.estado_srv.controlador is None, "el rol no se liberó al cerrar"


@caso("LR02 el cliente detecta que es espectador y no manda poses")
async def lr02():
    async with EntornoLider() as env, aiohttp.ClientSession() as s:
        ws = await s.ws_connect(env.url, heartbeat=None)
        await ws.send_json({"type": "auth", "token": TOKEN})
        await ws.receive(timeout=3.0)          # bienvenida (controlador)

        resultado = {}
        def cliente():
            try:
                red = RedLider(env.url, TOKEN)
                resultado["rol"] = red.conectar()
                red.cerrar()
            except BaseException as e:
                resultado["error"] = f"{type(e).__name__}: {e}"
        hilo = threading.Thread(target=cliente)
        hilo.start()
        while hilo.is_alive():
            await asyncio.sleep(0.05)
        assert "error" not in resultado, resultado.get("error")
        assert resultado.get("rol") == "espectador", resultado
        await ws.close()


@caso("LR03 token malo: diagnóstico claro, sin cuelgue")
async def lr03():
    async with EntornoLider() as env:
        resultado = {}
        def cliente():
            try:
                RedLider(env.url, "token-equivocado").conectar()
                resultado["error"] = "no lanzó"
            except RuntimeError as e:
                resultado["msg"] = str(e)
            except BaseException as e:
                resultado["error"] = f"{type(e).__name__}: {e}"
        hilo = threading.Thread(target=cliente)
        hilo.start()
        while hilo.is_alive():
            await asyncio.sleep(0.05)
        assert "error" not in resultado, resultado.get("error")
        assert "rechazó" in resultado.get("msg", ""), resultado


@caso("LR04 conexión expulsada: viva=False y una reconexión recupera el control")
async def lr04():
    async with EntornoLider() as env:
        resultado = {}
        def cliente():
            try:
                red = RedLider(env.url, TOKEN)
                resultado["rol1"] = red.conectar()
                # esperar a que el servidor nos cierre (expulsión)
                fin = time.monotonic() + 5.0
                while red.viva and time.monotonic() < fin:
                    red.enviar_latido()
                    time.sleep(0.05)
                resultado["viva_tras_cierre"] = red.viva
                red.cerrar()
                red2 = RedLider(env.url, TOKEN)
                resultado["rol2"] = red2.conectar()
                red2.cerrar()
            except BaseException as e:
                resultado["error"] = f"{type(e).__name__}: {e}"
        hilo = threading.Thread(target=cliente)
        hilo.start()
        # dejar que conecte y luego CERRARLE el WS desde el servidor
        for _ in range(100):
            if env.estado_srv.controlador is not None:
                break
            await asyncio.sleep(0.02)
        await env.estado_srv.controlador.close()
        while hilo.is_alive():
            await asyncio.sleep(0.05)
        assert "error" not in resultado, resultado.get("error")
        assert resultado.get("viva_tras_cierre") is False, resultado
        assert resultado.get("rol2") == "controlador", resultado


# ---------------------------------------------------------------------------
# LC) config.txt del instalador (paso 4)
# ---------------------------------------------------------------------------

@caso("LC01 config.txt: BOM del Notepad, comentarios, claves raras y valores")
async def lc01():
    import lider_main
    ruta = os.path.join(SCRATCH, "config_prueba.txt")
    contenido = ("# comentario\n"
                 "url = ws://1.2.3.4:8765/ws\n"
                 "TOKEN=super-secreto\n"
                 "hz=25\n"
                 "clave_rara=x\n"
                 "puerto=\n"           # vacío: se ignora
                 "\n")
    # con BOM, como lo guarda el Notepad de Windows
    with open(ruta, "w", encoding="utf-8-sig") as f:
        f.write(contenido)
    try:
        cfg = lider_main.cargar_config_txt(ruta)
        assert cfg == {"url": "ws://1.2.3.4:8765/ws",
                       "token": "super-secreto", "hz": "25"}, cfg
        # línea sin '=' -> error claro con número de línea
        with open(ruta, "w", encoding="utf-8") as f:
            f.write("esto no es clave valor\n")
        try:
            lider_main.cargar_config_txt(ruta)
            assert False, "debía fallar"
        except ValueError as e:
            assert ":1:" in str(e), e
    finally:
        os.unlink(ruta)


@caso("LR05 panel→servidor full-stack: botón PARO al núcleo; láser a la fuente")
async def lr05():
    import stub_panel
    import panel as modulo_panel
    from lider_main import DestinoRed

    originales = {n: getattr(modulo_panel, n) for n in (
        "_importar_serial", "PANEL_ESPERA_POST_OPEN_S", "PANEL_ESPERA_PONG_S",
        "PANEL_PING_INTENTOS", "PANEL_TIMEOUT_LECTURA_S",
        "PANEL_SILENCIO_MAX_S", "PANEL_REFRESCO_S", "PANEL_REINTENTO_S")}
    modulo_panel._importar_serial = lambda: (stub_panel, "")
    modulo_panel.PANEL_ESPERA_POST_OPEN_S = 0.05
    modulo_panel.PANEL_ESPERA_PONG_S = 0.15
    modulo_panel.PANEL_PING_INTENTOS = 2
    modulo_panel.PANEL_TIMEOUT_LECTURA_S = 0.01
    modulo_panel.PANEL_SILENCIO_MAX_S = 5.0   # sin caídas espurias en el caso
    modulo_panel.PANEL_REFRESCO_S = 0.15
    modulo_panel.PANEL_REINTENTO_S = 0.1

    class HubMinimo:
        def set_laser(self, v):
            pass

        def set_paro(self, v):
            pass

        def set_app(self, **campos):
            pass

        def estado(self):
            return (True, False, "OK", "doble")

    hilo_panel = None
    try:
        async with EntornoLider(hub=HubMinimo()) as env:
            st = stub_state.state
            st["panel_puertos"] = {"COM9": True}

            resultado = {}

            def cliente():
                try:
                    destino = DestinoRed()
                    red = RedLider(env.url, TOKEN)
                    resultado["rol"] = red.conectar()
                    destino.fijar(red)
                    resultado["destino"] = destino
                    resultado["red"] = red
                    # mantener vivo mientras el async del test conduce
                    fin = time.monotonic() + 6.0
                    while time.monotonic() < fin and red.viva \
                            and not resultado.get("fin"):
                        red.enviar_latido()
                        time.sleep(0.05)
                    red.cerrar()
                    resultado["ok"] = True
                except BaseException as e:
                    resultado["error"] = f"{type(e).__name__}: {e}"

            hilo_ws = threading.Thread(target=cliente)
            hilo_ws.start()
            while "destino" not in resultado and hilo_ws.is_alive():
                await asyncio.sleep(0.02)
            assert resultado.get("rol") == "controlador", resultado

            hilo_panel = modulo_panel.HiloPanel("COM9", resultado["destino"])
            hilo_panel.start()
            fin = time.monotonic() + 3.0
            while time.monotonic() < fin and not hilo_panel.conectado():
                await asyncio.sleep(0.02)
            assert hilo_panel.conectado(), hilo_panel.detalle()

            # botón LÁSER del panel -> la intención llega a la FUENTE real
            st["panel_rx"].append("BTN LASER DOWN")
            fin = time.monotonic() + 2.0
            while time.monotonic() < fin and not env.fuente._laser_pedido:
                await asyncio.sleep(0.02)
            assert env.fuente._laser_pedido is True, \
                "el botón del panel no encendió la intención en el servidor"

            # botón PARO del panel -> el NÚCLEO real entra en paro
            st["panel_rx"].append("BTN PARO DOWN")
            fin = time.monotonic() + 2.0
            while time.monotonic() < fin and \
                    not (env.fuente.instantanea() or {}).get("paro"):
                await asyncio.sleep(0.02)
            assert (env.fuente.instantanea() or {}).get("paro") is True, \
                "el botón PARO del panel no paró el núcleo"
            # y el paro borró la intención del láser (Fase 1, invariante 15)
            assert env.fuente._laser_pedido is False

            resultado["fin"] = True
            while hilo_ws.is_alive():
                await asyncio.sleep(0.02)
            assert "error" not in resultado, resultado.get("error")
    finally:
        if hilo_panel is not None:
            hilo_panel.detener()
            hilo_panel.join(timeout=2)
        for n, v in originales.items():
            setattr(modulo_panel, n, v)


# ---------------------------------------------------------------------------

async def principal():
    for prueba in (ln01, ln02, ln03, lb01, lb02, lb03, lp01, lp02,
                   lr01, lr02, lr03, lr04, lc01, lr05):
        await prueba()
    print()
    print(f"{len(PASADAS)}/{len(PASADAS) + len(FALLAS)} casos PASS")
    if FALLAS:
        print("FALLIDOS:")
        for f in FALLAS:
            print("  -", f)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(principal()))
