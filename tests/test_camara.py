"""Pruebas de integración del paso 4 (cámara), en Windows.

REALES salvo el hardware: servidor aiohttp + WS + hilo de cámara de verdad
sobre un cv2 stub que genera JPEGs auténticos (Pillow). Reutiliza el Entorno
de test_ws.py (control con brazo stub y física).

Criterio de aceptación de la regla #1: el control NO se degrada con 3
streams MJPEG activos.
"""

import asyncio
import json
import os
import sys
import traceback

SCRATCH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(SCRATCH, "stubs"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import aiohttp

import stub_state
import camara
import test_ws
from test_ws import Entorno, TOKEN, conectar

# Dispositivos y sys falsos + tiempos rápidos para pruebas
camara.RUTA_DEV = os.path.join(SCRATCH, "fake-dev")
camara.RUTA_SYS = os.path.join(SCRATCH, "fake-sys")
camara.CAMARA_REINTENTO_S = 0.15

# La suite crea sus propios dispositivos falsos (autosuficiente):
# video0/1/2 existen en /dev; solo video0 tiene nombre en /sys; videoabc
# comprueba que los no-numéricos se ignoran.
os.makedirs(os.path.join(camara.RUTA_SYS, "video0"), exist_ok=True)
os.makedirs(os.path.join(camara.RUTA_SYS, "video2"), exist_ok=True)
with open(os.path.join(camara.RUTA_SYS, "video0", "name"), "w") as _f:
    _f.write("HD Webcam C270\n")
os.makedirs(camara.RUTA_DEV, exist_ok=True)
for _n in ("video0", "video1", "video2", "videoabc"):
    open(os.path.join(camara.RUTA_DEV, _n), "w").close()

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


class EntornoCam:
    """Entorno de test_ws + hilo de cámara real sobre el cv2 stub."""

    def __init__(self, indice=0, detectadas=None, esperar_frame=True, **kw):
        self.envoltura = Entorno(**kw)
        self.indice = indice
        self.detectadas = detectadas
        self.esperar_frame = esperar_frame

    async def __aenter__(self):
        env = await self.envoltura.__aenter__()
        self.hilo = camara.HiloCamara(self.indice)
        self.hilo.start()
        env.estado_srv.hilo_camara = self.hilo
        env.estado_srv.camaras_detectadas = (
            self.detectadas if self.detectadas is not None
            else [{"indice": 0, "nombre": "HD Webcam C270"}])
        env.hilo_camara = self.hilo
        if self.esperar_frame:
            for _ in range(100):
                if self.hilo.ultimo_frame() is not None:
                    break
                await asyncio.sleep(0.02)
        return env

    async def __aexit__(self, *exc):
        self.hilo.detener()
        return await self.envoltura.__aexit__(*exc)


async def sesion_de(s, env):
    """Conecta un WS y devuelve (ws, token_de_sesion, bienvenida)."""
    ws, bienvenida = await conectar(s, env, query_token=TOKEN)
    assert bienvenida and bienvenida["type"] == "bienvenida", bienvenida
    return ws, bienvenida.get("sesion"), bienvenida


async def leer_frames_mjpeg(resp, cuantos, timeout=4.0):
    """Lee el multipart y devuelve los JPEG encontrados (hasta `cuantos`)."""
    datos = b""
    frames = []
    fin = asyncio.get_event_loop().time() + timeout
    async for trozo in resp.content.iter_chunked(4096):
        datos += trozo
        while True:
            inicio = datos.find(b"\xff\xd8")
            final = datos.find(b"\xff\xd9", inicio + 2)
            if inicio < 0 or final < 0:
                break
            frames.append(datos[inicio:final + 2])
            datos = datos[final + 2:]
        if len(frames) >= cuantos or asyncio.get_event_loop().time() > fin:
            break
    return frames


# ---------------------------------------------------------------------------

@caso("CA01 detección: solo dispositivos que ENTREGAN frame, con nombre de sys")
async def ca01():
    stub_state.reset()
    lista = camara.detectar_camaras()
    assert lista == [{"indice": 0, "nombre": "HD Webcam C270"}], lista
    # video1 no abre, video2 abre pero no entrega, videoabc se ignora
    stub_state.state["cam_entrega"][2] = True
    lista = camara.detectar_camaras()
    assert [c["indice"] for c in lista] == [0, 2], lista
    assert lista[1]["nombre"] == "Cámara 2", lista  # sin /sys/.../name -> respaldo


@caso("CA02 hilo de cámara: frames JPEG reales en el buffer, estado activa")
async def ca02():
    stub_state.reset()
    hilo = camara.HiloCamara(0)
    hilo.start()
    try:
        for _ in range(100):
            if hilo.ultimo_frame() is not None:
                break
            await asyncio.sleep(0.02)
        frame, version = hilo.frame_y_version()
        assert frame is not None and frame[:2] == b"\xff\xd8", "no es JPEG"
        assert version >= 1
        est, _, indice = hilo.estado()
        assert est == "activa" and indice == 0, (est, indice)
        await asyncio.sleep(0.3)
        _, version2 = hilo.frame_y_version()
        assert version2 > version, "el buffer no avanza"
    finally:
        hilo.detener()


@caso("CA03 cámara que muere -> sin señal con reintentos; revive -> activa")
async def ca03():
    stub_state.reset()
    hilo = camara.HiloCamara(0)
    hilo.start()
    try:
        for _ in range(100):
            if hilo.ultimo_frame() is not None:
                break
            await asyncio.sleep(0.02)
        stub_state.state["cam_muertas"].add(0)
        for _ in range(100):
            if hilo.estado()[0] == "sin señal":
                break
            await asyncio.sleep(0.02)
        assert hilo.estado()[0] == "sin señal", hilo.estado()
        stub_state.state["cam_muertas"].clear()
        for _ in range(100):
            if hilo.estado()[0] == "activa":
                break
            await asyncio.sleep(0.02)
        assert hilo.estado()[0] == "activa", "no se recuperó tras revivir"
    finally:
        hilo.detener()


@caso("CA04 cambiar_camara reabre y entrega frames de la nueva")
async def ca04():
    stub_state.reset()
    stub_state.state["cam_entrega"][2] = True
    hilo = camara.HiloCamara(0)
    hilo.start()
    try:
        for _ in range(100):
            if hilo.ultimo_frame() is not None:
                break
            await asyncio.sleep(0.02)
        frame_cam0 = hilo.ultimo_frame()
        hilo.cambiar_camara(2)
        for _ in range(100):
            est, _, indice = hilo.estado()
            if indice == 2 and est == "activa":
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.2)
        est, _, indice = hilo.estado()
        assert (est, indice) == ("activa", 2), (est, indice)
        assert hilo.ultimo_frame() != frame_cam0, "sigue sirviendo la cámara vieja"
    finally:
        hilo.detener()


