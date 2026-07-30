"""Pruebas del panel del operador (Fase 3) — sin hardware.

El doble del serie (stubs/stub_panel.py) es SCRIPTADO: el test empuja las
líneas que el panel "emite" y lee lo que el host escribió. Un DestinoFalso
registra los .paro()/.laser() que el hilo dispara hacia el servidor.
"""

import os
import sys
import time
import traceback
from types import SimpleNamespace

SCRATCH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(SCRATCH, "stubs"))
sys.path.insert(0, os.path.join(os.path.dirname(SCRATCH), "cliente_lider"))
sys.path.insert(0, os.path.dirname(SCRATCH))

import stub_state
import stub_panel
import panel

# inyección del doble + constantes rápidas para pruebas
panel._importar_serial = lambda: (stub_panel, "")
panel.PANEL_ESPERA_POST_OPEN_S = 0.05
panel.PANEL_ESPERA_PONG_S = 0.15
panel.PANEL_PING_INTENTOS = 2
panel.PANEL_TIMEOUT_LECTURA_S = 0.01
panel.PANEL_SILENCIO_MAX_S = 0.3
panel.PANEL_REFRESCO_S = 0.15
panel.PANEL_REINTENTO_S = 0.1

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


class Destino:
    """Registra lo que el panel manda hacia el servidor."""

    def __init__(self):
        self.paros = 0
        self.lasers = []

    def paro(self):
        self.paros += 1

    def laser(self, encendido):
        self.lasers.append(bool(encendido))


def preparar(puerto="COM9"):
    stub_state.reset()
    stub_state.state["panel_puertos"] = {puerto: True}
    return stub_state.state


def tx(st, contiene):
    return [l for (_, l) in st["panel_tx"] if contiene in l]


def esperar(cond, timeout=2.0):
    fin = time.monotonic() + timeout
    while time.monotonic() < fin:
        if cond():
            return True
        time.sleep(0.01)
    return False


def arrancar_hilo(st, destino):
    hilo = panel.HiloPanel("COM9", destino)
    hilo.start()
    assert esperar(hilo.conectado), f"no conectó: {hilo.detalle()}"
    return hilo


# ---------------------------------------------------------------------------

@caso("PN01 probe: identifica al panel por PONG PANEL y excluye al brazo")
def _():
    st = preparar("COM9")
    original = panel._listar_comports
    try:
        panel._listar_comports = lambda: [
            SimpleNamespace(device="COM3", vid=0x1A86),   # brazo: mudo al PING
            SimpleNamespace(device="COM5", vid=None),     # ajeno: mudo
            SimpleNamespace(device="COM9", vid=0x10C4),   # el panel
        ]
        assert panel.detectar_panel() == "COM9"
        # el puerto del líder se EXCLUYE aunque respondiera
        assert panel.detectar_panel(excluir=("COM9",)) is None
        # forzado válido / inválido / al puerto del brazo
        assert panel.detectar_panel(forzado="COM9") == "COM9"
        try:
            panel.detectar_panel(forzado="COM5")
            assert False, "forzado sin panel debía fallar"
        except RuntimeError as e:
            assert "PONG PANEL" in str(e), e
        try:
            panel.detectar_panel(excluir=("COM7",), forzado="COM7")
            assert False, "forzado al puerto del brazo debía fallar"
        except RuntimeError as e:
            assert "BRAZO" in str(e), e
        # sin panel en ningún puerto: None sin lanzar (es OPCIONAL)
        st["panel_puertos"] = {}
        assert panel.detectar_panel() is None
    finally:
        panel._listar_comports = original


@caso("PN02 conexión: espera post-DTR + PING→PONG; al pintar manda OLED y LEDs")
def _():
    st = preparar()
    destino = Destino()
    hilo = arrancar_hilo(st, destino)
    try:
        assert esperar(lambda: tx(st, "LIMPIAR")), "faltó LIMPIAR inicial"
        assert esperar(lambda: len(tx(st, "LINEA ")) >= 4), "faltan las 4 LINEA"
        assert tx(st, "LED LASER OFF") and tx(st, "LED PARO OFF"), \
            f"faltaron los LED iniciales: {st['panel_tx'][-8:]}"
    finally:
        hilo.detener()
        hilo.join(timeout=2)


