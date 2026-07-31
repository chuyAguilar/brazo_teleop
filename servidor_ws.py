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
- LÁSER (Fase 1, hub ESP32): solo el CONTROLADOR puede pedirlo (mensaje
  "laser", bool estricto); la intención vive en FuenteWebSocket con
  limpiezas hombre-muerto, la decisión en bucle_control (AND con el paro) y
  el I/O serie en HiloEsp32 (aislado, opcional: --sin-esp32). La telemetría
  del broadcast trae el estado REAL confirmado por el firmware.
- MODO POSE (Fase 2, líder remoto): el cliente del líder manda
  {"type":"objetivo","pos":{motor:valor}} a ~30 Hz (solo controlador, con
  identidad); la fuente lo convierte en deltas acotados hacia la pose y el
  núcleo aplica TODA la seguridad física. El stream es el heartbeat; con
  pose fresca los botones se ignoran (ADR-022).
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
import secrets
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
    CAMARA_FPS,
    CAMARA_MAX_STREAMS,
    CAMARA_TIMEOUT_ENVIO_S,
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
import camara as modulo_camara
import esp32_hub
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
        # --- cámara (opcional; None = video deshabilitado) ---
        self.hilo_camara = None          # camara.HiloCamara | None
        self.camaras_detectadas: list = []
        # --- hub ESP32 del láser (opcional; None = láser deshabilitado) ---
        self.hub = None                  # esp32_hub.HiloEsp32 | None
        self.sesiones: dict = {}         # token_sesion -> WebSocketResponse
        self.streams_camara = 0
        self.streams_por_sesion: dict = {}   # token_sesion -> n streams
        self.reescaneando = False


def token_valido(estado: EstadoServidor, recibido) -> bool:
    if not isinstance(recibido, str):
        return False
    return hmac.compare_digest(recibido.encode("utf-8"),
                               estado.token.encode("utf-8"))


def crear_sesion(estado: EstadoServidor, ws) -> str:
    """Token de SESIÓN efímero para el video: el BRAZO_TOKEN real nunca va en
    una URL (pasa por el túnel y quedaría en el DOM/logs)."""
    token = secrets.token_urlsafe(32)
    estado.sesiones[token] = ws
    return token


def sesion_valida(estado: EstadoServidor, recibido) -> bool:
    if not isinstance(recibido, str) or not recibido:
        return False
    valida = False
    for tok in estado.sesiones:  # pocas sesiones; comparación de tiempo constante
        if hmac.compare_digest(tok.encode(), recibido.encode()):
            valida = True
    return valida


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


async def manejar_camaras(request):
    """Lista de cámaras detectadas (requiere sesión, igual que el video)."""
    estado: EstadoServidor = request.app["estado"]
    if not sesion_valida(estado, request.query.get("s", "")):
        return web.Response(status=401, text="sesión inválida")
    if estado.hilo_camara is None:
        est, detalle, activa = "no disponible", "video deshabilitado", None
    else:
        est, detalle, activa = estado.hilo_camara.estado()
    return web.json_response({"camaras": estado.camaras_detectadas,
                              "activa": activa, "estado": est,
                              "detalle": detalle})