@caso("CA05 sin cámara: control intacto, /camara responde 503 con sesión")
async def ca05():
    async with Entorno() as env, aiohttp.ClientSession() as s:
        # (Entorno normal: estado_srv.hilo_camara es None)
        ws, sesion, b = await sesion_de(s, env)
        assert b.get("camaras") == [] and b.get("camara_activa") is None
        r = await s.get(f"http://{test_ws.HOST}:{env.puerto}/camara",
                        params={"s": sesion or ""})
        assert r.status == 503, r.status
        # el control funciona exactamente igual
        await ws.send_json({"type": "control", "motor": "wrist_flex",
                            "dir": 1, "active": True})
        await test_ws.latir(ws, 8)
        assert env.pos("wrist_flex") > 2.0, "el control no funcionó sin cámara"
        await ws.close()


@caso("CA06 /camara: 401 sin sesión; con sesión, multipart con JPEGs válidos")
async def ca06():
    async with EntornoCam() as env, aiohttp.ClientSession() as s:
        base = f"http://{test_ws.HOST}:{env.puerto}"
        r = await s.get(base + "/camara")
        assert r.status == 401, f"sin sesión: {r.status}"
        r = await s.get(base + "/camara", params={"s": "sesion-falsa"})
        assert r.status == 401, f"sesión falsa: {r.status}"
        ws, sesion, _ = await sesion_de(s, env)
        assert isinstance(sesion, str) and len(sesion) > 20
        r = await s.get(base + "/camara", params={"s": sesion})
        assert r.status == 200, r.status
        assert "multipart/x-mixed-replace" in r.headers.get("Content-Type", "")
        frames = await leer_frames_mjpeg(r, 3)
        assert len(frames) >= 3, f"solo {len(frames)} frames"
        assert all(f[:2] == b"\xff\xd8" for f in frames)
        r.close()
        await ws.close()


