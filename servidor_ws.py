#!/usr/bin/env python
"""Servidor WebSocket + HTTP para teleoperar el follower por la red (fase a).

Arquitectura de DOS HILOS:
- Hilo de CONTROL (worker): corre nucleo.bucle_control(brazo, FuenteWebSocket)
  sin cambios — hereda clamp, correa, guardia de dirección, paro/rearme y
  max_relative_target. Es el ÚNICO que toca el robot/puerto serie.
- Hilo PRINCIPAL (asyncio + aiohttp): HTTP (página) + WebSocket en /ws.
  Solo escribe/lee el buffer thread-safe de FuenteWebSocket.

Seguridad:
- Token OBLIGATORIO por variable de entorno BRAZO_TOKEN (sin token, el
  servidor NO arranca). Un solo CONTROLADOR; los demás, espectadores de
  solo lectura (el PARO sí se acepta de cualquiera: es paro de emergencia).
- WATCHDOG: sin mensajes del controlador (o conexión cerrada) el brazo se
  CONGELA (deltas cero, torque activo). Nunca corta torque por watchdog.
- Bind por defecto a 127.0.0.1; exponer al tailnet requiere --host explícito.
- Cierre limpio: Ctrl+C -> el bucle de control termina -> disconnect
  (torque off). ANTES DE APAGAR, deja el brazo en posición segura: en
  remoto nadie lo sostiene y al desconectar cae.

Uso (laptop Linux, entorno conda `lerobot`; requiere `pip install aiohttp`):
    export BRAZO_TOKEN='un-token-largo-y-unico'
    python servidor_ws.py                        # solo localhost
    python servidor_ws.py --host 100.72.226.69   # expone al tailnet
"""

import argparse
import asyncio
import hmac
import ipaddress
import json
import os
import signal
import sys
import threading
import time
import traceback

try:
    from aiohttp import WSMsgType, web
except ImportError:
    print("ERROR: falta aiohttp. Instálalo en el entorno del brazo:")
    print("  conda activate lerobot && pip install aiohttp")
    sys.exit(1)

from config import (
    FRECUENCIA_CONTROL_HZ,
    ID_CALIBRACION,
    LIMITES,
    MOTORES,
    PASO_INICIAL,
    PASO_MAX,
    PASO_MIN,
    PAUSA_TRAS_PREFLIGHT_S,
    SERIAL_PLACA_FOLLOWER,
)
from config_ws import (
    AUTH_TIMEOUT_S,
    ENV_TOKEN,
    ENVIO_TIMEOUT_S,
    ESTADO_CADA_MS,
    HEARTBEAT_MS,
    HOST_POR_DEFECTO,
    MAX_ESPECTADORES,
    MENSAJE_MAX_BYTES,
    PAUSA_APAGADO_S,
    PUERTO_POR_DEFECTO,
    TOKEN_MIN_CARACTERES,
    WATCHDOG_MS,
    WATCHDOG_MS_MAX,
    WATCHDOG_MS_MIN,
    WS_HEARTBEAT_S,
)
from fuente_ws import FuenteWebSocket
from nucleo import bucle_control, limpiar_conexion_fallida
from puerto import resolver_puerto

RUTA_INDEX = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "web", "index.html")


# ---------------------------------------------------------------------------
# Estado compartido de la capa de red (solo lo toca el hilo asyncio)
# ---------------------------------------------------------------------------

class EstadoServidor:
    def __init__(self, fuente: FuenteWebSocket, token: str):
        self.fuente = fuente
        self.token = token
        self.controlador = None          # WebSocketResponse del operador actual
        self.espectadores = set()
        self.control_terminado = threading.Event()
        self.excepcion_control: list = []
        self.apagando = False


def token_valido(estado: EstadoServidor, recibido) -> bool:
    if not isinstance(recibido, str):
        return False
    return hmac.compare_digest(recibido.encode("utf-8"),
                               estado.token.encode("utf-8"))


# ---------------------------------------------------------------------------
# Handlers HTTP / WebSocket
# ---------------------------------------------------------------------------

async def manejar_indice(request):
    if os.path.exists(RUTA_INDEX):
        return web.FileResponse(RUTA_INDEX)
    return web.Response(
        text="Servidor del brazo activo (fase a). La página web llega en la fase b.\n"
             "WebSocket en /ws — usa cliente_prueba.py.\n",
        content_type="text/plain",
    )


