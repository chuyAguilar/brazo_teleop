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
from nucleo import EstadoBrazo, bucle_control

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

    def __init__(self, watchdog_ms=250, hz=50.0, prepara=None, hub=None):
        self.watchdog_ms = watchdog_ms
        self.hz = hz
        self.prepara = prepara
        self.hub = hub                     # HubFalso o HiloEsp32 (opcional)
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
        self.app = servidor_ws.crear_app(self.fuente, TOKEN, self.watchdog_ms,
                                         hub=self.hub)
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
                              mostrar_display=False, hub=self.hub)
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


# ---------------------------------------------------------------------------
# L) láser (Fase 1, paso 3): la INTENCIÓN vive en FuenteWebSocket con las
#    mismas limpiezas hombre-muerto que _activos
# ---------------------------------------------------------------------------

ESTADO_NEUTRO = EstadoBrazo(posiciones={}, objetivo={}, paro=False)


def fuente_viva(watchdog_ms=200):
    f = FuenteWebSocket(paso=1.0, watchdog_ms=watchdog_ms)
    f.controlador_conectado()
    return f


@caso("L01 intención sostenida: laser=True mientras viva; se apaga con la orden OFF")
async def l01():
    f = fuente_viva()
    f.set_laser_pedido(True)
    for _ in range(3):
        f.latido()
        assert f.sondear(ESTADO_NEUTRO).laser is True, "debía sostenerse"
    f.set_laser_pedido(False)
    assert f.sondear(ESTADO_NEUTRO).laser is False, "la orden OFF debía apagar"


@caso("L02 CRÍTICO paro→rearme NO re-enciende: hace falta orden fresca")
async def l02():
    f = fuente_viva()
    f.set_laser_pedido(True)
    assert f.sondear(ESTADO_NEUTRO).laser is True
    f.pedir_paro()
    cmd = f.sondear(ESTADO_NEUTRO)
    assert cmd.paro is True and cmd.laser is False, \
        f"el tick del paro debía ir sin láser: paro={cmd.paro} laser={cmd.laser}"
    f.pedir_rearmar()
    f.latido()
    cmd = f.sondear(ESTADO_NEUTRO)
    assert cmd.rearmar is True and cmd.laser is False, \
        "el rearme NO debe traer el láser de vuelta sin orden fresca"
    for _ in range(3):
        f.latido()
        assert f.sondear(ESTADO_NEUTRO).laser is False, \
            "el láser revivió solo tras el rearme"
    f.set_laser_pedido(True)  # orden FRESCA del operador
    assert f.sondear(ESTADO_NEUTRO).laser is True, "la orden fresca debía valer"


@caso("L03 watchdog limpia la intención: la recuperación no re-enciende")
async def l03():
    f = fuente_viva(watchdog_ms=120)
    f.set_laser_pedido(True)
    assert f.sondear(ESTADO_NEUTRO).laser is True
    time.sleep(0.2)  # > watchdog: controlador mudo
    assert f.sondear(ESTADO_NEUTRO).laser is False, "congelado ⇒ láser fuera"
    f.latido()  # el controlador vuelve a latir
    assert f.sondear(ESTADO_NEUTRO).laser is False, \
        "la intención no debe sobrevivir al congelado"


@caso("L04 desconexión limpia; un controlador nuevo no hereda la intención")
async def l04():
    # OJO: sin sondear() entre medias — un sondeo no-vivo limpia
    # incondicionalmente y ENMASCARARÍA los borrados propios de
    # controlador_desconectado()/conectado() (hallazgo de la revisión:
    # así el relevo dentro de una misma ventana de tick queda cubierto).
    f = fuente_viva()
    f.set_laser_pedido(True)
    assert f.sondear(ESTADO_NEUTRO).laser is True
    f.controlador_desconectado()  # cubre también la pérdida del rol
    assert f._laser_pedido is False, \
        "controlador_desconectado() debía borrar la intención ÉL MISMO"
    # relevo instantáneo (sin ningún sondeo intermedio): no se hereda
    f.set_laser_pedido(True)  # basura latcheada entre desconexión y relevo
    f.controlador_conectado()
    assert f._laser_pedido is False, \
        "controlador_conectado() debía borrar la intención ÉL MISMO"
    f.latido()
    assert f.sondear(ESTADO_NEUTRO).laser is False, \
        "el controlador nuevo heredó una intención ajena"


@caso("L05 soltar_todo suelta también el láser")
async def l05():
    f = fuente_viva()
    f.set_laser_pedido(True)
    assert f.sondear(ESTADO_NEUTRO).laser is True
    f.soltar_todo()
    assert f.sondear(ESTADO_NEUTRO).laser is False


@caso("L06 set_laser_pedido refresca el watchdog (cuenta como actividad)")
async def l06():
    f = fuente_viva(watchdog_ms=150)
    # 0.4 s en total SIN pings: solo el mando del láser mantiene vivo
    for _ in range(5):
        f.set_laser_pedido(True)
        time.sleep(0.08)
        cmd = f.sondear(ESTADO_NEUTRO)
        assert cmd.laser is True, \
            "set_laser_pedido debía refrescar _ultimo_mensaje como los demás mandos"


