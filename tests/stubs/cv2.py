"""Stub de cv2 (OpenCV) para probar camara.py sin webcam.

Genera JPEGs REALES con Pillow (fondo de color + número de frame grande):
el navegador los renderiza, así que el E2E ve un stream MJPEG de verdad.
Knobs en stub_state: cam_ok (índices que abren), cam_entrega (que dan frame),
cam_muertas (dejan de entregar en caliente), cam_lecturas (contador).
"""

import io

from PIL import Image, ImageDraw

import stub_state

CAP_PROP_FRAME_WIDTH = 3
CAP_PROP_FRAME_HEIGHT = 4
CAP_PROP_FPS = 5
CAP_PROP_BUFFERSIZE = 38
CAP_V4L2 = 200
IMWRITE_JPEG_QUALITY = 1

_COLORES = ["#1f4468", "#1f4d2e", "#6b2a5b", "#7a5a1e"]


class _FrameFalso:
    """Lo que devuelve read(): solo lo re-consume imencode()."""

    def __init__(self, indice, numero):
        self.indice = indice
        self.numero = numero


class _BufferJpeg:
    def __init__(self, datos):
        self._datos = datos

    def tobytes(self):
        return self._datos


class VideoCapture:
    def __init__(self, indice, backend=None):
        self.indice = indice
        st = stub_state.state
        self._abierta = st["cam_ok"].get(indice, False)
        self._n = 0

    def isOpened(self):
        return self._abierta

    def get(self, prop):
        if prop == CAP_PROP_FRAME_WIDTH:
            return 320.0
        if prop == CAP_PROP_FRAME_HEIGHT:
            return 240.0
        if prop == CAP_PROP_FPS:
            return 15.0
        return 0.0

    def read(self):
        st = stub_state.state
        st["cam_lecturas"] += 1
        if not self._abierta:
            return False, None
        if self.indice in st["cam_muertas"]:
            return False, None
        if not st["cam_entrega"].get(self.indice, False):
            return False, None
        self._n += 1
        return True, _FrameFalso(self.indice, self._n)

    def set(self, prop, valor):
        return True

    def release(self):
        self._abierta = False


def imencode(ext, frame, params=None):
    if not isinstance(frame, _FrameFalso):
        return False, None
    img = Image.new("RGB", (320, 240), _COLORES[frame.indice % len(_COLORES)])
    dib = ImageDraw.Draw(img)
    dib.text((20, 30), f"CAM {frame.indice}", fill="white")
    dib.text((20, 110), f"frame {frame.numero}", fill="white")
    salida = io.BytesIO()
    img.save(salida, format="JPEG", quality=70)
    return True, _BufferJpeg(salida.getvalue())
