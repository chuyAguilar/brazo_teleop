"""Pruebas de integración de la fase (a) del servidor WS, en Windows.

REALES: servidor aiohttp escuchando en 127.0.0.1, clientes WebSocket de
verdad, hilo de control corriendo nucleo.bucle_control sobre el robot stub
con física simulada. Solo el hardware es falso.

Cubre: auth (query y mensaje, token malo, timeout), control mueve el brazo,
WATCHDOG por timeout (congela SIN cortar torque), WATCHDOG por cierre
abrupto, un solo controlador + espectador (solo lectura, pero su PARO sí
funciona), paro/rearme por red, relevo de controlador, apagado limpio, y
los chequeos de arranque de main (token obligatorio, 0.0.0.0 prohibido).
"""

import asyncio
import contextlib
import io
import json
import os
import sys
import threading
import time
import traceback

SCRATCH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(SCRATCH, "stubs"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import aiohttp
from aiohttp import web

import stub_state
import puerto
import brazo as modulo_brazo
import nucleo
import servidor_ws
from fuente_ws import FuenteWebSocket
from nucleo import bucle_control

BYID = os.path.join(SCRATCH, "by-id")
os.makedirs(BYID, exist_ok=True)
ruta_placa = os.path.join(BYID, "usb-1a86_USB_Single_Serial_5AAF219006-if00")
if not os.path.exists(ruta_placa):
    open(ruta_placa, "w").close()

TOKEN = "token-de-prueba-largo"
HOST = "127.0.0.1"
PUERTO_BASE = 18990
_puerto_actual = [PUERTO_BASE]

FALLAS = []
PASADAS = []


class Entorno:
    """Servidor + hilo de control reales sobre el robot stub."""

    def __init__(self, watchdog_ms=250, hz=50.0, prepara=None):
        self.watchdog_ms = watchdog_ms
        self.hz = hz
        self.prepara = prepara
        _puerto_actual[0] += 1
        self.puerto = _puerto_actual[0]
        self.url = f"ws://{HOST}:{self.puerto}/ws"

    async def __aenter__(self):
        stub_state.reset()
        st = stub_state.state
        st["modo_fisica"] = True
        st["obs_limit"] = 10 ** 9
        if self.prepara:
            self.prepara(st)
        self.st = st

        self.brazo = modulo_brazo.BrazoFollower("puerto-falso")
        self.brazo.conectar()
        self.fuente = FuenteWebSocket(paso=1.0, watchdog_ms=self.watchdog_ms)
        self.app = servidor_ws.crear_app(self.fuente, TOKEN, self.watchdog_ms)
        self.estado_srv = self.app["estado"]

        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.sitio = web.TCPSite(self.runner, HOST, self.puerto)
        await self.sitio.start()

        self.excepciones = []
        self.terminado = threading.Event()

        def correr():
            try:
                bucle_control(self.brazo, self.fuente, hz=self.hz,
                              mostrar_display=False)
            except BaseException as e:
                self.excepciones.append(e)
            finally:
                self.terminado.set()

        self.hilo = threading.Thread(target=correr, name="control-test")
        self.hilo.start()
        # esperar a que el bucle haga el primer sondeo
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
            raise AssertionError(f"el bucle de control lanzó: {self.excepciones[0]!r}")
        return False

    def pos(self, motor):
        return self.st["fisica_pos"][motor]


async def conectar(sesion, env, query_token=None, auth_token=None):
    """Abre un WS y devuelve (ws, bienvenida_o_error)."""
    url = env.url + (f"?token={query_token}" if query_token is not None else "")
    ws = await sesion.ws_connect(url, heartbeat=None)
    if auth_token is not None:
        await ws.send_json({"type": "auth", "token": auth_token})
    try:
        msg = await ws.receive(timeout=3.0)
    except asyncio.TimeoutError:
        return ws, None
    if msg.type != aiohttp.WSMsgType.TEXT:
        return ws, None
    return ws, json.loads(msg.data)


async def latir(ws, veces, intervalo=0.05):
    for _ in range(veces):
        await ws.send_json({"type": "ping"})
        await asyncio.sleep(intervalo)


async def esperar_estado(ws, timeout=2.0, condicion=None):
    """Espera el próximo mensaje 'estado' (que cumpla la condición)."""
    fin = asyncio.get_event_loop().time() + timeout
    while True:
        restante = fin - asyncio.get_event_loop().time()
        if restante <= 0:
            return None
        try:
            msg = await ws.receive(timeout=restante)
        except asyncio.TimeoutError:
            return None
        if msg.type != aiohttp.WSMsgType.TEXT:
            return None
        datos = json.loads(msg.data)
        if datos.get("type") == "estado" and (condicion is None or condicion(datos)):
            return datos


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


# ---------------------------------------------------------------------------

@caso("W01 auth por query -> controlador con bienvenida completa")
async def w01():
    async with Entorno() as env, aiohttp.ClientSession() as s:
        ws, bienvenida = await conectar(s, env, query_token=TOKEN)
        assert bienvenida and bienvenida["type"] == "bienvenida", bienvenida
        assert bienvenida["rol"] == "controlador"
        assert bienvenida["motores"][0] == "shoulder_pan"
        assert bienvenida["limites"]["wrist_roll"] == [-95.0, 95.0]
        assert bienvenida["watchdog_ms"] == env.watchdog_ms
        estado = await esperar_estado(ws)
        assert estado and "posiciones" in estado and estado["paro"] is False
        await ws.close()


@caso("W02 token malo (query y mensaje) -> error y cierre")
async def w02():
    async with Entorno() as env, aiohttp.ClientSession() as s:
        ws, r = await conectar(s, env, query_token="incorrecto")
        assert r and r["type"] == "error" and "token" in r["msg"], r
        await ws.receive(timeout=2.0)  # cierre
        assert ws.closed
        ws2, r2 = await conectar(s, env, auth_token="tampoco-es")
        assert r2 and r2["type"] == "error", r2
        await ws2.receive(timeout=2.0)
        assert ws2.closed


@caso("W03 sin autenticarse a tiempo -> cierre")
async def w03():
    original = servidor_ws.AUTH_TIMEOUT_S
    servidor_ws.AUTH_TIMEOUT_S = 0.3
    try:
        async with Entorno() as env, aiohttp.ClientSession() as s:
            ws = await s.ws_connect(env.url, heartbeat=None)
            msg = await ws.receive(timeout=2.0)
            assert msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED,
                                aiohttp.WSMsgType.CLOSING), msg.type
    finally:
        servidor_ws.AUTH_TIMEOUT_S = original