@caso("PN03 láser por flancos: DOWN enciende, UP apaga, duplicados sin re-envío")
def _():
    st = preparar()
    destino = Destino()
    hilo = arrancar_hilo(st, destino)
    try:
        st["panel_rx"].append("BTN LASER DOWN")
        assert esperar(lambda: destino.lasers == [True]), destino.lasers
        st["panel_rx"].append("BTN LASER DOWN")      # duplicado
        st["panel_rx"].append("ESTADO LASER=DOWN PARO=UP")  # concordante
        time.sleep(0.2)
        assert destino.lasers == [True], f"re-envió sin cambio: {destino.lasers}"
        st["panel_rx"].append("BTN LASER UP")
        assert esperar(lambda: destino.lasers == [True, False]), destino.lasers
    finally:
        hilo.detener()
        hilo.join(timeout=2)


@caso("PN04 el ESTADO es LA VERDAD: un UP perdido no deja el láser pegado")
def _():
    st = preparar()
    destino = Destino()
    hilo = arrancar_hilo(st, destino)
    try:
        st["panel_rx"].append("BTN LASER DOWN")
        assert esperar(lambda: destino.lasers == [True])
        # el flanco UP SE PIERDE; llega el ESTADO periódico con LASER=UP
        st["panel_rx"].append("ESTADO LASER=UP PARO=UP")
        assert esperar(lambda: destino.lasers == [True, False]), \
            f"el ESTADO debía corregir el UP perdido: {destino.lasers}"
        # y un DOWN perdido: el ESTADO también lo enciende
        st["panel_rx"].append("ESTADO LASER=DOWN PARO=UP")
        assert esperar(lambda: destino.lasers == [True, False, True]), \
            destino.lasers
        assert hilo.nivel_laser() is True
    finally:
        hilo.detener()
        hilo.join(timeout=2)
    # al detener con el botón aún abajo: nivel soltado (no queda pegado)
    assert destino.lasers[-1] is False, \
        f"detener() debía soltar el láser: {destino.lasers}"


@caso("PN05 paro: flanco inmediato, flanco perdido reconciliado, sin spam")
def _():
    st = preparar()
    destino = Destino()
    hilo = arrancar_hilo(st, destino)
    try:
        st["panel_rx"].append("BTN PARO DOWN")
        assert esperar(lambda: destino.paros == 1)
        # sostenido: los ESTADO con PARO=DOWN NO repiten el paro
        st["panel_rx"] += ["ESTADO LASER=UP PARO=DOWN"] * 3
        time.sleep(0.25)
        assert destino.paros == 1, f"re-mandó el paro sostenido: {destino.paros}"
        # suelta y vuelve a pulsar, PERO el flanco DOWN se pierde: el
        # ESTADO detecta la transición UP→DOWN y manda el segundo paro
        st["panel_rx"].append("BTN PARO UP")
        time.sleep(0.1)
        st["panel_rx"].append("ESTADO LASER=UP PARO=DOWN")
        assert esperar(lambda: destino.paros == 2), destino.paros
    finally:
        hilo.detener()
        hilo.join(timeout=2)