@caso("CA07 la sesión muere (WS cerrado) y el stream se corta solo")
async def ca07():
    async with EntornoCam() as env, aiohttp.ClientSession() as s:
        base = f"http://{test_ws.HOST}:{env.puerto}"
        ws, sesion, _ = await sesion_de(s, env)
        r = await s.get(base + "/camara", params={"s": sesion})
        assert r.status == 200
        assert len(await leer_frames_mjpeg(r, 2)) >= 2
        await ws.close()  # la sesión expira con el WS
        try:
            datos = await asyncio.wait_for(r.content.read(), timeout=3.0)
        except asyncio.TimeoutError:
            raise AssertionError("el stream siguió vivo con la sesión muerta")
        r.close()


@caso("CA08 tope global de streams: la 4ª sesión recibe 503")
async def ca08():
    async with EntornoCam() as env, aiohttp.ClientSession() as s:
        base = f"http://{test_ws.HOST}:{env.puerto}"
        conexiones = [await sesion_de(s, env) for _ in range(4)]  # 1 ctrl + 3 esp
        streams = []
        for ws, sesion, _ in conexiones[:3]:
            r = await s.get(base + "/camara", params={"s": sesion})
            assert r.status == 200, r.status
            streams.append(r)
            await leer_frames_mjpeg(r, 1)  # asegurar que el handler arrancó
        r4 = await s.get(base + "/camara", params={"s": conexiones[3][1]})
        assert r4.status == 503, f"el 4º stream dio {r4.status}"
        assert "demasiados" in await r4.text()
        for r in streams:
            r.close()
        for ws, _, _ in conexiones:
            await ws.close()


@caso("CA08b límite por sesión: el 2º stream de la MISMA sesión recibe 503")
async def ca08b():
    async with EntornoCam() as env, aiohttp.ClientSession() as s:
        base = f"http://{test_ws.HOST}:{env.puerto}"
        ws, sesion, _ = await sesion_de(s, env)
        r1 = await s.get(base + "/camara", params={"s": sesion})
        assert r1.status == 200
        await leer_frames_mjpeg(r1, 1)
        r2 = await s.get(base + "/camara", params={"s": sesion})
        assert r2.status == 503, f"la misma sesión abrió 2 streams: {r2.status}"
        assert "sesión" in await r2.text()
        r1.close()
        # liberado el hueco, la sesión puede volver a abrir
        await asyncio.sleep(0.3)
        r3 = await s.get(base + "/camara", params={"s": sesion})
        assert r3.status == 200, "el hueco por sesión no se liberó"
        r3.close()
        await ws.close()