async def manejar_camara(request):
    """Stream MJPEG del último frame. NUNCA bloquea el event loop: solo lee
    el buffer que llena el hilo de cámara. Requiere token de SESIÓN (?s=...):
    el BRAZO_TOKEN real jamás viaja en la URL."""
    estado: EstadoServidor = request.app["estado"]
    s = request.query.get("s", "")
    if not sesion_valida(estado, s):
        return web.Response(status=401, text="sesión inválida")
    hilo = estado.hilo_camara
    if hilo is None or hilo.ultimo_frame() is None:
        detalle = "video deshabilitado" if hilo is None else hilo.estado()[0]
        return web.Response(status=503, text=f"cámara no disponible ({detalle})")
    if estado.streams_camara >= CAMARA_MAX_STREAMS:
        return web.Response(status=503, text="demasiados streams de video")
    if estado.streams_por_sesion.get(s, 0) >= 1:
        # una pestaña por sesión: una sola sesión no puede acaparar el cupo
        # global y dejar sin video al operador
        return web.Response(status=503, text="esta sesión ya tiene un stream")

    # Reservar el hueco SIN ningún await entre chequeo e incremento.
    estado.streams_camara += 1
    estado.streams_por_sesion[s] = estado.streams_por_sesion.get(s, 0) + 1
    periodo = 1.0 / max(1, CAMARA_FPS)
    version_enviada = -1
    resp = web.StreamResponse(status=200, headers={
        "Content-Type": "multipart/x-mixed-replace; boundary=frame",
        "Cache-Control": "no-store",
    })
    try:
        await resp.prepare(request)
        while True:
            await asyncio.sleep(periodo)
            # La sesión murió (WS cerrado) o el servidor se apaga: cortar.
            if estado.apagando or not sesion_valida(estado, s):
                break
            frame, version = hilo.frame_y_version()
            if frame is None:
                # La cámara murió (el hilo LIMPIA el buffer al perder señal):
                # cerrar el stream para que el <img> dispare error y la página
                # muestre el placeholder — jamás un frame congelado que
                # parezca video en vivo.
                break
            if version == version_enviada:
                continue  # sin frame nuevo: no gastar túnel repitiendo el mismo
            version_enviada = version
            parte = (b"--frame\r\nContent-Type: image/jpeg\r\n"
                     + f"Content-Length: {len(frame)}\r\n\r\n".encode("ascii")
                     + frame + b"\r\n")
            try:
                # Un cliente de video colgado no puede retener su hueco.
                await asyncio.wait_for(resp.write(parte),
                                       timeout=CAMARA_TIMEOUT_ENVIO_S)
            except asyncio.TimeoutError:
                # Forzar el cierre del transporte: sin esto, aiohttp esperaría
                # el write_eof contra el socket atascado (~15 min de fd zombi).
                try:
                    if request.transport is not None:
                        request.transport.close()
                except Exception:
                    pass
                break
    except (asyncio.CancelledError, ConnectionResetError, ConnectionError):
        pass  # cliente desconectado: silencio, no es noticia
    except Exception:
        pass  # un stream caído JAMÁS toca al resto del servidor
    finally:
        estado.streams_camara -= 1
        n = estado.streams_por_sesion.get(s, 1) - 1
        if n <= 0:
            estado.streams_por_sesion.pop(s, None)
        else:
            estado.streams_por_sesion[s] = n
    return resp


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
    sesion = None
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

        sesion = crear_sesion(estado, ws)
        _, _, camara_activa = (estado.hilo_camara.estado()
                               if estado.hilo_camara else (None, None, None))
        await ws.send_json({
            "type": "bienvenida",
            "rol": rol,
            "motores": MOTORES,
            "limites": {m: LIMITES.get(m) for m in MOTORES},
            "paso_min": PASO_MIN,
            "paso_max": PASO_MAX,
            "watchdog_ms": request.app["watchdog_ms"],
            "heartbeat_ms": HEARTBEAT_MS,
            "sesion": sesion,               # para /camara?s=... (video)
            "camaras": estado.camaras_detectadas,
            "camara_activa": camara_activa,
            "laser_disponible": estado.hub is not None,
        })

        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                break
            await _procesar_mensaje(ws, rol, msg.data, fuente, estado)
    finally:
        if sesion is not None:
            estado.sesiones.pop(sesion, None)  # su stream de video se corta solo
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
    # IDENTIDAD, no rol local: `rol` se capturó al conectar y no caduca. Si
    # este WS perdió el rol (otro cliente lo tomó al verlo cerrado), un frame
    # SUYO que aún estuviera en vuelo no puede mandar sobre el brazo ni sobre
    # el láser bajo el controlador nuevo — ni mantenerle vivo el watchdog.
    manda = (rol == "controlador" and ws is estado.controlador)

    if tipo == "paro":
        fuente.pedir_paro(es_controlador=manda)
        print(f"[ws] PARO solicitado por la red (rol: {rol})")
        return
    if tipo == "ping":
        if manda:
            fuente.latido()
        return
    if not manda:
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
    elif tipo == "objetivo":
        # Pose ABSOLUTA del líder (Fase 2): {"pos": {motor: valor}}. SOLO el
        # controlador con identidad vigente llega aquí — un espectador (el
        # navegador de video) jamás manda poses. La validación estricta con
        # rechazo total vive en la fuente; el stream de poses ES el
        # heartbeat del líder (cada pose válida alimenta el hombre-muerto).
        # Sin print: llega a ~30 Hz.
        error = fuente.set_objetivo_pose(datos.get("pos"))
        if error:
            await ws.send_json({"type": "error", "msg": error})
    elif tipo == "laser":
        # SOLO el controlador llega aquí (guard de rol arriba): un espectador
        # jamás enciende el láser — para emergencias tiene el PARO, que
        # además borra la intención en la fuente. Validación ESTRICTA como
        # en "control": {"active":"true"} (string truthy) encendería un
        # láser que el cliente quiso apagar.
        activo = datos.get("active")
        if not isinstance(activo, bool):
            await ws.send_json({"type": "error",
                                "msg": f"active debe ser booleano JSON true/false "
                                       f"(recibido {activo!r})"})
            return
        if estado.hub is None:
            await ws.send_json({"type": "error", "msg": "el láser está deshabilitado"})
            return
        fuente.set_laser_pedido(activo)
        print(f"[laser] {'ON' if activo else 'OFF'} pedido por el controlador")
    elif tipo == "soltar_todo":
        fuente.soltar_todo()
    elif tipo == "rearmar":
        fuente.pedir_rearmar()
        print("[ws] rearme solicitado por el controlador")
    elif tipo == "paso":
        fuente.fijar_paso(datos.get("valor"))
    elif tipo == "camara":
        indice = datos.get("indice")
        conocidos = {c["indice"] for c in estado.camaras_detectadas}
        if isinstance(indice, bool) or not isinstance(indice, int) \
                or indice not in conocidos:
            await ws.send_json({"type": "error",
                                "msg": f"cámara desconocida: {indice!r}"})
        elif estado.hilo_camara is None:
            await ws.send_json({"type": "error", "msg": "el video está deshabilitado"})
        else:
            estado.hilo_camara.cambiar_camara(indice)
            print(f"[camara] el controlador cambió a la cámara {indice}")
            # Difundir desde una tarea propia: el bucle de recepción del
            # CONTROLADOR no puede esperar por los sockets de otros (si se
            # atascara >watchdog, una acción de cámara congelaría el brazo).
            asyncio.create_task(difundir_camaras(estado, activa=indice))
    elif tipo == "reescanear_camaras":
        # NUNCA esperar la detección aquí: bloquearía el bucle de recepción
        # del controlador (pings incluidos) y dispararía el watchdog — la
        # cámara frenando al control, justo lo que la regla #1 prohíbe.
        if estado.reescaneando:
            await ws.send_json({"type": "info", "msg": "ya hay un re-escaneo en curso"})
        else:
            estado.reescaneando = True
            print("[camara] re-escaneo pedido por el controlador (en segundo plano)...")
            asyncio.create_task(_tarea_reescanear(estado))
    else:
        await ws.send_json({"type": "error", "msg": f"tipo desconocido: {tipo!r}"})


