"""Captura de webcam en un hilo dedicado — AISLADA del control del brazo.

Regla #1 del brief de cámara: el video NUNCA puede afectar al control. Por eso:
- Este módulo NO importa nada del control (brazo/nucleo/fuente_ws) ni comparte
  estado con él: el resto del sistema solo ve un buffer de bytes y un estado.
- TODA excepción muere dentro del hilo; nada propaga.
- cv2 se importa tarde y protegido: sin OpenCV el módulo carga igual y reporta
  "no disponible" (el servidor arranca y el control funciona).

API:
    detectar_camaras() -> [{"indice": N, "nombre": "HD Webcam"}]   (BLOQUEANTE:
        abre dispositivos; llamar desde un hilo/executor, nunca del event loop)
    HiloCamara(indice | None): .start() / .ultimo_frame() / .frame_y_version()
        / .estado() / .cambiar_camara(N) / .detener()
"""

import glob
import os
import threading
import time
import traceback

from config_ws import (
    CAMARA_ALTO,
    CAMARA_ANCHO,
    CAMARA_CALIDAD_JPEG,
    CAMARA_FPS,
    CAMARA_REINTENTO_S,
)

# Rutas de Linux (v4l2); separadas en globals para poder simularlas en pruebas.
RUTA_DEV = "/dev"
RUTA_SYS = "/sys/class/video4linux"


def _importar_cv2():
    try:
        import cv2
        return cv2, ""
    except Exception as e:  # ImportError, o fallos de librerías nativas (libGL…)
        return None, f"{type(e).__name__}: {e}"


def nombre_camara(indice: int) -> str:
    """Nombre legible desde /sys/class/video4linux/videoN/name, con respaldo."""
    try:
        ruta = os.path.join(RUTA_SYS, f"video{indice}", "name")
        with open(ruta, encoding="utf-8", errors="replace") as f:
            nombre = f.read().strip()
        return nombre or f"Cámara {indice}"
    except OSError:
        return f"Cámara {indice}"


def _abrir_captura(cv2, indice):
    """VideoCapture con backend V4L2 explícito si existe (mapeo índice<->
    /dev/videoN garantizado); en otras plataformas, el backend por defecto."""
    backend = getattr(cv2, "CAP_V4L2", None)
    if backend is not None:
        return cv2.VideoCapture(indice, backend)
    return cv2.VideoCapture(indice)


def detectar_camaras(omitir=None) -> list:
    """Enumera /dev/video* y devuelve SOLO los dispositivos que ENTREGAN un
    frame real (muchos /dev/videoN son solo metadatos y no capturan).

    `omitir`: índice que NO se sondea (la cámara ACTIVA en streaming — en
    V4L2 un segundo open daría EBUSY y la expulsaría de la lista); se incluye
    directamente en el resultado, porque si está emitiendo, funciona.
    """
    cv2, detalle = _importar_cv2()
    if cv2 is None:
        print(f"[camara] OpenCV no disponible: {detalle}")
        return []
    encontradas = []
    for ruta in sorted(glob.glob(os.path.join(RUTA_DEV, "video*"))):
        sufijo = ruta.rsplit("video", 1)[-1]
        if not sufijo.isdigit():
            continue
        indice = int(sufijo)
        if omitir is not None and indice == omitir:
            encontradas.append({"indice": indice, "nombre": nombre_camara(indice)})
            continue
        cap = None
        try:
            cap = _abrir_captura(cv2, indice)
            if not cap.isOpened():
                continue
            ok, frame = cap.read()
            if ok and frame is not None:
                encontradas.append({"indice": indice, "nombre": nombre_camara(indice)})
        except Exception:
            pass  # un dispositivo raro no puede frenar la detección
        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
    return encontradas


def detectar_camaras_con_timeout(timeout_s=15.0, omitir=None) -> list:
    """detectar_camaras() en un hilo DAEMON con tope de tiempo: un driver
    v4l2 podrido (VideoCapture/read sin timeout) no puede colgar el arranque
    ni el apagado del servidor. Si vence el timeout, devuelve [] y el hilo
    atascado queda atrás sin estorbar (daemon)."""
    resultado = []
    listo = threading.Event()

    def trabajo():
        try:
            resultado.extend(detectar_camaras(omitir=omitir))
        except Exception:
            pass
        finally:
            listo.set()

    threading.Thread(target=trabajo, daemon=True, name="deteccion-camaras").start()
    if not listo.wait(timeout_s):
        print(f"[camara] Detección lenta (> {timeout_s:.0f} s): el video queda "
              "deshabilitado; el control sigue.")
        return []
    return list(resultado)


