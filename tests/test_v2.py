"""Banco de pruebas de la V2 en Windows, con stubs de lerobot y física simulada.

Tres capas:
  A) parseo del teclado (funciones puras, sin terminal): CSI completas,
     secuencias partidas, ESC en medio de tecleo, paro absoluto, ráfagas
  B) bucle_control() de nucleo.py con BrazoFollower real sobre el robot stub
  C) v2_teleop_teclado.main() de punta a punta con una fuente falsa
"""

import builtins
import contextlib
import io
import os
import sys
import traceback

SCRATCH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(SCRATCH, "stubs"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import stub_state

BYID = os.path.join(SCRATCH, "by-id")
os.makedirs(BYID, exist_ok=True)
ruta_placa = os.path.join(BYID, "usb-1a86_USB_Single_Serial_5AAF219006-if00")
if not os.path.exists(ruta_placa):
    open(ruta_placa, "w").close()

import puerto
import brazo as modulo_brazo
import nucleo
import teclado
import v2_teleop_teclado as v2
from config import CORREA_MAX, CORREA_POR_MOTOR, LIMITES, MOTORES
from nucleo import Comando, FuenteDeComandos
from teclado import interpretar_bytes, procesar_lote

INPUT_REAL = builtins.input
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


# ---------------------------------------------------------------------------
# A) parseo del teclado
# ---------------------------------------------------------------------------

@caso("A01 q suma paso a shoulder_pan; A resta")
def _():
    cmd, paso, res = interpretar_bytes(b"q", 1.0)
    assert cmd.deltas == {"shoulder_pan": 1.0} and res == b"", (cmd.deltas, res)
    cmd, _, _ = interpretar_bytes(b"A", 1.0)
    assert cmd.deltas == {"shoulder_pan": -1.0}


@caso("A02 ráfaga qqqqq se recorta a 3 eventos; q y a se cancelan")
def _():
    cmd, _, _ = interpretar_bytes(b"qqqqq", 1.0)
    assert cmd.deltas == {"shoulder_pan": 3.0}, cmd.deltas
    cmd, _, _ = interpretar_bytes(b"qa", 1.0)
    assert cmd.deltas == {}, cmd.deltas


@caso("A03 paro absoluto: espacio anula deltas y rearme del mismo lote")
def _():
    cmd, _, _ = interpretar_bytes(b"q x w", 1.0)
    assert cmd.paro is True
    assert cmd.deltas == {} and cmd.rearmar is False, (cmd.deltas, cmd.rearmar)


@caso("A04 flechas y CSI con modificadores se descartan ENTERAS")
def _():
    for seq in (b"\x1b[A", b"\x1b[1;2A", b"\x1b[1;5D", b"\x1b[2~", b"\x1b[21~",
                b"\x1b[200~", b"\x1bOP"):
        cmd, paso, res = interpretar_bytes(seq, 1.0)
        assert cmd.deltas == {} and not cmd.salir and not cmd.paro \
            and paso == 1.0 and res == b"", (seq, cmd.deltas, cmd.salir, paso, res)


@caso("A05 ESC al final del lote queda como residuo, no como salir")
def _():
    cmd, _, res = interpretar_bytes(b"\x1b", 1.0)
    assert not cmd.salir and res == b"\x1b", (cmd.salir, res)
    cmd, _, res = interpretar_bytes(b"\x1b[", 1.0)
    assert not cmd.salir and res == b"\x1b[", (cmd.salir, res)
    cmd, _, res = interpretar_bytes(b"\x1b[1;", 1.0)
    assert not cmd.salir and res == b"\x1b[1;", (cmd.salir, res)


@caso("A06 residuo purgado: ESC suelto = salir; CSI incompleta se descarta")
def _():
    cmd, _, res = interpretar_bytes(b"\x1b", 1.0, purgar_residuo=True)
    assert cmd.salir and res == b""
    cmd, _, res = interpretar_bytes(b"\x1b[1;", 1.0, purgar_residuo=True)
    assert not cmd.salir and cmd.deltas == {} and res == b""


@caso("A07 secuencia partida entre sondeos NO mueve ni sale")
def _():
    # sondeo 1: llega media flecha; sondeo 2: llega el resto
    cmd1, paso, res = procesar_lote(b"\x1b[", b"", 1.0)
    assert not cmd1.salir and cmd1.deltas == {} and res == b"\x1b["
    cmd2, _, res = procesar_lote(b"A", res, 1.0)
    assert not cmd2.salir and cmd2.deltas == {} and res == b""


@caso("A08 ESC sin continuación en el siguiente sondeo = salir")
def _():
    cmd1, paso, res = procesar_lote(b"\x1b", b"", 1.0)
    assert not cmd1.salir and res == b"\x1b"
    cmd2, _, res = procesar_lote(b"", res, 1.0)
    assert cmd2.salir and res == b""


@caso("A09 ESC en medio del autorepeat cuenta como salir")
def _():
    cmd, _, _ = interpretar_bytes(b"qq\x1bqq", 1.0)
    assert cmd.salir is True
    assert cmd.deltas.get("shoulder_pan") == 3.0  # las q se procesan igual


@caso("A10 1/2 ajustan el paso con topes 0.25 y 2.0")
def _():
    _, paso, _ = interpretar_bytes(b"1", 1.0)
    assert paso == 0.5
    _, paso, _ = interpretar_bytes(b"111111", 1.0)
    assert paso == 0.25
    _, paso, _ = interpretar_bytes(b"222222", 1.0)
    assert paso == 2.0


@caso("A11 wrist_roll usa el paso normal (factor 1.0)")
def _():
    cmd, _, _ = interpretar_bytes(b"t", 1.0)
    assert cmd.deltas == {"wrist_roll": 1.0}, cmd.deltas


@caso("A12 ráfaga no humana (pegar texto) se descarta entera con aviso")
def _():
    texto = ("hola, esto es un mensaje con x y espacios que jamás "
             "debería mover el brazo").encode("utf-8")
    assert len(texto) > 32
    cmd, paso, res = procesar_lote(texto, b"", 1.0)
    assert cmd.deltas == {} and not cmd.paro and not cmd.rearmar and not cmd.salir
    assert cmd.avisos and "descartada" in cmd.avisos[0]
    assert paso == 1.0 and res == b""


@caso("A13 teclas desconocidas y utf-8 multibyte se ignoran")
def _():
    cmd, paso, _ = interpretar_bytes("zñ9á".encode("utf-8"), 1.0)
    assert cmd.deltas == {} and not (cmd.paro or cmd.rearmar or cmd.salir)


# ---------------------------------------------------------------------------
# B) bucle_control con física simulada
# ---------------------------------------------------------------------------

class FuenteGuion(FuenteDeComandos):
    """Reproduce una lista de Comandos, uno por tick; al agotarse, sale."""

    def __init__(self, pasos):
        self.pasos = list(pasos)

    def sondear(self, estado):
        if self.pasos:
            return self.pasos.pop(0)
        return Comando(salir=True)

    def descripcion_paso(self):
        return "paso guion"


def correr_bucle(pasos, prepara=None, hz=50.0, hub=None):
    stub_state.reset()
    st = stub_state.state
    st["modo_fisica"] = True
    st["obs_limit"] = 10 ** 9
    if prepara:
        prepara(st)
    b = modulo_brazo.BrazoFollower("puerto-falso")
    b.conectar()
    fuente = FuenteGuion(pasos)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        nucleo.bucle_control(b, fuente, hz=hz, hub=hub)
    return st, buf.getvalue()


def acciones_de(st, motor):
    return [a[f"{motor}.pos"] for a in st["acciones"]]


@caso("B00 CONSTITUCIÓN: la correa vive por debajo de MAX_RELATIVE_TARGET")
def _():
    # ADR-027: correa > MRT = peso muerto (LeRobot recorta cada envío a ±MRT
    # igualmente) + spam del WARNING de LeRobot en cada tick + MÁS residuo
    # de atasco. Este test impide que la reconciliación se rompa en silencio.
    from config import MAX_RELATIVE_TARGET
    assert CORREA_MAX < MAX_RELATIVE_TARGET, \
        (f"CORREA_MAX={CORREA_MAX} debe ser MENOR que "
         f"MAX_RELATIVE_TARGET={MAX_RELATIVE_TARGET} (ADR-027: por encima "
         "solo produce el warning de LeRobot por tick y más residuo)")
    for motor, correa in CORREA_POR_MOTOR.items():
        assert correa < MAX_RELATIVE_TARGET, \
            (f"CORREA_POR_MOTOR[{motor!r}]={correa} debe ser menor que "
             f"MAX_RELATIVE_TARGET={MAX_RELATIVE_TARGET} (ADR-027)")


@caso("B01 clamp: shoulder_pan se detiene en +90 aunque se pida más")
def _():
    pasos = [Comando(deltas={"shoulder_pan": 50.0})] * 40 + [Comando()] * 10
    st, _ = correr_bucle(pasos)
    valores = acciones_de(st, "shoulder_pan")
    assert max(valores) <= 90.0 + 1e-9, f"máximo enviado: {max(valores)}"
    assert valores[-1] == 90.0, f"final: {valores[-1]}"
    assert abs(st["fisica_pos"]["shoulder_pan"] - 90.0) < 1e-6


@caso("B02 delta gigante avanza como máximo |delta| razonable por tick")
def _():
    # con el acotado por tick, un delta de 50 solo puede mover el objetivo
    # hasta la correa (12) y nunca más de |delta|; verificamos suavidad:
    pasos = [Comando(deltas={"shoulder_pan": 50.0})] * 3
    st, _ = correr_bucle(pasos)
    valores = acciones_de(st, "shoulder_pan")
    assert valores[0] <= CORREA_MAX + 1e-9, valores


@caso("B03 correa: articulación atascada no deja avanzar el objetivo")
def _():
    pasos = [Comando(deltas={"shoulder_lift": 2.0})] * 25
    st, _ = correr_bucle(pasos, prepara=lambda st: st["atascados"].add("shoulder_lift"))
    valores = acciones_de(st, "shoulder_lift")
    assert max(valores) <= CORREA_MAX + 1e-9, f"objetivo se adelantó: {max(valores)}"


@caso("B04 paro apaga torque y detiene envíos; X rearma sin salto")
def _():
    pasos = ([Comando(deltas={"shoulder_pan": 2.0})] * 5
             + [Comando(paro=True)]
             + [Comando(deltas={"shoulder_pan": 2.0})] * 5
             + [Comando(rearmar=True)]
             + [Comando(deltas={"shoulder_pan": 2.0})] * 5)
    st, salida = correr_bucle(pasos)
    assert "PARO DE EMERGENCIA: torque desactivado" in salida
    assert "Rearmado" in salida
    # 5 antes del paro + 0 en paro + (goal-refresh + envío del tick de rearme) + 5
    assert len(st["acciones"]) == 12, f"acciones: {len(st['acciones'])}"
    assert st["torque_off"] is False, "el rearme debía reactivar el torque"


@caso("B05 rearme refresca el goal ANTES de reactivar el torque")
def _():
    pasos = ([Comando(deltas={"shoulder_pan": 2.0})] * 5
             + [Comando(paro=True)]
             + [Comando(rearmar=True)])
    st, _ = correr_bucle(pasos)
    # La acción del goal-refresh (índice 5) debe ocurrir con torque AÚN apagado:
    # en el stub, torque_off solo vuelve a False con enable_torque, y el orden
    # de acciones lo demuestra: el refresh iguala la posición real de ese tick.
    refresh = acciones_de(st, "shoulder_pan")[5]
    assert abs(refresh - st["fisica_pos"]["shoulder_pan"]) < 1e-6


@caso("B06 rearme fallido: se queda en paro, solo se envió el goal-refresh")
def _():
    pasos = ([Comando(paro=True)]
             + [Comando(rearmar=True)]
             + [Comando(deltas={"shoulder_pan": 2.0})] * 5)
    st, salida = correr_bucle(pasos, prepara=lambda st: st.update({"enable_fail": True}))
    assert "No se pudo rearmar" in salida
    assert len(st["acciones"]) == 1, f"envió {len(st['acciones'])} acciones en paro"
    assert st["torque_off"] is True


@caso("B07 paro y rearme en el mismo tick: gana el paro")
def _():
    pasos = ([Comando(paro=True)]
             + [Comando(paro=True, rearmar=True)]
             + [Comando(deltas={"shoulder_pan": 2.0})] * 3)
    st, salida = correr_bucle(pasos)
    assert "Rearmado" not in salida
    assert len(st["acciones"]) == 0
    assert st["torque_off"] is True


@caso("B08 ESPACIO repetido reintenta el torque-off si falló por transitorio")
def _():
    pasos = [Comando(paro=True), Comando(paro=True)]
    st, salida = correr_bucle(
        pasos, prepara=lambda st: st.update({"disable_fail_veces": 1}))
    assert "NO se pudo confirmar el torque off" in salida
    assert st["torque_off"] is True, "el segundo ESPACIO debía reintentar y lograrlo"


@caso("B09 arranque fuera de límites: la tecla hacia afuera no mueve; hacia adentro reentra gradual")
def _():
    def prepara(st):
        st["fisica_pos"]["shoulder_lift"] = -100.0  # límite efectivo: -90.63
    pasos = ([Comando(deltas={"shoulder_lift": -1.0})] * 3   # hacia afuera
             + [Comando(deltas={"shoulder_lift": +1.0})] * 3)  # hacia adentro
    st, _ = correr_bucle(pasos, prepara=prepara)
    v = acciones_de(st, "shoulder_lift")
    assert v[0] == -100.0 and v[1] == -100.0 and v[2] == -100.0, \
        f"la tecla hacia afuera movió el objetivo: {v[:3]}"
    assert abs(v[3] - (-99.0)) < 1e-9 and abs(v[4] - (-98.0)) < 1e-9, \
        f"la reentrada no fue gradual: {v[3:]}"


@caso("B10 wrist_roll: mismo trato que el resto (clamp -95..95, correa normal)")
def _():
    # sin entradas por motor: usa PASO 1.0 y CORREA_MAX como las demás
    assert "wrist_roll" not in CORREA_POR_MOTOR
    assert LIMITES["wrist_roll"] == (-95.0, 95.0)
    pasos = [Comando(deltas={"wrist_roll": 50.0})] * 40 + [Comando()] * 10
    st, _ = correr_bucle(pasos)
    valores = acciones_de(st, "wrist_roll")
    assert max(valores) <= 95.0 + 1e-9, f"superó el clamp: {max(valores)}"
    assert valores[-1] == 95.0, f"no llegó al clamp: {valores[-1]}"
    # nunca más de la correa NORMAL por delante de la posición real de su tick
    assert valores[0] <= CORREA_MAX + 1e-9, valores[0]


@caso("B11 paro y salir se atienden aunque el bus esté fallando")
def _():
    # la lectura inicial es obs 1; el tick 1 (obs 2) lee bien y envía; los
    # ticks 2 y 3 (obs 3 y 4) fallan y AUN ASÍ deben atender paro/salir
    pasos = [Comando(), Comando(paro=True), Comando(), Comando(salir=True)]
    st, salida = correr_bucle(
        pasos, prepara=lambda st: st["obs_fail_at"].update({3, 4}))
    assert "PARO DE EMERGENCIA" in salida
    assert st["torque_off"] is True
    assert "Saliendo del bucle" in salida
    assert len(st["acciones"]) == 1  # solo el tick 1 llegó a enviar


@caso("B12 NaN de una fuente corrupta no toca el objetivo")
def _():
    pasos = [Comando(deltas={"shoulder_pan": float("nan")})] * 3
    st, _ = correr_bucle(pasos)
    valores = acciones_de(st, "shoulder_pan")
    assert all(v == 0.0 for v in valores), valores


@caso("B13 objetivo inicial = posición actual (sin salto de arranque)")
def _():
    def prepara(st):
        st["fisica_pos"]["elbow_flex"] = 40.0
    pasos = [Comando()] * 3
    st, _ = correr_bucle(pasos, prepara=prepara)
    valores = acciones_de(st, "elbow_flex")
    assert all(abs(v - 40.0) < 1e-6 for v in valores), valores


@caso("B14 vitales: transitorio no desactiva la vigilancia para siempre")
def _():
    stub_state.reset()
    st = stub_state.state
    st["modo_fisica"] = True
    st["vitales_fail_veces"] = 1
    b = modulo_brazo.BrazoFollower("puerto-falso")
    b.conectar()
    vit, det = b.leer_vitales()
    assert vit is None and not b.vitales_caidos, "un transitorio no debe latchear"
    vit, det = b.leer_vitales()
    assert vit is not None, "debía reintentar y funcionar"


@caso("B15 vitales: error de forma de la API sí desactiva definitivamente")
def _():
    stub_state.reset()
    st = stub_state.state
    st["bus_no_disable"] = True  # bus sin sync_read -> AttributeError
    b = modulo_brazo.BrazoFollower("puerto-falso")
    b.conectar()
    vit, det = b.leer_vitales()
    assert vit is None and b.vitales_caidos and "AttributeError" in det


# ---------------------------------------------------------------------------
# C) v2_teleop_teclado.main() de punta a punta
# ---------------------------------------------------------------------------

class FuenteFalsa(FuenteDeComandos):
    """Sustituye a FuenteTeclado en main(): context manager + guion."""

    guion = []

    def __init__(self, paso=1.0):
        self.paso = paso
        self.pasos = list(type(self).guion)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def sondear(self, estado):
        if self.pasos:
            paso = self.pasos.pop(0)
            if paso == "KI":
                raise KeyboardInterrupt
            return paso
        return Comando(salir=True)

    def descripcion_paso(self):
        return f"paso {self.paso:.2f}"


def correr_v2(argv, guion, prepara=None, entrada=None):
    stub_state.reset()
    st = stub_state.state
    st["modo_fisica"] = True
    st["obs_limit"] = 10 ** 9
    if prepara:
        prepara(st)
    puerto.RUTA_BY_ID = BYID
    v2.FuenteTeclado = FuenteFalsa
    v2.es_tty_stdin = lambda: True
    v2.PAUSA_TRAS_PREFLIGHT_S = 0.01
    modulo_brazo.CONEXION_REINTENTO_S = 0.01
    FuenteFalsa.guion = guion
    sys.argv = ["v2_teleop_teclado.py"] + argv
    builtins.input = entrada or (lambda prompt="": print(prompt + "<Enter>") or "")
    buf = io.StringIO()
    rc = None
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = v2.main()
    except SystemExit as e:
        rc = e.code
    finally:
        builtins.input = INPUT_REAL
    return rc, st, buf.getvalue()


@caso("C01 flujo completo con reintento de conexión y pausa al salir")
def _():
    guion = [Comando(deltas={"wrist_flex": 1.0})] * 5
    rc, st, salida = correr_v2([], guion,
                               prepara=lambda st: st.update({"connect_fail_veces": 1}))
    assert rc == 0, f"rc={rc}\n{salida}"
    assert "reintentando" in salida, "no reportó el reintento de conexión"
    assert st["connect_called"] == 2, st["connect_called"]
    assert st["connect_calibrate_arg"] is False
    assert "norm mode" in salida, "falta el diagnóstico de wrist_roll"
    assert "Sostén el brazo y pulsa Enter para desconectar" in salida
    assert "Desconectado" in salida and st["connected"] is False
    assert len(st["acciones"]) == 5


@caso("C02 tras un paro, la salida no pide sostener (torque ya apagado)")
def _():
    guion = [Comando(paro=True), "KI"]
    rc, st, salida = correr_v2([], guion)
    assert rc == 0, f"rc={rc}"
    assert "PARO DE EMERGENCIA" in salida
    assert "Ctrl+C recibido" in salida
    assert "pulsa Enter para desconectar" not in salida, \
        "pidió sostener con el torque ya apagado"
    assert st["connected"] is False


@caso("C03 sin TTY aborta antes de tocar el hardware")
def _():
    stub_state.reset()
    st = stub_state.state
    puerto.RUTA_BY_ID = BYID
    v2.es_tty_stdin = lambda: False
    sys.argv = ["v2_teleop_teclado.py"]
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        rc = v2.main()
    assert rc == 1
    assert "terminal interactiva" in buf.getvalue()
    assert st["connect_called"] == 0, "conectó sin TTY"


@caso("C04 --paso y --hz fuera de rango rechazados por argparse")
def _():
    rc, st, salida = correr_v2(["--paso", "9"], [])
    assert rc == 2, f"rc={rc}"
    rc, st, salida = correr_v2(["--hz", "50"], [])
    assert rc == 2, f"rc={rc}"


@caso("C05 servo en error aborta antes de conectar")
def _():
    rc, st, salida = correr_v2([], [], prepara=lambda st: st["ping_err"].update({4: 4}))
    assert rc == 1
    assert "sobretemperatura" in salida
    assert st["connect_called"] == 0


@caso("C06 transitorio en la lectura inicial se reintenta y arranca")
def _():
    guion = [Comando(deltas={"wrist_flex": 1.0})] * 3
    rc, st, salida = correr_v2([], guion,
                               prepara=lambda st: st["obs_fail_at"].update({1}))
    assert rc == 0, f"rc={rc}\n{salida}"
    assert "Fallo leyendo posiciones (1/3)" in salida
    assert len(st["acciones"]) == 3


# ---------------------------------------------------------------------------
# D) láser (Fase 1, paso 2): la DECISIÓN vive en bucle_control, con hub falso
# ---------------------------------------------------------------------------

class HubFalso:
    """Doble mínimo del HiloEsp32 visto desde el núcleo: registra cada
    set_laser y set_paro en orden. El núcleo solo llama la API (nunca I/O)."""

    def __init__(self):
        self.llamadas = []  # set_laser: valores recibidos, en orden
        self.paros = []     # set_paro (LED de paro, hub v2), en orden

    def set_laser(self, encendido):
        self.llamadas.append(encendido)

    def set_paro(self, activo):
        self.paros.append(activo)


@caso("D01 el deseo se reafirma en CADA tick (una llamada por tick), no solo al cambiar")
def _():
    # 10 ticks pidiendo láser SIN cambios de estado: si el núcleo llamara
    # solo "al cambiar", habría 1 llamada y la intención caducaría en el
    # hub real (TTL 2 s) en pleno uso.
    hub = HubFalso()
    pasos = [Comando(deltas={"shoulder_pan": 1.0}, laser=True)] * 10
    correr_bucle(pasos, hub=hub)
    # 10 ticks con láser + el OFF explícito del tick de salir
    assert len(hub.llamadas) == 11, f"llamadas: {len(hub.llamadas)} (¿no es por-tick?)"
    assert hub.llamadas[:10] == [True] * 10, hub.llamadas
    assert all(isinstance(v, bool) for v in hub.llamadas), \
        f"el núcleo debe pasar bool puro: {hub.llamadas}"


@caso("D02 AND contra el paro: paro ⇒ OFF aunque la fuente siga pidiendo ON")
def _():
    hub = HubFalso()
    pasos = ([Comando(laser=True)] * 3
             # fuente maliciosa/rota: pide láser EN el mismo comando del paro
             + [Comando(paro=True, laser=True)]
             + [Comando(laser=True)] * 3
             + [Comando(rearmar=True, laser=True)]
             + [Comando(laser=True)] * 2)
    _, salida = correr_bucle(pasos, hub=hub)
    assert "PARO DE EMERGENCIA" in salida
    esperado = ([True] * 3      # antes del paro
                + [False]       # el TICK del paro ya manda OFF
                + [False] * 3   # en paro: OFF pida lo que pida la fuente
                + [True]        # tick del rearme: paro resuelto ANTES de decidir
                + [True] * 2    # tras el rearme
                + [False])      # OFF explícito al salir
    assert hub.llamadas == esperado, f"\n  esperado: {esperado}\n  real:     {hub.llamadas}"


@caso("D03 hub=None: el láser en los comandos no rompe nada (V1/V2 intactos)")
def _():
    pasos = [Comando(deltas={"shoulder_pan": 1.0}, laser=True)] * 5
    st, salida = correr_bucle(pasos)  # sin hub
    assert len(st["acciones"]) == 5, "el control debía seguir normal sin hub"
    assert "láser" not in salida.lower() and "laser" not in salida.lower(), salida


@caso("D04 salir manda OFF explícito aunque el comando de salir pida ON")
def _():
    hub = HubFalso()
    pasos = ([Comando(laser=True)] * 2
             + [Comando(salir=True, laser=True)])  # salir con ON pedido
    correr_bucle(pasos, hub=hub)
    assert hub.llamadas == [True, True, False], hub.llamadas


@caso("D05 rama de fallo del bus: el láser se sigue reafirmando; el paro ahí también apaga")
def _():
    # (a) fallos transitorios de lectura con láser pedido: el láser NO se
    # apaga por un bus caído (dispositivo aparte) — se reafirma en la rama
    # de fallo y la intención nunca caduca.
    hub = HubFalso()
    pasos = [Comando(laser=True)] * 6
    _, salida = correr_bucle(pasos, hub=hub,
                             prepara=lambda st: st["obs_fail_at"].update({3, 4}))
    assert "Fallo de lectura" in salida, salida
    assert hub.llamadas == [True] * 6 + [False], \
        f"debía reafirmar True también en los ticks de fallo: {hub.llamadas}"
    # (b) un PARO llegado DURANTE el fallo del bus apaga el láser en ese
    # mismo tick (el paro manda incluso sin bus).
    hub = HubFalso()
    pasos = ([Comando(laser=True)]
             + [Comando(paro=True, laser=True)]
             + [Comando(laser=True)] * 2)
    _, salida = correr_bucle(pasos, hub=hub,
                             prepara=lambda st: st["obs_fail_at"].update({3}))
    assert "PARO DE EMERGENCIA" in salida, salida
    assert hub.llamadas == [True, False, False, False, False], \
        f"el paro en la rama de fallo debía apagar: {hub.llamadas}"


@caso("D07 set_paro en CADA tick con el paro FINAL: paro⇒ON, rearme⇒OFF")
def _():
    # LED de paro del hub v2: el núcleo reafirma el paro latcheado por el
    # mismo camino que el láser. El tick del paro ya manda True; el tick
    # del rearme (paro resuelto ANTES de comandar_hub) ya manda False.
    hub = HubFalso()
    pasos = ([Comando()] * 2
             + [Comando(paro=True)]
             + [Comando()] * 2
             + [Comando(rearmar=True)]
             + [Comando()] * 2)
    st, salida = correr_bucle(pasos, hub=hub)
    assert "PARO DE EMERGENCIA" in salida and "Rearmado" in salida
    esperado = ([False] * 2      # antes del paro
                + [True]         # el TICK del paro
                + [True] * 2     # paro latcheado
                + [False]        # el TICK del rearme (paro ya resuelto)
                + [False] * 2)   # tras el rearme
    assert hub.paros == esperado, f"\n  esperado: {esperado}\n  real:     {hub.paros}"
    # una llamada POR tick (sin extra en el tick de salir: ahí solo va el
    # OFF explícito del láser) y siempre bool puro
    assert len(hub.paros) == len(pasos), (len(hub.paros), len(pasos))
    assert all(v is True or v is False for v in hub.paros), hub.paros


@caso("D06 laser no-bool (1, 'ON', 0) llega al hub coaccionado a bool puro")
def _():
    hub = HubFalso()
    pasos = [Comando(laser=1), Comando(laser="ON"), Comando(laser=0)]
    correr_bucle(pasos, hub=hub)
    assert hub.llamadas == [True, True, False, False], hub.llamadas
    assert all(v is True or v is False for v in hub.llamadas), \
        f"valores no-bool colándose al hub: {hub.llamadas}"


# ---------------------------------------------------------------------------
print()
print(f"{len(PASADAS)}/{len(PASADAS) + len(FALLAS)} casos PASS")
if FALLAS:
    print("FALLIDOS:")
    for f in FALLAS:
        print("  -", f)
    sys.exit(1)