async def _detectar_en_hilo_daemon(omitir, timeout_s=20.0):
    """Detección en un hilo DAEMON puente a un Future (no el default executor:
    sus hilos no-daemon harían al atexit esperar un cv2 colgado y el proceso
    quedaría zombi tras el apagado). Devuelve None si vence el timeout."""
    loop = asyncio.get_running_loop()
    futuro = loop.create_future()

    def trabajo():
        try:
            lista = modulo_camara.detectar_camaras(omitir=omitir)
        except Exception:
            lista = []
        def resolver():
            if not futuro.done():
                futuro.set_result(lista)
        loop.call_soon_threadsafe(resolver)

    threading.Thread(target=trabajo, daemon=True, name="reescaneo-camaras").start()
    try:
        return await asyncio.wait_for(futuro, timeout=timeout_s)
    except asyncio.TimeoutError:
        return None


async def _tarea_reescanear(estado: "EstadoServidor") -> None:
    try:
        _, _, activa = (estado.hilo_camara.estado()
                        if estado.hilo_camara else (None, None, None))
        # No sondear la cámara ACTIVA (V4L2 daría EBUSY y la expulsaría de
        # la lista); se fusiona directamente: si está emitiendo, funciona.
        lista = await _detectar_en_hilo_daemon(omitir=activa)
        if lista is None:
            print("[camara] re-escaneo lento: se conserva la lista anterior")
        else:
            if activa is not None and activa not in {c["indice"] for c in lista}:
                previa = next((c for c in estado.camaras_detectadas
                               if c["indice"] == activa), None)
                lista.append(previa or {"indice": activa,
                                        "nombre": f"Cámara {activa}"})
                lista.sort(key=lambda c: c["indice"])
            estado.camaras_detectadas = lista
            print(f"[camara] re-escaneo: {len(lista)} cámara(s)")
        await difundir_camaras(estado)
    except Exception as e:
        print(f"[camara] re-escaneo falló: {type(e).__name__}: {e}")
    finally:
        estado.reescaneando = False