@caso("CA09 REGLA #1: el control NO se degrada con 3 streams MJPEG activos")
async def ca09():
    async def medir(env, s, ws, segundos=1.5):
        antes = len(env.st["acciones"])
        await ws.send_json({"type": "control", "motor": "shoulder_pan",
                            "dir": 1, "active": True})
        fin = asyncio.get_event_loop().time() + segundos
        while asyncio.get_event_loop().time() < fin:
            await ws.send_json({"type": "ping"})
            await asyncio.sleep(0.05)
        await ws.send_json({"type": "control", "motor": "shoulder_pan",
                            "dir": 1, "active": False})
        await asyncio.sleep(0.1)
        return (len(env.st["acciones"]) - antes) / segundos

    async def consumir(r):
        try:
            async for _ in r.content.iter_chunked(4096):
                pass
        except Exception:
            pass

    # SIN video
    async with EntornoCam() as env, aiohttp.ClientSession() as s:
        ws, sesion, _ = await sesion_de(s, env)
        tasa_sin = await medir(env, s, ws)
        await ws.close()
    # CON 3 streams activos (uno por sesión: controlador + 2 espectadores)
    async with EntornoCam() as env, aiohttp.ClientSession() as s:
        conexiones = [await sesion_de(s, env) for _ in range(3)]
        ws = conexiones[0][0]  # el controlador
        base = f"http://{test_ws.HOST}:{env.puerto}"
        streams, tareas = [], []
        for _, sesion, _ in conexiones:
            r = await s.get(base + "/camara", params={"s": sesion})
            assert r.status == 200
            streams.append(r)
            tareas.append(asyncio.create_task(consumir(r)))
        tasa_con = await medir(env, s, ws)
        for t in tareas:
            t.cancel()
        for r in streams:
            r.close()
        for w, _, _ in conexiones:
            await w.close()
    assert tasa_con >= tasa_sin * 0.85, \
        f"control degradado: {tasa_sin:.1f} -> {tasa_con:.1f} acciones/s"
    print(f"   (control: {tasa_sin:.1f} acciones/s sin video, "
          f"{tasa_con:.1f} con 3 streams)")


@caso("CA10 mensajes WS: cambiar cámara solo controlador; re-escaneo difunde")
async def ca10():
    detectadas = [{"indice": 0, "nombre": "HD Webcam C270"},
                  {"indice": 2, "nombre": "Cámara 2"}]
    async with EntornoCam(detectadas=detectadas) as env, \
            aiohttp.ClientSession() as s:
        stub_state.state["cam_entrega"][2] = True
        ws1, ses1, _ = await sesion_de(s, env)
        ws2, ses2, b2 = await sesion_de(s, env)
        assert b2["rol"] == "espectador"
        # espectador no puede cambiar la cámara
        await ws2.send_json({"type": "camara", "indice": 2})
        visto_error = False
        for _ in range(20):
            msg = await ws2.receive(timeout=1.0)
            d = json.loads(msg.data)
            if d.get("type") == "error" and "solo lectura" in d.get("msg", ""):
                visto_error = True
                break
        assert visto_error, "el espectador cambió la cámara"
        # controlador sí; ambos reciben la difusión "camaras"
        await ws1.send_json({"type": "camara", "indice": 2})
        recibido = None
        for _ in range(30):
            msg = await ws1.receive(timeout=1.0)
            d = json.loads(msg.data)
            if d.get("type") == "camaras":
                recibido = d
                break
        assert recibido and recibido["activa"] == 2, recibido
        for _ in range(100):
            if env.hilo_camara.estado()[2] == 2:
                break
            await asyncio.sleep(0.02)
        assert env.hilo_camara.estado()[2] == 2, "el hilo no cambió de cámara"
        # cámara desconocida -> error sin efecto
        await ws1.send_json({"type": "camara", "indice": 99})
        visto_error = False
        for _ in range(20):
            msg = await ws1.receive(timeout=1.0)
            d = json.loads(msg.data)
            if d.get("type") == "error" and "desconocida" in d.get("msg", ""):
                visto_error = True
                break
        assert visto_error
        # re-escaneo del controlador -> mensaje camaras a todos
        await ws1.send_json({"type": "reescanear_camaras"})
        visto = False
        for _ in range(30):
            msg = await ws2.receive(timeout=1.5)
            d = json.loads(msg.data)
            if d.get("type") == "camaras":
                visto = True
                break
        assert visto, "el espectador no recibió la lista re-escaneada"
        await ws1.close()
        await ws2.close()