@caso("PN06 OLED/LEDs: formato puro, cambio de app y refresco periódico")
def _():
    # función pura
    lineas = panel.formatear_lineas({
        "conexion": "CONECTADO", "laser_real": True, "paro": True,
        "hz": 30.0, "fallos": 2, "mensaje": "línea con acentós y muy larga de más"})
    assert len(lineas) == 4
    assert all(len(l) <= panel.OLED_COLS for l in lineas), lineas
    assert all(all(32 <= ord(c) < 127 for c in l) for l in lineas), \
        f"la OLED es ASCII: {lineas}"
    assert lineas[0] == "CONECTADO"
    assert lineas[1] == "LASER:on  PARO:ACTIVO", lineas[1]
    assert lineas[2] == "POSE 30Hz FALLOS:2", lineas[2]
    assert panel.leds_de({"laser_real": True, "paro": False}) == (True, False)
    assert panel.formatear_lineas({"laser_real": None})[1].startswith("LASER:--")

    # en vivo: cambio de app -> LED ON + L1 nueva; y refresco periódico
    st = preparar()
    destino = Destino()
    hilo = arrancar_hilo(st, destino)
    try:
        n0 = len(tx(st, "LED LASER"))
        hilo.set_app(conexion="CONECTADO", laser_real=True, paro=False)
        assert esperar(lambda: tx(st, "LED LASER ON")), st["panel_tx"][-6:]
        assert esperar(lambda: any("LASER:on" in l for (_, l) in st["panel_tx"]))
        # refresco periódico: PING de keepalive aunque nada cambie (alimenta
        # el watchdog de ENLACE del panel)
        pings0 = len(tx(st, "PING"))
        assert esperar(lambda: len(tx(st, "PING")) >= pings0 + 2, timeout=1.0), \
            "faltó el keepalive periódico"
    finally:
        hilo.detener()
        hilo.join(timeout=2)


@caso("PN07 silencio del panel: láser soltado YA y reconexión sola")
def _():
    st = preparar()
    destino = Destino()
    hilo = arrancar_hilo(st, destino)
    try:
        st["panel_rx"].append("BTN LASER DOWN")
        assert esperar(lambda: destino.lasers == [True])
        st["panel_auto_pong"] = False        # el panel se muere (ni PONG)
        # sin ESTADO ni nada > SILENCIO_MAX -> soltar láser y reconectar
        assert esperar(lambda: destino.lasers == [True, False], timeout=2.0), \
            f"el silencio debía soltar el láser: {destino.lasers}"
        assert esperar(lambda: not hilo.conectado())
        # el panel "revive": reconexión sola, sin re-encender nada
        st["panel_auto_pong"] = True
        assert esperar(lambda: hilo.conectado(), timeout=3.0), hilo.detalle()
        time.sleep(0.2)
        assert destino.lasers == [True, False], \
            f"la reconexión re-encendió el láser: {destino.lasers}"
    finally:
        hilo.detener()
        hilo.join(timeout=2)


@caso("PN08 PANEL LISTO a media sesión: láser fuera y repintado completo")
def _():
    st = preparar()
    destino = Destino()
    hilo = arrancar_hilo(st, destino)
    try:
        st["panel_rx"].append("BTN LASER DOWN")
        assert esperar(lambda: destino.lasers == [True])
        limpiar0 = len(tx(st, "LIMPIAR"))
        st["panel_rx"].append("PANEL LISTO")   # reset del ESP32
        assert esperar(lambda: destino.lasers == [True, False]), \
            "el reset del panel debía soltar el láser (botones UP)"
        assert esperar(lambda: len(tx(st, "LIMPIAR")) > limpiar0), \
            "faltó el repintado completo tras el reset"
    finally:
        hilo.detener()
        hilo.join(timeout=2)


@caso("PN09 sin panel: el hilo reporta y muere en paz; ERR y basura no rompen")
def _():
    st = preparar("COM9")
    st["panel_puertos"] = {}      # no hay panel en ningún lado
    destino = Destino()
    hilo = panel.HiloPanel("COM9", destino)
    hilo.start()
    time.sleep(0.4)
    assert not hilo.conectado()
    hilo.detener()
    hilo.join(timeout=2)
    assert destino.paros == 0 and destino.lasers == []

    # ERR y basura: se registran/ignoran sin matar el hilo
    st = preparar()
    hilo = arrancar_hilo(st, destino)
    try:
        st["panel_rx"] += ["ERR boton fantasma", "@@basura@@",
                           "ESTADO LASER=UP PARO=UP"]
        time.sleep(0.2)
        assert hilo.conectado(), "una línea rara no debe tirar el hilo"
    finally:
        hilo.detener()
        hilo.join(timeout=2)


# ---------------------------------------------------------------------------
print()
print(f"{len(PASADAS)}/{len(PASADAS) + len(FALLAS)} casos PASS")
if FALLAS:
    print("FALLIDOS:")
    for f in FALLAS:
        print("  -", f)
    sys.exit(1)