async def difundir_camaras(estado: "EstadoServidor", activa=None) -> None:
    """Lista de cámaras (y la activa) a todos los clientes conectados."""
    if activa is None:
        _, _, activa = (estado.hilo_camara.estado()
                        if estado.hilo_camara else (None, None, None))
    mensaje = {"type": "camaras", "camaras": estado.camaras_detectadas,
               "activa": activa}
    for cliente in [estado.controlador, *list(estado.espectadores)]:
        if cliente is not None and not cliente.closed:
            await _enviar_con_timeout(cliente, mensaje)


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
            # Estado de la cámara en el broadcast: es el canal FIABLE con el
            # que la página distingue "video en vivo" de "frame congelado"
            # (los navegadores no siempre disparan error al cortarse un MJPEG).
            estado_camara = (estado.hilo_camara.estado()[0]
                             if estado.hilo_camara else None)
            # Telemetría del láser: estado REAL del hub (lo que confirma el
            # STATUS del firmware), no la intención — la página del paso 5
            # muestra esto, nunca "lo que se pidió". None = deshabilitado.
            laser = None
            if estado.hub is not None:
                conectado, encendido, wd, detalle = estado.hub.estado()
                laser = {"conectado": conectado, "encendido": encendido,
                         "watchdog": wd, "detalle": detalle}
                # OLED del hub (v2): la única pieza de estado que el hub no
                # conoce por sí mismo — si hay un operador conectado.
                estado.hub.set_app(controlador=bool(snap["hay_controlador"]))
            mensaje = {"type": "estado", **snap, "camara": estado_camara,
                       "laser": laser}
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