@caso("L08 coerción a bool; sin controlador jamás se emite (y se borra)")
async def l08():
    f = fuente_viva()
    f.set_laser_pedido("ON")  # basura truthy
    assert f.sondear(ESTADO_NEUTRO).laser is True
    f.set_laser_pedido(0)     # basura falsy
    assert f.sondear(ESTADO_NEUTRO).laser is False
    # sin controlador: aunque algo colara la intención, no se emite y se borra
    f2 = FuenteWebSocket(paso=1.0, watchdog_ms=200)
    f2.set_laser_pedido(True)
    assert f2.sondear(ESTADO_NEUTRO).laser is False, "emitió sin controlador"
    # pin directo (sin sondear de por medio, que limpiaría y enmascararía):
    f3 = FuenteWebSocket(paso=1.0, watchdog_ms=200)
    f3.set_laser_pedido(True)
    f3.controlador_conectado()
    assert f3._laser_pedido is False, \
        "controlador_conectado() debía borrar la intención pre-conexión ÉL MISMO"
    f3.latido()
    assert f3.sondear(ESTADO_NEUTRO).laser is False, \
        "la intención pre-conexión debía estar borrada"


@caso("L09 carrera: láser-ON en vuelo que cruza un paro ajeno NO enciende al rearmar")
async def l09():
    # Un espectador puede pedir paro por OTRA conexión: el ON del controlador
    # que ya estaba en vuelo llega DESPUÉS de pedir_paro() y re-latchea la
    # intención. El borrado de pedir_rearmar() garantiza que solo enciende
    # una orden POSTERIOR al rearme (láser y rearme van por la misma conexión
    # del controlador: el orden TCP impide que un ON pre-paro la adelante).
    f = fuente_viva()
    f.set_laser_pedido(True)
    assert f.sondear(ESTADO_NEUTRO).laser is True
    f.pedir_paro()                # paro de un espectador (otra conexión)
    f.set_laser_pedido(True)      # el ON en vuelo aterriza tras el paro
    cmd = f.sondear(ESTADO_NEUTRO)
    assert cmd.paro is True       # (este tick el núcleo apaga por el AND)
    f.pedir_rearmar()             # el operador rearma minutos después
    f.latido()
    cmd = f.sondear(ESTADO_NEUTRO)
    assert cmd.rearmar is True and cmd.laser is False, \
        "el ON latcheado durante el paro encendió el láser al rearmar"
    for _ in range(3):
        f.latido()
        assert f.sondear(ESTADO_NEUTRO).laser is False, \
            "el láser revivió tras el rearme por la orden en vuelo"
    f.set_laser_pedido(True)      # orden POSTERIOR al rearme: esta sí
    assert f.sondear(ESTADO_NEUTRO).laser is True


class HubFalso:
    """Doble mínimo del HiloEsp32: registra cada set_laser en orden y sirve
    telemetría configurable para el broadcast del servidor."""

    def __init__(self):
        self.llamadas = []
        self.paros = []          # set_paro (LED de paro, hub v2)
        self.app = {}            # set_app (OLED del hub)
        # (conectado, laser_confirmado, watchdog_esp32, detalle)
        self.telemetria = (True, False, "OK", "hub falso de prueba")

    def set_laser(self, encendido):
        self.llamadas.append(encendido)

    def set_paro(self, activo):
        self.paros.append(activo)

    def set_app(self, **campos):
        self.app.update(campos)

    def estado(self):
        return self.telemetria


class ControlConHub:
    """FuenteWebSocket + bucle_control real (stub brazo) + HubFalso, SIN
    servidor: la cadena fuente→núcleo→hub completa (el cableado del
    servidor es el paso 4)."""

    def __init__(self, watchdog_ms=400, hz=50.0):
        stub_state.reset()
        st = stub_state.state
        st["modo_fisica"] = True
        st["obs_limit"] = 10 ** 9
        self.brazo = modulo_brazo.BrazoFollower("puerto-falso")
        self.brazo.conectar()
        self.fuente = FuenteWebSocket(paso=1.0, watchdog_ms=watchdog_ms)
        self.hub = HubFalso()
        self.excepciones = []

        def correr():
            try:
                bucle_control(self.brazo, self.fuente, hz=hz,
                              mostrar_display=False, hub=self.hub)
            except BaseException as e:
                self.excepciones.append(e)

        self.hilo = threading.Thread(target=correr, name="control-laser-test")
        self.hilo.start()

    def cerrar(self):
        self.fuente.pedir_salir()
        self.hilo.join(timeout=5.0)
        if self.hilo.is_alive():
            raise AssertionError("el hilo de control no terminó")
        if self.excepciones:
            raise AssertionError(f"el bucle lanzó: {self.excepciones[0]!r}")


async def esperar_laser(ctl, valor, timeout=2.0):
    """Espera a que la ÚLTIMA llamada al hub sea `valor`, latiendo mientras."""
    fin = time.monotonic() + timeout
    while time.monotonic() < fin:
        ctl.fuente.latido()
        if ctl.hub.llamadas and ctl.hub.llamadas[-1] is valor:
            return True
        await asyncio.sleep(0.02)
    return False