async def _autenticar(ws, request, estado) -> bool:
    """Token por primer mensaje {"type":"auth","token":...} (preferido) o por
    query ?token=... (respaldo para herramientas). Sin token válido -> cierre.
    Los rechazos se registran en consola (sin imprimir jamás el token)."""
    token_qs = request.query.get("token")
    if token_qs is not None:
        if token_valido(estado, token_qs):
            return True
        print(f"[ws] conexión rechazada (token de query inválido) desde {request.remote}")
        await ws.send_json({"type": "error", "msg": "token inválido"})
        await ws.close()
        return False
    try:
        msg = await ws.receive(timeout=AUTH_TIMEOUT_S)
    except asyncio.TimeoutError:
        print(f"[ws] conexión rechazada (sin auth a tiempo) desde {request.remote}")
        await ws.close()
        return False
    if msg.type != WSMsgType.TEXT:
        print(f"[ws] conexión rechazada (primer mensaje no textual) desde {request.remote}")
        await ws.close()
        return False
    try:
        datos = json.loads(msg.data)
    except (ValueError, TypeError):
        datos = {}
    if datos.get("type") == "auth" and token_valido(estado, datos.get("token")):
        return True
    print(f"[ws] conexión rechazada (auth inválido) desde {request.remote}")
    await ws.send_json({"type": "error", "msg": "token inválido"})
    await ws.close()
    return False


async def manejar_ws(request):
    estado: EstadoServidor = request.app["estado"]
    fuente = estado.fuente
    # heartbeat de protocolo: detecta peers cuya red murió sin FIN/RST y
    # libera su conexión (el finally de abajo suelta el rol) en segundos.
    ws = web.WebSocketResponse(max_msg_size=MENSAJE_MAX_BYTES,
                               heartbeat=WS_HEARTBEAT_S)
    await ws.prepare(request)

    if not await _autenticar(ws, request, estado):
        return ws

    # Rol + bienvenida + bucle van dentro del MISMO try cuyo finally limpia:
    # si el cliente muere entre autenticarse y recibir la bienvenida, no
    # puede quedar registrado como controlador/espectador fantasma.
    rol = None
    try:
        if estado.controlador is None or estado.controlador.closed:
            rol = "controlador"
            estado.controlador = ws
            fuente.controlador_conectado()
            print(f"[ws] controlador conectado desde {request.remote}")
        else:
            # depurar espectadores ya cerrados antes de contar el cupo
            estado.espectadores = {e for e in estado.espectadores if not e.closed}
            if len(estado.espectadores) >= MAX_ESPECTADORES:
                await ws.send_json({"type": "error", "msg": "demasiados espectadores"})
                await ws.close()
                return ws
            rol = "espectador"
            estado.espectadores.add(ws)
            print(f"[ws] espectador conectado desde {request.remote}")

        await ws.send_json({
            "type": "bienvenida",
            "rol": rol,
            "motores": MOTORES,
            "limites": {m: LIMITES.get(m) for m in MOTORES},
            "paso_min": PASO_MIN,
            "paso_max": PASO_MAX,
            "watchdog_ms": request.app["watchdog_ms"],
            "heartbeat_ms": HEARTBEAT_MS,
        })

        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                break
            await _procesar_mensaje(ws, rol, msg.data, fuente, estado)
    finally:
        if ws is estado.controlador:
            estado.controlador = None
            fuente.controlador_desconectado()  # deltas cero DE INMEDIATO
            print("[ws] controlador desconectado: controles sueltos (brazo congelado)")
        else:
            estado.espectadores.discard(ws)
            if rol == "espectador":
                print("[ws] espectador desconectado")
    return ws