@caso("CA11 sesiones únicas por cliente y /camaras con auth")
async def ca11():
    async with EntornoCam() as env, aiohttp.ClientSession() as s:
        ws1, ses1, _ = await sesion_de(s, env)
        ws2, ses2, _ = await sesion_de(s, env)
        assert ses1 and ses2 and ses1 != ses2, "sesiones repetidas"
        base = f"http://{test_ws.HOST}:{env.puerto}"
        r = await s.get(base + "/camaras")
        assert r.status == 401
        r = await s.get(base + "/camaras", params={"s": ses2})
        assert r.status == 200
        datos = await r.json()
        assert datos["camaras"] and datos["activa"] == 0 \
            and datos["estado"] == "activa", datos
        await ws1.close()
        await ws2.close()


@caso("CA12 la cámara muere con un stream abierto: el stream se CORTA (no frame congelado) y vuelve solo")
async def ca12():
    async with EntornoCam() as env, aiohttp.ClientSession() as s:
        base = f"http://{test_ws.HOST}:{env.puerto}"
        ws, sesion, _ = await sesion_de(s, env)
        r = await s.get(base + "/camara", params={"s": sesion})
        assert r.status == 200
        assert len(await leer_frames_mjpeg(r, 2)) >= 2
        stub_state.state["cam_muertas"].add(0)  # desenchufe en caliente
        try:
            await asyncio.wait_for(r.content.read(), timeout=3.0)
        except asyncio.TimeoutError:
            raise AssertionError(
                "el stream siguió abierto sin frames: el navegador mostraría "
                "un frame CONGELADO como si fuera video en vivo")
        r.close()
        # el buffer quedó limpio: una petición nueva recibe 503, no un frame viejo
        r2 = await s.get(base + "/camara", params={"s": sesion})
        assert r2.status == 503, f"sirvió un frame viejo: {r2.status}"
        # el estado difundido lo refleja
        estado = await test_ws.esperar_estado(
            ws, condicion=lambda e: e.get("camara") == "sin señal")
        assert estado, "el estado nunca reflejó 'sin señal'"
        # la cámara revive -> el hilo se recupera y el video vuelve
        stub_state.state["cam_muertas"].clear()
        for _ in range(100):
            if env.hilo_camara.estado()[0] == "activa":
                break
            await asyncio.sleep(0.05)
        r3 = await s.get(base + "/camara", params={"s": sesion})
        assert r3.status == 200, "no volvió tras revivir la cámara"
        r3.close()
        await ws.close()


@caso("CA13 detección con omitir: la cámara activa (EBUSY) no se expulsa de la lista")
async def ca13():
    stub_state.reset()
    # simular EBUSY: la cámara 0 está en streaming y un segundo open falla
    stub_state.state["cam_ok"][0] = False
    lista = camara.detectar_camaras(omitir=0)
    assert any(c["indice"] == 0 for c in lista), \
        "la cámara activa desapareció de la lista re-escaneada"
    assert lista[0]["nombre"] == "HD Webcam C270"
    # y el helper con timeout devuelve lo mismo por el camino del hilo daemon
    stub_state.state["cam_ok"][0] = True
    lista2 = camara.detectar_camaras_con_timeout(5.0)
    assert any(c["indice"] == 0 for c in lista2), lista2


@caso("CA14 el mensaje estado incluye el campo camara (y null sin video)")
async def ca14():
    async with EntornoCam() as env, aiohttp.ClientSession() as s:
        ws, _, _ = await sesion_de(s, env)
        estado = await test_ws.esperar_estado(
            ws, condicion=lambda e: "camara" in e)
        assert estado and estado["camara"] == "activa", estado
        await ws.close()
    async with Entorno() as env, aiohttp.ClientSession() as s:
        ws, _, _ = await sesion_de(s, env)
        estado = await test_ws.esperar_estado(
            ws, condicion=lambda e: "camara" in e)
        assert estado and estado["camara"] is None, estado
        await ws.close()


async def principal():
    for prueba in (ca01, ca02, ca03, ca04, ca05, ca06, ca07, ca08, ca08b,
                   ca09, ca10, ca11, ca12, ca13, ca14):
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
    import puerto
    puerto.RUTA_BY_ID = test_ws.BYID
    sys.exit(asyncio.run(principal()))