async def latir_durante(ctl, segundos):
    fin = time.monotonic() + segundos
    while time.monotonic() < fin:
        ctl.fuente.latido()
        await asyncio.sleep(0.02)


@caso("L07 cadena fuente→núcleo→hub: paro apaga, rearme no revive, salir OFF")
async def l07():
    ctl = ControlConHub()
    try:
        f = ctl.fuente
        f.controlador_conectado()
        f.set_laser_pedido(True)
        assert await esperar_laser(ctl, True), "el hub nunca recibió ON"

        f.pedir_paro()
        assert await esperar_laser(ctl, False), "el paro no llegó como OFF al hub"
        # el núcleo quedó en paro de verdad (instantanea() refleja el estado
        # entregado al INICIO de cada sondeo: dar margen de un tick)
        fin = time.monotonic() + 2.0
        while time.monotonic() < fin and not (f.instantanea() or {}).get("paro"):
            f.latido()
            await asyncio.sleep(0.02)
        assert (f.instantanea() or {}).get("paro") is True, "el núcleo no está en paro"

        f.pedir_rearmar()
        fin = time.monotonic() + 2.0
        while time.monotonic() < fin and (f.instantanea() or {}).get("paro"):
            f.latido()
            await asyncio.sleep(0.02)
        assert (f.instantanea() or {}).get("paro") is False, "no rearmó"

        # ~0.4 s latiendo tras el rearme: el hub NO debe ver ni un solo True
        marca = len(ctl.hub.llamadas)
        await latir_durante(ctl, 0.4)
        nuevas = ctl.hub.llamadas[marca:]
        assert nuevas and True not in nuevas, \
            f"el láser revivió tras el rearme sin orden fresca: {nuevas[:10]}"

        f.set_laser_pedido(True)  # orden fresca del operador
        assert await esperar_laser(ctl, True), "la orden fresca no encendió"
    finally:
        ctl.cerrar()
    assert ctl.hub.llamadas[-1] is False, \
        f"salir debía dejar OFF como última palabra: {ctl.hub.llamadas[-5:]}"


# ---------------------------------------------------------------------------
# S) láser (Fase 1, paso 4): el SERVIDOR cableado — mensaje "laser", roles,
#    telemetría en el broadcast y cadena completa hasta el serial simulado
# ---------------------------------------------------------------------------

async def esperar_cond(ws, cond, timeout=3.0):
    """Espera `cond()` manteniendo vivo al controlador (pings por el WS)."""
    fin = time.monotonic() + timeout
    while time.monotonic() < fin:
        await ws.send_json({"type": "ping"})
        if cond():
            return True
        await asyncio.sleep(0.05)
    return False


async def drenar_hasta(ws, condicion, timeout=3.0):
    """Lee mensajes del WS hasta uno que cumpla la condición (o timeout)."""
    fin = time.monotonic() + timeout
    while time.monotonic() < fin:
        restante = fin - time.monotonic()
        try:
            msg = await ws.receive(timeout=max(0.05, restante))
        except asyncio.TimeoutError:
            return None
        if msg.type != aiohttp.WSMsgType.TEXT:
            return None
        datos = json.loads(msg.data)
        if condicion(datos):
            return datos
    return None


@caso("S01 un espectador NO puede encender el láser (solo lectura); su PARO sí vale")
async def s01():
    hub = HubFalso()
    async with Entorno(hub=hub) as env, aiohttp.ClientSession() as s:
        ws_ctrl, b1 = await conectar(s, env, query_token=TOKEN)
        assert b1["rol"] == "controlador"
        ws_esp, b2 = await conectar(s, env, query_token=TOKEN)
        assert b2["rol"] == "espectador"
        await ws_esp.send_json({"type": "laser", "active": True})
        err = await drenar_hasta(ws_esp, lambda d: d.get("type") == "error")
        assert err and "solo lectura" in err["msg"], err
        # el hub jamás vio un True (el bucle reafirma False constantemente)
        await latir(ws_ctrl, 4)
        assert True not in hub.llamadas, "el espectador encendió el láser"
        await ws_ctrl.close()
        await ws_esp.close()


@caso("S02 validación estricta del mensaje laser: solo bool JSON llega al hub")
async def s02():
    hub = HubFalso()
    async with Entorno(hub=hub) as env, aiohttp.ClientSession() as s:
        ws, _ = await conectar(s, env, query_token=TOKEN)
        for basura in ("true", 1, None, "ON"):
            await ws.send_json({"type": "laser", "active": basura})
            err = await drenar_hasta(ws, lambda d: d.get("type") == "error")
            assert err and "booleano" in err["msg"], (basura, err)
        # Dar varios TICKS del bucle antes de mirar el hub: si el handler
        # mandara el error PERO latcheara igual la intención, el True solo
        # aparecería en el tick siguiente (assert inmediato = falso verde).
        await latir(ws, 5)
        assert True not in hub.llamadas, "una basura truthy encendió el láser"
        await ws.send_json({"type": "laser", "active": True})
        assert await esperar_cond(ws, lambda: True in hub.llamadas), \
            "el bool legítimo nunca llegó al hub"
        await ws.send_json({"type": "laser", "active": False})
        assert await esperar_cond(
            ws, lambda: hub.llamadas and hub.llamadas[-1] is False), \
            "el OFF legítimo no llegó"
        await ws.close()