class HiloCamara(threading.Thread):
    """Bucle: read() -> imencode(JPEG) -> buffer bajo lock, a CAMARA_FPS.

    Estados: "activa" (entrega frames), "sin señal" (sin frames; reintenta
    cada CAMARA_REINTENTO_S), "no disponible" (sin cámara o sin OpenCV).
    daemon=True: la cámara jamás puede impedir la salida del proceso.
    """

    def __init__(self, indice):
        super().__init__(name="camara", daemon=True)
        self._lock = threading.Lock()
        self._ultimo_jpeg = None
        self._version = 0
        self._indice = None
        self._indice_pedido = indice
        self._estado = "no disponible"
        self._detalle = "arrancando" if indice is not None else "sin cámara"
        self._terminar = threading.Event()

    # ---- API thread-safe para el servidor ----

    def ultimo_frame(self):
        with self._lock:
            return self._ultimo_jpeg

    def frame_y_version(self):
        with self._lock:
            return self._ultimo_jpeg, self._version

    def estado(self):
        """-> (estado, detalle, indice_activo)"""
        with self._lock:
            return self._estado, self._detalle, self._indice

    def cambiar_camara(self, indice) -> None:
        """El PROPIO hilo cierra y reabre; aquí solo se anota la petición."""
        with self._lock:
            self._indice_pedido = indice

    def detener(self) -> None:
        self._terminar.set()

    # ---- interno (solo el hilo) ----

    def _poner_estado(self, estado, detalle=""):
        with self._lock:
            cambio = estado != self._estado
            self._estado = estado
            self._detalle = detalle
            if estado != "activa":
                # CLAVE de seguridad visual: sin señal => sin frame. Si el
                # buffer conservara el último JPEG, el operador vería una
                # imagen CONGELADA indistinguible de video en vivo mientras
                # mueve un brazo real. El endpoint corta el stream al ver
                # None y la página pasa a placeholder.
                self._ultimo_jpeg = None
        if cambio:  # un aviso por transición; sin spam
            indice = self._indice
            print(f"[camara] {estado} (cámara {indice})"
                  + (f" — {detalle}" if detalle else ""))

    def _abrir(self, cv2, indice):
        try:
            cap = _abrir_captura(cv2, indice)
            if not cap.isOpened():
                try:
                    cap.release()
                except Exception:
                    pass
                return None
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, CAMARA_ANCHO)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, CAMARA_ALTO)
            cap.set(cv2.CAP_PROP_FPS, CAMARA_FPS)
            # Cola mínima del driver: sin esto, una UVC que ignore el FPS
            # pedido acumula frames y añade 100-250 ms de retraso constante.
            try:
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
            except Exception:
                pass
            # Modo REAL una vez por apertura: si el set() no se aplicó
            # (pasa en muchas UVC), que se vea en la consola del Linux.
            try:
                print(f"[camara] cámara {indice} abierta: "
                      f"{int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))}x"
                      f"{int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))} @ "
                      f"{cap.get(cv2.CAP_PROP_FPS):.0f}fps")
            except Exception:
                pass
            return cap
        except Exception:
            return None

    def run(self):
        try:
            self._bucle()
        except Exception:
            # Última red de seguridad: NADA sale de este hilo.
            traceback.print_exc()
            self._poner_estado("no disponible", "fallo interno del hilo de cámara")

    def _bucle(self):
        cv2, detalle = _importar_cv2()
        if cv2 is None:
            self._poner_estado("no disponible", f"OpenCV: {detalle}")
            return
        cap = None
        periodo = 1.0 / max(1, CAMARA_FPS)

        while not self._terminar.is_set():
            with self._lock:
                pedido = self._indice_pedido
                actual = self._indice

            # (re)apertura: cambio de cámara pedido, o cámara caída
            if pedido != actual or (cap is None and pedido is not None):
                if cap is not None:
                    try:
                        cap.release()
                    except Exception:
                        pass
                    cap = None
                with self._lock:
                    self._indice = pedido
                    self._ultimo_jpeg = None  # nada de frames de la cámara vieja
                if pedido is None:
                    self._poner_estado("no disponible", "sin cámara seleccionada")
                    self._terminar.wait(0.2)
                    continue
                cap = self._abrir(cv2, pedido)
                if cap is None:
                    self._poner_estado("sin señal",
                                       f"no se pudo abrir la cámara {pedido}")
                    self._terminar.wait(CAMARA_REINTENTO_S)
                    continue

            if cap is None:
                self._terminar.wait(0.2)
                continue

            t0 = time.monotonic()
            try:
                ok, frame = cap.read()
            except Exception:
                ok, frame = False, None
            if not ok or frame is None:
                self._poner_estado("sin señal", "la cámara no entrega frames")
                try:
                    cap.release()
                except Exception:
                    pass
                cap = None
                self._terminar.wait(CAMARA_REINTENTO_S)
                continue

            try:
                ok2, jpeg = cv2.imencode(
                    ".jpg", frame,
                    [int(cv2.IMWRITE_JPEG_QUALITY), CAMARA_CALIDAD_JPEG])
            except Exception:
                ok2, jpeg = False, None
            if ok2 and jpeg is not None:
                datos = jpeg.tobytes() if hasattr(jpeg, "tobytes") else bytes(jpeg)
                with self._lock:
                    self._ultimo_jpeg = datos
                    self._version += 1
                self._poner_estado("activa")

            restante = periodo - (time.monotonic() - t0)
            if restante > 0:
                self._terminar.wait(restante)

        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