async def _procesar_mensaje(ws, rol, texto, fuente: FuenteWebSocket,
                            estado: "EstadoServidor"):
    try:
        datos = json.loads(texto)
        if not isinstance(datos, dict):
            raise ValueError("no es un objeto")
    except (ValueError, TypeError):
        await ws.send_json({"type": "error", "msg": "JSON inválido"})
        return
    tipo = datos.get("type")

    # "auth" redundante (p. ej. cliente que ya autenticó por query): ignorar.
    if tipo == "auth":
        return
    # El PARO se acepta de CUALQUIER cliente autenticado: es un paro de
    # emergencia y quien está viendo el brazo debe poder detenerlo.
    if tipo == "paro":
        fuente.pedir_paro()
        print(f"[ws] PARO solicitado por la red (rol: {rol})")
        return
    if tipo == "ping":
        if rol == "controlador":
            fuente.latido()
        return
    if rol != "controlador":
        if estado.controlador is None or estado.controlador.closed:
            msg = ("no hay controlador ahora mismo: reconecta para tomar el control "
                   "(los espectadores no se promueven solos)")
        else:
            msg = "solo lectura: otro operador tiene el control"
        await ws.send_json({"type": "error", "msg": msg})
        return
    if tipo == "control":
        # Validación ESTRICTA de tipos: {"active":"false"} (string truthy) o
        # {"dir":true} moverían el brazo al revés de la intención del cliente.
        direccion = datos.get("dir")
        activo = datos.get("active")
        if isinstance(direccion, bool) or direccion not in (-1, 1):
            await ws.send_json({"type": "error",
                                "msg": f"dir debe ser -1 o 1 (recibido {direccion!r})"})
            return
        if not isinstance(activo, bool):
            await ws.send_json({"type": "error",
                                "msg": f"active debe ser booleano JSON true/false "
                                       f"(recibido {activo!r})"})
            return
        error = fuente.set_control(datos.get("motor"), int(direccion), activo)
        if error:
            await ws.send_json({"type": "error", "msg": error})
    elif tipo == "soltar_todo":
        fuente.soltar_todo()
    elif tipo == "rearmar":
        fuente.pedir_rearmar()
        print("[ws] rearme solicitado por el controlador")
    elif tipo == "paso":
        fuente.fijar_paso(datos.get("valor"))
    else:
        await ws.send_json({"type": "error", "msg": f"tipo desconocido: {tipo!r}"})


# ---------------------------------------------------------------------------
# Tarea periódica: publicar estado + vigilar el hilo de control
# ---------------------------------------------------------------------------

async def _enviar_con_timeout(cliente, mensaje) -> bool:
    """Un socket medio muerto (TCP sin confirmar) no puede bloquear el
    broadcast: si el envío no completa a tiempo, se cierra esa conexión
    (el heartbeat de protocolo la habría matado igual, pero más tarde)."""
    try:
        await asyncio.wait_for(cliente.send_json(mensaje), timeout=ENVIO_TIMEOUT_S)
        return True
    except Exception:
        try:
            await asyncio.wait_for(cliente.close(), timeout=ENVIO_TIMEOUT_S)
        except Exception:
            pass
        return False


async def vigilar_control(app):
    """Tarea DEDICADA (sin envíos de red que puedan bloquearla): si el bucle
    de control muere, apaga el servidor para que main() desconecte el brazo."""
    estado: EstadoServidor = app["estado"]
    try:
        while True:
            await asyncio.sleep(0.2)
            if estado.control_terminado.is_set() and not estado.apagando:
                estado.apagando = True
                print("[servidor] el bucle de control terminó: apagando el servidor...")
                try:
                    signal.raise_signal(signal.SIGINT)
                except Exception:
                    os.kill(os.getpid(), signal.SIGINT)
                return
    except asyncio.CancelledError:
        return


async def publicar_estado(app):
    estado: EstadoServidor = app["estado"]
    fuente = estado.fuente
    try:
        while True:
            await asyncio.sleep(ESTADO_CADA_MS / 1000.0)
            snap = fuente.instantanea()
            if snap is None:
                continue
            mensaje = {"type": "estado", **snap}
            for cliente in [estado.controlador, *list(estado.espectadores)]:
                if cliente is None or cliente.closed:
                    continue
                await _enviar_con_timeout(cliente, mensaje)
    except asyncio.CancelledError:
        return


async def al_arrancar(app):
    app["tarea_estado"] = asyncio.create_task(publicar_estado(app))
    app["tarea_vigia"] = asyncio.create_task(vigilar_control(app))