@caso("W04 control activo mueve el brazo; soltarlo lo detiene")
async def w04():
    async with Entorno() as env, aiohttp.ClientSession() as s:
        ws, _ = await conectar(s, env, query_token=TOKEN)
        p0 = env.pos("wrist_flex")
        await ws.send_json({"type": "control", "motor": "wrist_flex",
                            "dir": 1, "active": True})
        await latir(ws, 12)  # ~0.6 s moviéndose con heartbeat vivo
        p1 = env.pos("wrist_flex")
        assert p1 > p0 + 3.0, f"no se movió: {p0} -> {p1}"
        await ws.send_json({"type": "control", "motor": "wrist_flex",
                            "dir": 1, "active": False})
        await latir(ws, 6)
        p2 = env.pos("wrist_flex")
        await latir(ws, 6)
        p3 = env.pos("wrist_flex")
        assert abs(p3 - p2) < 0.5, f"siguió moviéndose tras soltar: {p2} -> {p3}"
        await ws.close()


@caso("W05 WATCHDOG por timeout: congela SIN cortar torque y sin paro")
async def w05():
    async with Entorno(watchdog_ms=250) as env, aiohttp.ClientSession() as s:
        ws, _ = await conectar(s, env, query_token=TOKEN)
        await ws.send_json({"type": "control", "motor": "elbow_flex",
                            "dir": 1, "active": True})
        await latir(ws, 8)
        assert env.pos("elbow_flex") > 2.0, "no arrancó el movimiento"
        # Dejar de latir con el socket ABIERTO (el caso `congelar`)
        await asyncio.sleep(0.6)  # > watchdog de 250 ms
        p1 = env.pos("elbow_flex")
        await asyncio.sleep(0.5)
        p2 = env.pos("elbow_flex")
        assert abs(p2 - p1) < 1e-9, f"el watchdog no congeló: {p1} -> {p2}"
        assert env.st["torque_off"] is False, "¡el watchdog cortó el torque!"
        estado = await esperar_estado(ws)
        assert estado and estado["paro"] is False, "el watchdog disparó un paro"
        # Reanudar latidos y verificar que el control se recupera
        await ws.send_json({"type": "control", "motor": "elbow_flex",
                            "dir": 1, "active": True})
        await latir(ws, 8)
        assert env.pos("elbow_flex") > p2 + 1.0, "no se recuperó tras el watchdog"
        await ws.close()