@caso("S03 sin hub: el mensaje laser responde 'deshabilitado' y nada explota")
async def s03():
    async with Entorno() as env, aiohttp.ClientSession() as s:  # hub=None
        ws, bienvenida = await conectar(s, env, query_token=TOKEN)
        assert bienvenida["laser_disponible"] is False
        await ws.send_json({"type": "laser", "active": True})
        err = await drenar_hasta(ws, lambda d: d.get("type") == "error")
        assert err and "deshabilitado" in err["msg"], err
        estado = await esperar_estado(ws)
        assert estado and estado.get("laser") is None, estado.get("laser")
        await ws.close()


@caso("S04 telemetría: el broadcast trae el estado REAL del hub (no la intención)")
async def s04():
    hub = HubFalso()
    hub.telemetria = (True, True, "OK", "láser confirmado ON")
    async with Entorno(hub=hub) as env, aiohttp.ClientSession() as s:
        ws, bienvenida = await conectar(s, env, query_token=TOKEN)
        assert bienvenida["laser_disponible"] is True
        estado = await esperar_estado(ws, condicion=lambda d: d.get("laser"))
        assert estado, "el broadcast nunca trajo laser"
        laser = estado["laser"]
        assert laser == {"conectado": True, "encendido": True,
                         "watchdog": "OK", "detalle": "láser confirmado ON"}, laser
        # el hub se cae -> la telemetría lo refleja tal cual
        hub.telemetria = (False, False, None, "sin respuesta del ESP32")
        estado = await esperar_estado(
            ws, condicion=lambda d: d.get("laser", {}).get("conectado") is False)
        assert estado and estado["laser"]["encendido"] is False
        await ws.close()


@caso("S05 E2E por sockets: paro de espectador apaga; el rearme NO re-enciende")
async def s05():
    hub = HubFalso()
    async with Entorno(hub=hub) as env, aiohttp.ClientSession() as s:
        ws, _ = await conectar(s, env, query_token=TOKEN)
        ws_esp, _ = await conectar(s, env, query_token=TOKEN)

        await ws.send_json({"type": "laser", "active": True})
        assert await esperar_cond(ws, lambda: hub.llamadas
                                  and hub.llamadas[-1] is True), "no encendió"

        await ws_esp.send_json({"type": "paro"})  # espectador, OTRA conexión
        assert await esperar_cond(ws, lambda: hub.llamadas
                                  and hub.llamadas[-1] is False), \
            "el paro del espectador no apagó el láser"
        assert await esperar_cond(
            ws, lambda: (env.fuente.instantanea() or {}).get("paro") is True), \
            "el núcleo no entró en paro"

        # ORDEN EN VUELO: un láser-ON del controlador que cruza el paro ajeno
        # (el handler lo acepta; el núcleo lo mantiene apagado por el AND).
        # Sin el borrado de pedir_rearmar(), esta intención latcheada
        # encendería el láser al rearmar — este envío es lo que hace que el
        # bloque post-rearme de abajo pruebe DE VERDAD ese borrado.
        await ws.send_json({"type": "laser", "active": True})
        await latir(ws, 4)
        assert hub.llamadas[-1] is False, \
            "el AND del núcleo debía mantener el láser apagado durante el paro"

        await ws.send_json({"type": "rearmar"})
        assert await esperar_cond(
            ws, lambda: (env.fuente.instantanea() or {}).get("paro") is False), \
            "no rearmó"
        marca = len(hub.llamadas)
        fin = time.monotonic() + 0.4
        while time.monotonic() < fin:   # latir sin pedir láser
            await ws.send_json({"type": "ping"})
            await asyncio.sleep(0.03)
        nuevas = hub.llamadas[marca:]
        assert nuevas and True not in nuevas, \
            f"el láser revivió tras el rearme sin orden fresca: {nuevas[:8]}"

        await ws.send_json({"type": "laser", "active": True})  # orden fresca
        assert await esperar_cond(ws, lambda: hub.llamadas
                                  and hub.llamadas[-1] is True), \
            "la orden fresca posterior al rearme no encendió"
        await ws.close()
        await ws_esp.close()
    assert hub.llamadas[-1] is False, "salir debía dejar OFF como última palabra"