async def al_apagar(app):
    estado: EstadoServidor = app["estado"]
    estado.apagando = True
    for clave in ("tarea_estado", "tarea_vigia"):
        tarea = app.get(clave)
        if tarea is not None:
            tarea.cancel()
    # Avisar y cerrar los WS abiertos para que run_app no se quede colgado.
    for cliente in [estado.controlador, *list(estado.espectadores)]:
        if cliente is not None and not cliente.closed:
            await _enviar_con_timeout(
                cliente, {"type": "error", "msg": "servidor apagándose"})
            try:
                await asyncio.wait_for(cliente.close(), timeout=ENVIO_TIMEOUT_S)
            except Exception:
                pass


def crear_app(fuente: FuenteWebSocket, token: str, watchdog_ms: int) -> web.Application:
    app = web.Application()
    app["estado"] = EstadoServidor(fuente, token)
    app["watchdog_ms"] = watchdog_ms
    app.router.add_get("/", manejar_indice)
    app.router.add_get("/ws", manejar_ws)
    app.on_startup.append(al_arrancar)
    app.on_shutdown.append(al_apagar)
    return app


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def parsear_argumentos() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Servidor WebSocket del follower SO-ARM101 (fase a).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--host", default=HOST_POR_DEFECTO,
                   help="interfaz donde escuchar (usar 100.72.226.69 para el tailnet)")
    p.add_argument("--puerto", type=int, default=PUERTO_POR_DEFECTO)
    p.add_argument("--hz", type=float, default=FRECUENCIA_CONTROL_HZ,
                   help="frecuencia del bucle de control (5 a 30)")
    p.add_argument("--paso", type=float, default=PASO_INICIAL,
                   help=f"paso inicial ({PASO_MIN} a {PASO_MAX})")
    p.add_argument("--watchdog-ms", dest="watchdog_ms", type=int, default=WATCHDOG_MS,
                   help=f"timeout del hombre-muerto ({WATCHDOG_MS_MIN} a {WATCHDOG_MS_MAX})")
    p.add_argument("--sin-preflight", dest="sin_preflight", action="store_true",
                   help="omite el chequeo previo de servos con scservo_sdk")
    args = p.parse_args()
    if not (5 <= args.hz <= 30):
        p.error("--hz debe estar entre 5 y 30")
    if not (PASO_MIN <= args.paso <= PASO_MAX):
        p.error(f"--paso debe estar entre {PASO_MIN} y {PASO_MAX}")
    if not (WATCHDOG_MS_MIN <= args.watchdog_ms <= WATCHDOG_MS_MAX):
        p.error(f"--watchdog-ms debe estar entre {WATCHDOG_MS_MIN} y {WATCHDOG_MS_MAX}")
    # Nunca escuchar en TODAS las interfaces (el túnel público es el paso 5).
    # Cubre 0.0.0.0 y sus alias: "::", "", "0", "*", "0:0:...:0".
    host = args.host.strip()
    if host in ("", "0", "*"):
        p.error("no bindear a todas las interfaces: usa una IP concreta")
    try:
        if ipaddress.ip_address(host).is_unspecified:
            p.error("no bindear a todas las interfaces (0.0.0.0/::): usa una IP concreta")
    except ValueError:
        pass  # hostname: se deja pasar
    args.host = host
    return args


def leer_token() -> str | None:
    token = os.environ.get(ENV_TOKEN, "").strip()
    if not token:
        print(f"ERROR: falta el token de acceso. El servidor NO arranca sin él.")
        print(f"  export {ENV_TOKEN}='un-token-largo-y-unico'")
        return None
    if len(token) < TOKEN_MIN_CARACTERES:
        print(f"ERROR: el token es demasiado corto "
              f"(mínimo {TOKEN_MIN_CARACTERES} caracteres).")
        return None
    return token