@caso("W06 WATCHDOG por cierre abrupto: suelta controles de inmediato")
async def w06():
    async with Entorno() as env, aiohttp.ClientSession() as s:
        ws, _ = await conectar(s, env, query_token=TOKEN)
        await ws.send_json({"type": "control", "motor": "shoulder_pan",
                            "dir": 1, "active": True})
        await latir(ws, 8)
        assert env.pos("shoulder_pan") > 2.0
        await ws.close()  # cierre sin soltar el control
        await asyncio.sleep(0.3)
        p1 = env.pos("shoulder_pan")
        await asyncio.sleep(0.4)
        p2 = env.pos("shoulder_pan")
        assert abs(p2 - p1) < 1e-9, f"siguió tras el cierre: {p1} -> {p2}"
        assert env.st["torque_off"] is False
        # El puesto de controlador quedó libre: un cliente nuevo lo toma
        ws2, b2 = await conectar(s, env, query_token=TOKEN)
        assert b2["rol"] == "controlador", b2
        await ws2.close()


@caso("W07 espectador: solo lectura, pero su PARO sí funciona")
async def w07():
    async with Entorno() as env, aiohttp.ClientSession() as s:
        ws1, b1 = await conectar(s, env, query_token=TOKEN)
        ws2, b2 = await conectar(s, env, auth_token=TOKEN)
        assert b1["rol"] == "controlador" and b2["rol"] == "espectador"
        # El espectador no puede mover
        p0 = env.pos("gripper")
        await ws2.send_json({"type": "control", "motor": "gripper",
                             "dir": 1, "active": True})
        respuesta = None
        for _ in range(20):
            msg = await ws2.receive(timeout=1.0)
            datos = json.loads(msg.data)
            if datos.get("type") == "error":
                respuesta = datos
                break
        assert respuesta and "solo lectura" in respuesta["msg"], respuesta
        await latir(ws1, 6)
        assert abs(env.pos("gripper") - p0) < 1e-9, "¡el espectador movió el brazo!"
        # Pero su PARO sí corta el torque (paro de emergencia)
        await ws2.send_json({"type": "paro"})
        for _ in range(30):
            if env.st["torque_off"]:
                break
            await asyncio.sleep(0.05)
        assert env.st["torque_off"] is True, "el paro del espectador no funcionó"
        # El rearme del espectador NO funciona; el del controlador sí
        await ws2.send_json({"type": "rearmar"})
        await asyncio.sleep(0.3)
        assert env.st["torque_off"] is True, "¡el espectador rearmó!"
        await ws1.send_json({"type": "rearmar"})
        for _ in range(30):
            if not env.st["torque_off"]:
                break
            await asyncio.sleep(0.05)
        assert env.st["torque_off"] is False, "el controlador no pudo rearmar"
        await ws1.close()
        await ws2.close()