@caso("S06 cadena COMPLETA hasta el cable: clic en WS → 'LASER 1 ON' en el serial")
async def s06():
    import esp32_hub
    import stub_serial

    DEV_WS = os.path.join(SCRATCH, "fake-dev-esp-ws")
    BYID_WS = os.path.join(SCRATCH, "fake-byid-esp-ws")  # vacío: barrido ttyUSB
    os.makedirs(DEV_WS, exist_ok=True)
    os.makedirs(BYID_WS, exist_ok=True)
    ruta_usb = os.path.join(DEV_WS, "ttyUSB0")
    if not os.path.exists(ruta_usb):
        open(ruta_usb, "w").close()

    originales = {n: getattr(esp32_hub, n) for n in (
        "RUTA_BY_ID", "RUTA_DEV", "_importar_serial", "ESP32_ESPERA_POST_OPEN_S",
        "ESP32_ESPERA_PONG_S", "ESP32_PING_INTENTOS", "ESP32_REINTENTO_S",
        "ESP32_HEARTBEAT_HZ", "ESP32_STATUS_CADA_S", "ESP32_TIMEOUT_LECTURA_S")}
    esp32_hub.RUTA_BY_ID = BYID_WS
    esp32_hub.RUTA_DEV = DEV_WS
    esp32_hub._importar_serial = lambda: (stub_serial, "")
    esp32_hub.ESP32_ESPERA_POST_OPEN_S = 0.15
    esp32_hub.ESP32_ESPERA_PONG_S = 0.12
    esp32_hub.ESP32_PING_INTENTOS = 2
    esp32_hub.ESP32_REINTENTO_S = 0.15
    esp32_hub.ESP32_HEARTBEAT_HZ = 10.0
    esp32_hub.ESP32_STATUS_CADA_S = 0.2
    esp32_hub.ESP32_TIMEOUT_LECTURA_S = 0.05

    hub = esp32_hub.HiloEsp32()
    try:
        def prepara(st):
            st["esp_puertos"][ruta_usb] = {"responde": True}

        async with Entorno(hub=hub, prepara=prepara) as env, \
                aiohttp.ClientSession() as s:
            hub.start()  # tras el reset() del Entorno, con el puerto ya creado
            st = env.st
            ws, _ = await conectar(s, env, query_token=TOKEN)
            assert await esperar_cond(ws, lambda: hub.estado()[0], timeout=5.0), \
                f"el hub no conectó con el ESP32 simulado: {hub.estado()[3]}"

            def escribio(texto):
                return any(texto in x for (_, _, x) in st["esp_escrituras"])

            await ws.send_json({"type": "laser", "active": True})
            assert await esperar_cond(ws, lambda: escribio("LASER 1 ON")), \
                "el clic del navegador nunca llegó como 'LASER 1 ON' al serial"
            # Telemetría real de vuelta (el STATUS del firmware confirma ON).
            # OJO: se espera LATIENDO — con esperar_estado a secas vencería el
            # watchdog (250 ms) y el láser se apagaría solo en pleno test,
            # dejando vacuo el bloque del OFF de más abajo.
            ultimo = {}

            async def leer_estado():
                msg = await ws.receive(timeout=0.15)
                if msg.type == aiohttp.WSMsgType.TEXT:
                    d = json.loads(msg.data)
                    if d.get("type") == "estado":
                        ultimo.update(d)

            fin = time.monotonic() + 3.0
            while time.monotonic() < fin:
                await ws.send_json({"type": "ping"})
                try:
                    await leer_estado()
                except asyncio.TimeoutError:
                    pass
                if (ultimo.get("laser") or {}).get("encendido"):
                    break
            assert (ultimo.get("laser") or {}).get("encendido"), \
                f"la telemetría nunca confirmó el ON del firmware: {ultimo.get('laser')}"

            # Con el controlador VIVO, el láser sigue encendido (ningún OFF
            # espurio): así el bloque siguiente prueba el camino WS→serial.
            st["esp_escrituras"].clear()
            await latir(ws, 5)
            assert not escribio("LASER 1 OFF"), \
                "se apagó solo con el controlador latiendo (¿watchdog?)"

            st["esp_escrituras"].clear()
            await ws.send_json({"type": "laser", "active": False})
            assert await esperar_cond(ws, lambda: escribio("LASER 1 OFF")), \
                "el OFF nunca llegó al serial"
            await latir(ws, 5)
            ons_tardios = [x for (_, _, x) in st["esp_escrituras"][-5:]
                           if "LASER 1 ON" in x]
            assert not ons_tardios, f"siguió mandando ON tras el OFF: {ons_tardios}"
            await ws.close()
    finally:
        hub.detener()
        hub.join(timeout=2.0)
        for n, v in originales.items():
            setattr(esp32_hub, n, v)
    # el apagado ordenado dejó salir el STOP por el cable
    ultimas = [x for (_, _, x) in stub_state.state["esp_escrituras"][-4:]]
    assert any("STOP" in x for x in ultimas), \
        f"detener()+join() debía mandar STOP al final: {ultimas}"