def crear_app(fuente: FuenteWebSocket, token: str, watchdog_ms: int,
              hilo_camara=None, camaras=None, hub=None) -> web.Application:
    app = web.Application()
    estado = EstadoServidor(fuente, token)
    estado.hilo_camara = hilo_camara
    estado.camaras_detectadas = list(camaras or [])
    estado.hub = hub
    app["estado"] = estado
    app["watchdog_ms"] = watchdog_ms
    app.router.add_get("/", manejar_indice)
    app.router.add_get("/ws", manejar_ws)
    app.router.add_get("/camara", manejar_camara)
    app.router.add_get("/camaras", manejar_camaras)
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
    p.add_argument("--camara", type=int, default=None,
                   help="forzar el índice de webcam (por defecto: auto-detección)")
    p.add_argument("--sin-camara", dest="sin_camara", action="store_true",
                   help="deshabilita el video por completo")
    p.add_argument("--puerto-esp32", dest="puerto_esp32", default=None,
                   help="forzar el puerto serie del hub ESP32 (por defecto: "
                        "detección por PING→PONG; jamás un ttyACM)")
    p.add_argument("--sin-esp32", dest="sin_esp32", action="store_true",
                   help="deshabilita el láser por completo (no se abre serie alguno)")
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

    # --- Cámara: detección ANTES de tocar el brazo, con tope de tiempo ---
    # Un driver v4l2 podrido no puede coincidir con un brazo ya torqueado ni
    # colgar el arranque: si esto tarda o falla, el video se deshabilita y
    # el control sigue su camino intacto.
    hilo_camara = None
    camaras_detectadas: list = []
    if args.sin_camara:
        print("[camara] Video deshabilitado (--sin-camara).")
    else:
        print("[camara] Detectando webcams (máx. 15 s; no afecta al control)...")
        try:
            camaras_detectadas = modulo_camara.detectar_camaras_con_timeout(15.0)
        except Exception as e:
            camaras_detectadas = []
            print(f"[camara] Detección falló ({type(e).__name__}: {e}); "
                  "el video queda deshabilitado, el control sigue.")
        for c in camaras_detectadas:
            print(f"[camara]   {c['indice']}: {c['nombre']}")
        if args.camara is not None:
            indice_inicial = args.camara
            if indice_inicial not in {c["indice"] for c in camaras_detectadas}:
                print(f"[camara] AVISO: la cámara {indice_inicial} (--camara) no "
                      "pasó la detección; se intentará igual.")
                camaras_detectadas.append(
                    {"indice": indice_inicial,
                     "nombre": modulo_camara.nombre_camara(indice_inicial)})
        elif camaras_detectadas:
            indice_inicial = camaras_detectadas[0]["indice"]
        else:
            indice_inicial = None
            print("[camara] Sin webcams: el video queda deshabilitado "
                  "(el control funciona igual).")
        if indice_inicial is not None:
            nombre = next((c["nombre"] for c in camaras_detectadas
                           if c["indice"] == indice_inicial), f"Cámara {indice_inicial}")
            print(f"[camara] Usando la cámara {indice_inicial} ({nombre}).")
        hilo_camara = modulo_camara.HiloCamara(indice_inicial)
        hilo_camara.start()

    # --- Hub ESP32 del láser: arranque tolerante (patrón cámara) ---
    # El hilo conecta en segundo plano con backoff propio: si el ESP32 no
    # está, el control sigue intacto y la telemetría dice por qué. Arrancarlo
    # aquí solapa su reset por DTR (~2 s) con el preflight y la conexión del
    # brazo. Arranca sin nadie pidiendo láser: todo queda OFF por diseño.
    hub = None
    if args.sin_esp32:
        print("[laser] Láser deshabilitado (--sin-esp32).")
    else:
        try:
            hub = esp32_hub.HiloEsp32(puerto=args.puerto_esp32)
            hub.start()
            print("[laser] Hub ESP32 iniciado (conecta en segundo plano; sin "
                  "ESP32 el control sigue y el láser queda sin conexión).")
        except Exception as e:
            hub = None
            print(f"[laser] No se pudo iniciar el hub ({type(e).__name__}: {e}); "
                  "el láser queda deshabilitado, el control sigue.")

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

    # Desde aquí el brazo ya está CONECTADO (torque activo): todo lo que
    # sigue va dentro del try cuyo finally desconecta. Un Ctrl+C o un fallo
    # al crear la app/el hilo no puede dejar el brazo rígido sin la
    # ceremonia de apagado.
    codigo_salida = 0
    fuente = None
    hilo = None
    estado = None
    try:
        fuente = FuenteWebSocket(paso=args.paso, watchdog_ms=args.watchdog_ms)
        app = crear_app(fuente, token, args.watchdog_ms,
                        hilo_camara=hilo_camara, camaras=camaras_detectadas,
                        hub=hub)
        estado: EstadoServidor = app["estado"]

        def correr_control():
            try:
                bucle_control(brazo, fuente, hz=args.hz, mostrar_display=False,
                              hub=hub)
            except BaseException as e:
                estado.excepcion_control.append(e)
                traceback.print_exc()
            finally:
                estado.control_terminado.set()

        hilo = threading.Thread(target=correr_control, name="control")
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
        # OJO: el hilo puede no haber llegado a arrancar (Ctrl+C o fallo en
        # la ventana de creación): join() sobre un hilo no arrancado lanza
        # RuntimeError y ABORTARÍA toda esta limpieza — el brazo se quedaría
        # conectado y con torque. Por eso se comprueba is_alive() primero.
        if fuente is not None:
            fuente.pedir_salir()
        if hilo is not None and hilo.is_alive():
            hilo.join(timeout=5.0)
            if hilo.is_alive():
                print("AVISO: el hilo de control no terminó a tiempo; "
                      "se desconecta igual.")
        # Apagado ORDENADO del láser ANTES de la ceremonia del brazo: el
        # bucle ya mandó set_laser(False) al salir; detener()+join() hace
        # que el STOP salga por el cable antes de morir el proceso (si el
        # join vence, el watchdog de 1 s del ESP32 apaga igual — es la
        # última línea de defensa, no la primera).
        if hub is not None:
            hub.detener()
            hub.join(timeout=1.0)
        if estado is not None and estado.excepcion_control:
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
        # La cámara se apaga al final: el control tiene prioridad en el cierre
        # (el hilo es daemon: aunque se atascara, no impide salir).
        if hilo_camara is not None:
            hilo_camara.detener()
        # Restaurar Ctrl+C; y si el hilo de control sigue atascado (I/O serie),
        # salir de forma forzada en vez de dejar un proceso ininterrumpible.
        try:
            signal.signal(signal.SIGINT, signal.SIG_DFL)
        except (ValueError, OSError):
            pass
        if hilo is not None and hilo.is_alive():
            print("El hilo de control sigue atascado: salida forzada.")
            print("Si el brazo quedó rígido: sosténlo y corta el 12V.")
            os._exit(codigo_salida or 1)
    return codigo_salida


if __name__ == "__main__":
    sys.exit(main())