def main() -> int:
    args = parsear_argumentos()

    token = leer_token()
    if token is None:
        return 1

    print("=" * 70)
    print("Servidor WS — teleoperación del follower SO-ARM101 (mueve el brazo REAL)")
    print("SEGURIDAD: follower a 12V | NUNCA conectar/desconectar servos con corriente")
    print("Despeja el área alrededor del brazo. En remoto NADIE lo sostiene:")
    print("déjalo en posición segura ANTES de operar y antes de apagar el servidor.")
    print("=" * 70)

    try:
        puerto = resolver_puerto()
    except RuntimeError as e:
        print(f"ERROR resolviendo el puerto:\n{e}")
        return 1
    print(f"Puerto del follower: {puerto} (serial {SERIAL_PLACA_FOLLOWER})")

    if args.sin_preflight:
        print("AVISO: preflight OMITIDO (--sin-preflight). No se verificó err/voltaje.")
    else:
        import preflight
        if not preflight.verificar_servos(puerto):
            print("Se aborta por seguridad: no se abre el brazo con servos en error.")
            return 1
        time.sleep(PAUSA_TRAS_PREFLIGHT_S)

    try:
        from brazo import BrazoFollower
    except ImportError as e:
        print(f"ERROR importando LeRobot: {e}")
        print("¿Está activado el entorno?  ->  conda activate lerobot")
        return 1

    brazo = BrazoFollower(puerto)
    print("Conectando (calibrate=False, usa la calibración existente)...")
    try:
        brazo.conectar()
    except KeyboardInterrupt:
        print("\nCancelado durante la conexión.")
        limpiar_conexion_fallida(brazo)
        return 1
    except Exception:
        print("ERROR al conectar (tras reintentos):")
        traceback.print_exc()
        limpiar_conexion_fallida(brazo)
        return 1

    fuente = FuenteWebSocket(paso=args.paso, watchdog_ms=args.watchdog_ms)
    app = crear_app(fuente, token, args.watchdog_ms)
    estado: EstadoServidor = app["estado"]

    def correr_control():
        try:
            bucle_control(brazo, fuente, hz=args.hz, mostrar_display=False)
        except BaseException as e:
            estado.excepcion_control.append(e)
            traceback.print_exc()
        finally:
            estado.control_terminado.set()

    hilo = threading.Thread(target=correr_control, name="control")

    codigo_salida = 0
    try:
        print("Conectado. Torque ACTIVO; objetivo inicial = posición actual (sin salto).")
        hilo.start()
        print(f"Servidor en http://{args.host}:{args.puerto}/   (WebSocket en /ws)")
        print(f"Watchdog: {args.watchdog_ms} ms | heartbeat recomendado: {HEARTBEAT_MS} ms")
        print("Ctrl+C para apagar (desconecta el brazo: torque off, el brazo CAE).")
        # access_log=None: que ninguna configuración de logging registre las
        # URLs (un token pasado por query no debe acabar en un log).
        web.run_app(app, host=args.host, port=args.puerto,
                    print=None, handle_signals=True, access_log=None)
    except KeyboardInterrupt:
        pass
    except Exception:
        codigo_salida = 1
        print("\nERROR en el servidor:")
        traceback.print_exc()
    finally:
        # Ignorar Ctrl+C durante la limpieza (dejaría el torque a medias).
        try:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        except (ValueError, OSError):
            pass
        print("\nApagando: deteniendo el bucle de control...")
        fuente.pedir_salir()
        hilo.join(timeout=5.0)
        if hilo.is_alive():
            print("AVISO: el hilo de control no terminó a tiempo; se desconecta igual.")
        if estado.excepcion_control:
            codigo_salida = 1
            e = estado.excepcion_control[0]
            print(f"El bucle de control terminó con error: {type(e).__name__}: {e}")
        if brazo.conectado and brazo.torque_probablemente_activo:
            print("⚠ Al desconectar se apaga el torque y el brazo CAERÁ si no está")
            print(f"  en posición segura. Desconectando en {PAUSA_APAGADO_S:.0f} s...")
            time.sleep(PAUSA_APAGADO_S)
        try:
            brazo.desconectar()
            print("Desconectado (torque apagado por disable_torque_on_disconnect).")
        except BaseException as e:
            print(f"AVISO: error al desconectar: {type(e).__name__}: {e}")
            print("Si el brazo quedó rígido (con torque): sosténlo con una mano y")
            print("entonces corta la alimentación de 12V (al cortarla, el brazo cae).")
        # Restaurar Ctrl+C; y si el hilo de control sigue atascado (I/O serie),
        # salir de forma forzada en vez de dejar un proceso ininterrumpible.
        try:
            signal.signal(signal.SIGINT, signal.SIG_DFL)
        except (ValueError, OSError):
            pass
        if hilo.is_alive():
            print("El hilo de control sigue atascado: salida forzada.")
            print("Si el brazo quedó rígido: sosténlo y corta el 12V.")
            os._exit(codigo_salida or 1)
    return codigo_salida


if __name__ == "__main__":
    sys.exit(main())