@caso("S07 hombre-muerto E2E (BRIEF §6.2-3): callar o cerrar con el láser ENCENDIDO lo apaga")
async def s07():
    # (a) el controlador CALLA con el socket abierto (red del operador
    # muerta): el watchdog debe apagar el láser, y al volver a latir NO se
    # re-enciende sin orden fresca.
    hub = HubFalso()
    async with Entorno(hub=hub, watchdog_ms=250) as env, aiohttp.ClientSession() as s:
        ws, _ = await conectar(s, env, query_token=TOKEN)
        await ws.send_json({"type": "laser", "active": True})
        assert await esperar_cond(ws, lambda: hub.llamadas
                                  and hub.llamadas[-1] is True), "no encendió"
        await asyncio.sleep(0.6)          # deja de latir (socket ABIERTO)
        assert hub.llamadas[-1] is False, \
            f"el watchdog no apagó el láser: {hub.llamadas[-4:]}"
        marca = len(hub.llamadas)
        await latir(ws, 6)                # vuelve a latir, sin pedir láser
        assert True not in hub.llamadas[marca:], \
            "el láser revivió al recuperarse el watchdog, sin orden fresca"
        await ws.close()

    # (b) el controlador CIERRA la pestaña con el láser encendido: se apaga,
    # y el controlador NUEVO no hereda la intención.
    hub = HubFalso()
    async with Entorno(hub=hub) as env, aiohttp.ClientSession() as s:
        ws, b = await conectar(s, env, query_token=TOKEN)
        assert b["rol"] == "controlador"
        await ws.send_json({"type": "laser", "active": True})
        assert await esperar_cond(ws, lambda: hub.llamadas
                                  and hub.llamadas[-1] is True), "no encendió"
        await ws.close()
        await asyncio.sleep(0.2)
        assert hub.llamadas[-1] is False, "cerrar la pestaña no apagó el láser"
        ws2, b2 = await conectar(s, env, query_token=TOKEN)
        assert b2["rol"] == "controlador", "el nuevo cliente debía tomar el rol"
        marca = len(hub.llamadas)
        await latir(ws2, 6)
        assert True not in hub.llamadas[marca:], \
            "el controlador NUEVO heredó el láser del anterior"
        await ws2.close()


@caso("S08 identidad: un WS que perdió el rol no manda (ni láser, ni control, ni watchdog)")
async def s08():
    # Simula de forma determinista la carrera del relevo: el WS de A sigue
    # abierto pero estado.controlador ya apunta a otro (aiohttp lo permite
    # cuando A se marca cerrado por heartbeat mientras un frame suyo viaja).
    hub = HubFalso()
    async with Entorno(hub=hub) as env, aiohttp.ClientSession() as s:
        ws_a, ba = await conectar(s, env, query_token=TOKEN)
        assert ba["rol"] == "controlador"
        ws_b, bb = await conectar(s, env, query_token=TOKEN)
        assert bb["rol"] == "espectador"
        # relevo: B pasa a ser el controlador registrado (A conserva su rol
        # LOCAL "controlador" dentro de su handler)
        env.estado_srv.controlador = ws_b
        env.estado_srv.espectadores.discard(ws_b)
        env.fuente.controlador_conectado()

        await ws_a.send_json({"type": "laser", "active": True})
        err = await drenar_hasta(ws_a, lambda d: d.get("type") == "error")
        assert err, "el WS sin rol debía recibir un error"
        await latir(ws_b, 6)
        assert True not in hub.llamadas, \
            f"un frame del controlador VIEJO encendió el láser: {hub.llamadas[:6]}"

        # tampoco puede mover el brazo ni mantener vivo el watchdog
        await ws_a.send_json({"type": "control", "motor": "shoulder_pan",
                              "dir": 1, "active": True})
        await drenar_hasta(ws_a, lambda d: d.get("type") == "error")
        antes = env.pos("shoulder_pan")
        await asyncio.sleep(0.3)          # nadie late: watchdog congela
        assert abs(env.pos("shoulder_pan") - antes) < 1e-6, \
            "un frame del controlador VIEJO movió el brazo"
        await ws_a.close()
        await ws_b.close()


@caso("S09 el PARO de un espectador NO cuenta como latido del controlador")
async def s09():
    # Con el controlador muerto en silencio, el paro de un espectador no
    # debe hacer creer al watchdog que "el controlador volvió a latir".
    f = FuenteWebSocket(paso=1.0, watchdog_ms=120)
    f.controlador_conectado()
    time.sleep(0.2)                        # el controlador calla
    cmd = f.sondear(ESTADO_NEUTRO)
    assert any("WATCHDOG" in a for a in cmd.avisos), cmd.avisos
    f.pedir_paro(es_controlador=False)     # PARO de un espectador
    cmd = f.sondear(ESTADO_NEUTRO)
    assert cmd.paro is True, "el paro del espectador debe aceptarse igual"
    assert not any("recuperado" in a for a in cmd.avisos), \
        f"falso 'watchdog recuperado' por el paro de un espectador: {cmd.avisos}"
    # el del CONTROLADOR sí cuenta como actividad suya
    f.pedir_paro(es_controlador=True)
    cmd = f.sondear(ESTADO_NEUTRO)
    assert any("recuperado" in a for a in cmd.avisos), \
        "el paro del controlador sí debía contar como latido"


# ---------------------------------------------------------------------------
# P) modo pose (Fase 2, paso 2): el líder manda POSES; la fuente las vuelve
#    deltas acotados y el núcleo aplica toda la seguridad
# ---------------------------------------------------------------------------

from config_ws import POSE_TOPE_POR_TICK