@caso("W08 paro y rearme del controlador por red")
async def w08():
    async with Entorno() as env, aiohttp.ClientSession() as s:
        ws, _ = await conectar(s, env, query_token=TOKEN)
        await ws.send_json({"type": "control", "motor": "wrist_roll",
                            "dir": 1, "active": True})
        await latir(ws, 6)
        assert env.pos("wrist_roll") > 1.0
        await ws.send_json({"type": "paro"})
        estado = await esperar_estado(ws, condicion=lambda e: e["paro"])
        assert estado, "el estado nunca reflejó el paro"
        assert env.st["torque_off"] is True
        p1 = env.pos("wrist_roll")
        await latir(ws, 6)  # con paro, los controles no mueven
        assert abs(env.pos("wrist_roll") - p1) < 1e-9
        await ws.send_json({"type": "rearmar"})
        estado = await esperar_estado(ws, condicion=lambda e: not e["paro"])
        assert estado, "no se reflejó el rearme"
        assert env.st["torque_off"] is False
        await ws.close()


@caso("W09 paso: se fija con clamp y se publica en estado")
async def w09():
    async with Entorno() as env, aiohttp.ClientSession() as s:
        ws, _ = await conectar(s, env, query_token=TOKEN)
        await ws.send_json({"type": "paso", "valor": 99})
        estado = await esperar_estado(ws, condicion=lambda e: e["paso"] == 2.0)
        assert estado, "el paso no se clampeó a 2.0"
        await ws.send_json({"type": "paso", "valor": 0.5})
        estado = await esperar_estado(ws, condicion=lambda e: e["paso"] == 0.5)
        assert estado
        await ws.close()


@caso("W10 main sin token / token corto / 0.0.0.0 -> no arranca")
async def w10():
    entorno_previo = os.environ.pop("BRAZO_TOKEN", None)
    argv_previo = sys.argv
    try:
        sys.argv = ["servidor_ws.py"]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = servidor_ws.main()
        assert rc == 1 and "NO arranca" in buf.getvalue()
        os.environ["BRAZO_TOKEN"] = "corto"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = servidor_ws.main()
        assert rc == 1 and "demasiado corto" in buf.getvalue()
        os.environ["BRAZO_TOKEN"] = TOKEN
        for host_malo in ("0.0.0.0", "::", "0", "*", ""):
            sys.argv = ["servidor_ws.py", "--host", host_malo]
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    servidor_ws.main()
                assert False, f"aceptó --host {host_malo!r}"
            except SystemExit as e:
                assert e.code == 2, f"--host {host_malo!r}: código {e.code}"
    finally:
        sys.argv = argv_previo
        if entorno_previo is not None:
            os.environ["BRAZO_TOKEN"] = entorno_previo
        else:
            os.environ.pop("BRAZO_TOKEN", None)


@caso("W11 relevo: cae el controlador, el siguiente cliente controla")
async def w11():
    async with Entorno() as env, aiohttp.ClientSession() as s:
        ws1, b1 = await conectar(s, env, query_token=TOKEN)
        ws2, b2 = await conectar(s, env, query_token=TOKEN)
        assert b1["rol"] == "controlador" and b2["rol"] == "espectador"
        await ws1.close()
        await asyncio.sleep(0.2)
        # ws2 sigue siendo espectador (sin promoción automática)…
        ws3, b3 = await conectar(s, env, query_token=TOKEN)
        # …y el nuevo cliente toma el control
        assert b3["rol"] == "controlador", b3
        await ws2.close()
        await ws3.close()


@caso("W12 tipos estrictos: active string o dir booleano se rechazan sin mover")
async def w12():
    async with Entorno() as env, aiohttp.ClientSession() as s:
        ws, _ = await conectar(s, env, query_token=TOKEN)
        p0 = env.pos("elbow_flex")
        # active como string "false" (truthy): NO debe activar el control
        await ws.send_json({"type": "control", "motor": "elbow_flex",
                            "dir": 1, "active": "false"})
        # dir booleano true: NO debe interpretarse como +1
        await ws.send_json({"type": "control", "motor": "wrist_flex",
                            "dir": True, "active": True})
        errores = 0
        for _ in range(30):
            msg = await ws.receive(timeout=1.0)
            datos = json.loads(msg.data)
            if datos.get("type") == "error":
                errores += 1
                if errores == 2:
                    break
        assert errores == 2, f"solo llegaron {errores} errores de validación"
        await latir(ws, 8)
        assert abs(env.pos("elbow_flex") - p0) < 1e-9, "active:'false' movió el brazo"
        assert abs(env.pos("wrist_flex")) < 1e-9, "dir:true movió el brazo"
        await ws.close()