def estado_con(objetivo):
    """EstadoBrazo con objetivo dado (posiciones = objetivo, sin paro)."""
    return EstadoBrazo(posiciones=dict(objetivo), objetivo=dict(objetivo),
                       paro=False)


@caso("P01 pose fresca → deltas hacia ella, acotados al tope de velocidad")
async def p01():
    f = fuente_viva()
    assert f.set_objetivo_pose({"shoulder_pan": 50.0, "gripper": 20.0}) is None
    cmd = f.sondear(estado_con({"shoulder_pan": 0.0, "gripper": 18.5}))
    # 50 unidades de distancia → recortado al tope (límite de velocidad)
    assert cmd.deltas["shoulder_pan"] == POSE_TOPE_POR_TICK, cmd.deltas
    # 1.5 unidades → delta exacto (sin recorte)
    assert abs(cmd.deltas["gripper"] - 1.5) < 1e-9, cmd.deltas
    # hacia ABAJO también se acota
    assert f.set_objetivo_pose({"shoulder_pan": -80.0}) is None
    cmd = f.sondear(estado_con({"shoulder_pan": 0.0}))
    assert cmd.deltas["shoulder_pan"] == -POSE_TOPE_POR_TICK, cmd.deltas
    # pose alcanzada → sin delta (no hay ruido residual)
    assert f.set_objetivo_pose({"shoulder_pan": 25.0}) is None
    cmd = f.sondear(estado_con({"shoulder_pan": 25.0}))
    assert "shoulder_pan" not in cmd.deltas, cmd.deltas


@caso("P02 validación estricta con rechazo TOTAL; la pose previa no se toca")
async def p02():
    f = fuente_viva()
    assert f.set_objetivo_pose({"shoulder_pan": 10.0}) is None
    for mala, espera in [
        (None, "objeto"), ("x", "objeto"), ([], "objeto"), ({}, "objeto"),
        ({"noexiste": 1.0}, "desconocido"),
        ({"shoulder_pan": float("nan")}, "finito"),
        ({"shoulder_pan": float("inf")}, "finito"),
        ({"shoulder_pan": True}, "finito"),
        ({"shoulder_pan": "10"}, "finito"),
        ({"shoulder_pan": 5.0, "elbow_flex": float("nan")}, "finito"),
    ]:
        err = f.set_objetivo_pose(mala)
        assert err and espera in err, (mala, err)
    # la pose VÁLIDA anterior sigue vigente (un mensaje inválido = cero efectos)
    cmd = f.sondear(estado_con({"shoulder_pan": 0.0}))
    assert cmd.deltas.get("shoulder_pan") == min(10.0, POSE_TOPE_POR_TICK), \
        cmd.deltas


@caso("P03 precedencia: pose fresca IGNORA los botones; pose rancia los devuelve")
async def p03():
    f = fuente_viva(watchdog_ms=150)
    f.set_control("gripper", 1, True)      # botón mantenido
    cmd = f.sondear(estado_con({"gripper": 0.0, "shoulder_pan": 0.0}))
    assert cmd.deltas.get("gripper") == 1.0, "el botón debía funcionar sin pose"
    assert f.set_objetivo_pose({"shoulder_pan": 3.0}) is None
    cmd = f.sondear(estado_con({"gripper": 0.0, "shoulder_pan": 0.0}))
    assert "gripper" not in cmd.deltas, \
        f"con pose fresca el botón debía ignorarse: {cmd.deltas}"
    assert abs(cmd.deltas["shoulder_pan"] - 3.0) < 1e-9, cmd.deltas
    # la pose envejece con el controlador aún vivo (latido justo antes)
    time.sleep(0.2)
    f.latido()
    cmd = f.sondear(estado_con({"gripper": 0.0, "shoulder_pan": 0.0}))
    assert f._pose is None, "la pose rancia debía borrarse"
    assert cmd.deltas.get("gripper") == 1.0, \
        f"con la pose rancia el botón debía volver: {cmd.deltas}"
    assert "shoulder_pan" not in cmd.deltas, cmd.deltas


@caso("P04 watchdog total: pose limpiada; al volver a latir NO resucita")
async def p04():
    f = fuente_viva(watchdog_ms=120)
    assert f.set_objetivo_pose({"shoulder_pan": 40.0}) is None
    assert f.sondear(estado_con({"shoulder_pan": 0.0})).deltas, "debía seguir la pose"
    time.sleep(0.2)                        # nadie habla: watchdog vencido
    cmd = f.sondear(estado_con({"shoulder_pan": 0.0}))
    assert f._pose is None, "el congelado debía borrar la pose"
    assert not any(m == "shoulder_pan" and d > 0 for m, d in cmd.deltas.items()), \
        f"deltas hacia la pose vieja tras el watchdog: {cmd.deltas}"
    f.latido()                             # el controlador vuelve
    cmd = f.sondear(estado_con({"shoulder_pan": 0.0}))
    assert "shoulder_pan" not in cmd.deltas, \
        "la pose vieja resucitó tras recuperarse el watchdog"


@caso("P05 paro/desconexión/conexión/soltar_todo borran la pose (pines directos)")
async def p05():
    # pines SIN sondeos intermedios (lección de L04: un sondeo no-vivo
    # limpia incondicionalmente y enmascararía estos borrados)
    f = fuente_viva()
    f.set_objetivo_pose({"shoulder_pan": 10.0})
    f.pedir_paro()
    assert f._pose is None, "pedir_paro() debía borrar la pose ÉL MISMO"
    f.set_objetivo_pose({"shoulder_pan": 10.0})
    f.controlador_desconectado()
    assert f._pose is None, "controlador_desconectado() debía borrarla"
    f.set_objetivo_pose({"shoulder_pan": 10.0})
    f.controlador_conectado()
    assert f._pose is None, "controlador_conectado() no debe heredar pose ajena"
    f.set_objetivo_pose({"shoulder_pan": 10.0})
    f.soltar_todo()
    assert f._pose is None, "soltar_todo() debía borrarla"


@caso("P06 el stream de poses ES el heartbeat (sin pings no hay congelado)")
async def p06():
    f = fuente_viva(watchdog_ms=150)
    # 0.4 s en total SIN ningún ping: solo poses
    for _ in range(5):
        assert f.set_objetivo_pose({"shoulder_pan": 30.0}) is None
        time.sleep(0.08)
        cmd = f.sondear(estado_con({"shoulder_pan": 0.0}))
        assert cmd.deltas.get("shoulder_pan") == POSE_TOPE_POR_TICK, \
            "el stream de poses debía mantener vivo el control"


@caso("P07 núcleo real: el follower converge a la pose acotado y el paro corta")
async def p07():
    ctl = ControlConHub()
    try:
        f = ctl.fuente
        f.controlador_conectado()
        # stream a ~30 Hz hacia +30 en shoulder_pan
        fin = time.monotonic() + 3.5
        while time.monotonic() < fin:
            f.set_objetivo_pose({"shoulder_pan": 30.0})
            await asyncio.sleep(0.03)
            if abs(stub_state.state["fisica_pos"]["shoulder_pan"] - 30.0) < 0.5:
                break
        assert abs(stub_state.state["fisica_pos"]["shoulder_pan"] - 30.0) < 0.5, \
            f"no convergió: {stub_state.state['fisica_pos']['shoulder_pan']}"
        # velocidad acotada: ningún salto del objetivo mayor al tope
        objetivos = [a["shoulder_pan.pos"] for a in stub_state.state["acciones"]]
        saltos = [abs(b - a) for a, b in zip(objetivos, objetivos[1:])]
        assert max(saltos) <= POSE_TOPE_POR_TICK + 1e-6, \
            f"salto mayor al tope de velocidad: {max(saltos)}"
        # PARO con el stream vivo: el movimiento muere aunque sigan poses
        f.pedir_paro()
        await asyncio.sleep(0.1)
        n_acciones = len(stub_state.state["acciones"])
        fin = time.monotonic() + 0.4
        while time.monotonic() < fin:
            f.set_objetivo_pose({"shoulder_pan": -30.0})
            await asyncio.sleep(0.03)
        assert len(stub_state.state["acciones"]) == n_acciones, \
            "el núcleo siguió mandando acciones en paro con stream de poses"
    finally:
        ctl.cerrar()


@caso("P08 E2E por sockets: objetivo mueve, espectador no puede, valida y late")
async def p08():
    async with Entorno() as env, aiohttp.ClientSession() as s:
        ws, _ = await conectar(s, env, query_token=TOKEN)
        ws_esp, b2 = await conectar(s, env, query_token=TOKEN)
        assert b2["rol"] == "espectador"

        # el espectador NO puede mandar poses
        await ws_esp.send_json({"type": "objetivo",
                                "pos": {"shoulder_pan": 50.0}})
        err = await drenar_hasta(ws_esp, lambda d: d.get("type") == "error")
        assert err and "solo lectura" in err["msg"], err

        # validación por el socket real
        await ws.send_json({"type": "objetivo", "pos": {"martillo": 1.0}})
        err = await drenar_hasta(ws, lambda d: d.get("type") == "error")
        assert err and "desconocido" in err["msg"], err

        # stream de poses SIN pings: mueve y hace de heartbeat
        antes = env.pos("shoulder_pan")
        fin = time.monotonic() + 2.5
        while time.monotonic() < fin and env.pos("shoulder_pan") < 14.5:
            await ws.send_json({"type": "objetivo",
                                "pos": {"shoulder_pan": 15.0}})
            await asyncio.sleep(0.03)
        assert env.pos("shoulder_pan") > antes + 10, \
            f"el follower no siguió la pose: {env.pos('shoulder_pan')}"
        # sin watchdog disparado en todo el stream (era el heartbeat)
        assert env.fuente._watchdog_disparado is False
        await ws.close()
        await ws_esp.close()


async def principal():
    for prueba in (w01, w02, w03, w04, w05, w06, w07, w08, w09, w10, w11,
                   w12, w13, w14, w15, w16,
                   l01, l02, l03, l04, l05, l06, l07, l08, l09,
                   s01, s02, s03, s04, s05, s06, s07, s08, s09,
                   p01, p02, p03, p04, p05, p06, p07, p08):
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