@caso("W13 congelado repliega el objetivo: sin recorrido residual al liberar obstáculo")
async def w13():
    def prepara(st):
        st["atascados"].add("shoulder_lift")  # obstrucción: el motor no sigue
    async with Entorno(watchdog_ms=250, prepara=prepara) as env, \
            aiohttp.ClientSession() as s:
        ws, _ = await conectar(s, env, query_token=TOKEN)
        await ws.send_json({"type": "control", "motor": "shoulder_lift",
                            "dir": 1, "active": True})
        await latir(ws, 10)  # el objetivo se adelanta hasta la correa (~12)
        goal_adelantado = env.st["fisica_goal"].get("shoulder_lift", 0.0)
        assert goal_adelantado > 5.0, f"el objetivo no se adelantó: {goal_adelantado}"
        # Se corta el heartbeat -> watchdog -> el objetivo debe replegarse
        await asyncio.sleep(0.9)
        goal_replegado = env.st["fisica_goal"].get("shoulder_lift")
        pos_real = env.pos("shoulder_lift")
        assert abs(goal_replegado - pos_real) < 0.01, \
            f"quedó residuo: goal={goal_replegado}, pos={pos_real}"
        # Al retirar la obstrucción, el brazo NO debe moverse
        env.st["atascados"].clear()
        await asyncio.sleep(0.4)
        assert abs(env.pos("shoulder_lift") - pos_real) < 0.01, \
            "el brazo recorrió el residuo sin controlador"
        assert env.st["torque_off"] is False
        await ws.close()


@caso("W14 paro simultáneo con el apagado se atiende antes de salir")
async def w14():
    from nucleo import EstadoBrazo
    fuente = FuenteWebSocket(paso=1.0, watchdog_ms=500)
    fuente.controlador_conectado()
    fuente.pedir_paro()
    fuente.pedir_salir()
    estado = EstadoBrazo(posiciones={"gripper": 50.0},
                         objetivo={"gripper": 50.0}, paro=False)
    cmd = fuente.sondear(estado)
    assert cmd.paro is True, "el paro se perdió frente al salir"
    assert cmd.salir is True


@caso("W15 espectador con controlador caído recibe el mensaje de reconectar")
async def w15():
    async with Entorno() as env, aiohttp.ClientSession() as s:
        ws1, b1 = await conectar(s, env, query_token=TOKEN)
        ws2, b2 = await conectar(s, env, query_token=TOKEN)
        assert b1["rol"] == "controlador" and b2["rol"] == "espectador"
        await ws1.close()
        await asyncio.sleep(0.2)
        await ws2.send_json({"type": "control", "motor": "gripper",
                             "dir": 1, "active": True})
        respuesta = None
        for _ in range(30):
            msg = await ws2.receive(timeout=1.0)
            datos = json.loads(msg.data)
            if datos.get("type") == "error":
                respuesta = datos
                break
        assert respuesta and "reconecta" in respuesta["msg"], respuesta
        await ws2.close()


@caso("W16 auth redundante tras token por query no produce error")
async def w16():
    async with Entorno() as env, aiohttp.ClientSession() as s:
        ws, bienvenida = await conectar(s, env, query_token=TOKEN)
        assert bienvenida["type"] == "bienvenida"
        await ws.send_json({"type": "auth", "token": TOKEN})  # redundante
        # No debe llegar ningún error, solo estados
        for _ in range(5):
            msg = await ws.receive(timeout=1.0)
            datos = json.loads(msg.data)
            assert datos.get("type") != "error", f"error espurio: {datos}"
        await ws.close()


async def principal():
    for prueba in (w01, w02, w03, w04, w05, w06, w07, w08, w09, w10, w11,
                   w12, w13, w14, w15, w16):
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
    puerto.RUTA_BY_ID = BYID
    sys.exit(asyncio.run(principal()))
