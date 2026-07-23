"""Banco de pruebas de humo de la V1 en Windows, con stubs de lerobot y scservo_sdk.

Ejecuta v1_monitor.main() de verdad (argparse, preflight, conexión, pausas de
Enter, bucle, vitales, Ctrl+C simulado, guardado del JSON) y verifica cada
escenario, incluidos los caminos de fallo.
"""

import builtins
import contextlib
import io
import json
import os
import sys
import traceback

SCRATCH = os.path.dirname(os.path.abspath(__file__))
STUBS = os.path.join(SCRATCH, "stubs")
PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, STUBS)
sys.path.insert(0, PROJ)

import stub_state

# Directorio by-id falso con la placa del follower
BYID = os.path.join(SCRATCH, "by-id")
BYID_VACIO = os.path.join(SCRATCH, "by-id-vacio")
BYID_OTRO = os.path.join(SCRATCH, "by-id-otro")
for d in (BYID, BYID_VACIO, BYID_OTRO):
    os.makedirs(d, exist_ok=True)
open(os.path.join(BYID, "usb-1a86_USB_Single_Serial_5AAF219006-if00"), "w").close()
open(os.path.join(BYID_OTRO, "usb-1a86_USB_Single_Serial_5AAF219633-if00"), "w").close()

import puerto
import v1_monitor
from config import MOTORES

INPUT_REAL = builtins.input
RESULTADOS = []


class TtyStringIO(io.StringIO):
    """Buffer que se hace pasar por terminal (para probar el modo bloque)."""

    def isatty(self):
        return True


def input_auto_enter(prompt=""):
    print(prompt, end="")
    print("<Enter>")
    return ""


def hacer_input_interrumpe_primero():
    llamadas = {"n": 0}

    def _input(prompt=""):
        llamadas["n"] += 1
        print(prompt, end="")
        if llamadas["n"] == 1:
            print("<Ctrl+C>")
            raise KeyboardInterrupt
        print("<Enter>")
        return ""

    return _input


def input_eof(prompt=""):
    print(prompt, end="")
    print("<EOF>")
    raise EOFError


def escenario(nombre, argv, byid=BYID, prepara=None, espera_rc=0,
              contiene=(), no_contiene=(), chequea=None,
              tty=False, entrada=input_auto_enter):
    stub_state.reset()
    puerto.RUTA_BY_ID = byid
    v1_monitor.PAUSA_SIN_TTY_S = 0.05  # acelerar el camino sin stdin interactivo
    if prepara:
        prepara(stub_state.state)
    outdir = os.path.join(SCRATCH, "salidas", nombre.replace(" ", "_"))
    os.makedirs(outdir, exist_ok=True)
    os.chdir(outdir)
    # El JSON va anclado al directorio del código; en pruebas lo desviamos aquí
    v1_monitor.ARCHIVO_RANGOS = os.path.join(outdir, "rangos_observados.json")
    if os.path.exists(v1_monitor.ARCHIVO_RANGOS):
        os.remove(v1_monitor.ARCHIVO_RANGOS)
    sys.argv = ["v1_monitor.py"] + argv
    builtins.input = entrada

    buf = TtyStringIO() if tty else io.StringIO()
    rc = None
    excepcion = None
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = v1_monitor.main()
    except SystemExit as e:
        rc = e.code
    except BaseException as e:
        excepcion = e
    finally:
        builtins.input = INPUT_REAL
    salida = buf.getvalue()

    fallos = []
    if excepcion is not None:
        fallos.append(f"excepción no manejada: {type(excepcion).__name__}: {excepcion}")
        fallos.append("".join(traceback.format_exception(excepcion)))
    if rc != espera_rc:
        fallos.append(f"rc={rc}, esperado {espera_rc}")
    for texto in contiene:
        if texto not in salida:
            fallos.append(f"falta en la salida: {texto!r}")
    for texto in no_contiene:
        if texto in salida:
            fallos.append(f"NO debía aparecer: {texto!r}")
    if chequea and not fallos:
        try:
            chequea(stub_state.state, salida, outdir)
        except AssertionError as e:
            fallos.append(f"chequeo extra: {e}")

    RESULTADOS.append((nombre, fallos, salida))
    print(("PASS " if not fallos else "FAIL ") + nombre)
    for f in fallos:
        print("   - " + f)


def chequea_normal(st, salida, outdir):
    ruta = os.path.join(outdir, "rangos_observados.json")
    assert os.path.exists(ruta), "no se escribió rangos_observados.json"
    with open(ruta, encoding="utf-8") as f:
        rangos = json.load(f)
    assert sorted(rangos) == sorted(MOTORES), f"claves del JSON: {sorted(rangos)}"
    for m, r in rangos.items():
        assert r["min"] <= r["max"], f"{m}: min>max"
    assert st["connect_called"] == 1
    assert st["connect_calibrate_arg"] is False, "connect debe llamarse con calibrate=False"
    assert st["torque_off"] is True, "no se apagó el torque"
    assert st["connected"] is False, "no se desconectó"
    assert st["ping_called"] == [1, 2, 3, 4, 5, 6], f"pings: {st['ping_called']}"


def chequea_sin_preflight(st, salida, outdir):
    assert st["ping_called"] == [], "no debía hacer ping con --sin-preflight"
    assert st["connected"] is False


def chequea_aborta_sin_conectar(st, salida, outdir):
    assert st["connect_called"] == 0, "NO debía conectar con un servo en error"


def chequea_desconecta(st, salida, outdir):
    assert st["connected"] is False, "no se desconectó tras el error"


# --- Escenarios ---

escenario(
    "01 flujo normal --plano",
    ["--plano", "--hz", "50"],
    contiene=["Preflight OK", "cortar el torque", "Torque DESACTIVADO",
              "[vitales] vitales del bus: 12.1-12.1V", "Ctrl+C recibido",
              "Desconectado", "Rangos observados", "Guardado en"],
    chequea=chequea_normal,
)

escenario(
    "02 flujo normal modo bloque (tty)",
    ["--hz", "50"],
    tty=True,
    contiene=["Muestra", "vitales del bus", "Preflight OK", "Rangos observados"],
    no_contiene=["stdout no es un terminal"],
    chequea=chequea_normal,
)

escenario(
    "03 sin tty el modo bloque cae a --plano",
    ["--hz", "50"],
    contiene=["stdout no es un terminal", "[vitales]"],
    chequea=chequea_normal,
)

escenario(
    "04 servo con err de voltaje",
    ["--hz", "50"],
    prepara=lambda st: st["ping_err"].update({2: 1}),
    espera_rc=1,
    contiene=["ALARMA DE VOLTAJE", "Preflight NO superado", "Se aborta por seguridad"],
    no_contiene=["Conectando"],
    chequea=chequea_aborta_sin_conectar,
)

escenario(
    "05 servo que no responde",
    ["--hz", "50"],
    prepara=lambda st: st["ping_fail"].add(3),
    espera_rc=1,
    contiene=["NO RESPONDE", "OTRO proceso", "Se aborta por seguridad"],
    chequea=chequea_aborta_sin_conectar,
)

escenario(
    "06 --sin-preflight omite el chequeo",
    ["--plano", "--hz", "50", "--sin-preflight"],
    contiene=["preflight OMITIDO", "Rangos observados"],
    no_contiene=["Preflight OK"],
    chequea=chequea_sin_preflight,
)

escenario(
    "07 bus sin disable_torque ni sync_read (diagnóstico)",
    ["--plano", "--hz", "50"],
    prepara=lambda st: st.update({"bus_no_disable": True}),
    contiene=["no se pudo desactivar el torque de forma confirmada",
              "SIGUE SOSTENIENDO EL BRAZO", "torque_enabled",
              "vigilancia de voltaje/temp en caliente no disponible",
              "Sostén el brazo y pulsa Enter para desconectar",
              "Rangos observados"],
)

escenario(
    "08 robot sin atributo bus (diagnóstico)",
    ["--plano", "--hz", "50"],
    prepara=lambda st: st.update({"no_bus": True}),
    contiene=["no tiene atributo 'bus'", "Rangos observados"],
)

escenario(
    "09 observación sin una clave",
    ["--plano", "--hz", "50"],
    prepara=lambda st: st.update({"missing_key": "wrist_roll"}),
    espera_rc=1,
    contiene=["ERROR durante el monitoreo", "wrist_roll.pos",
              "fallos de lectura consecutivos",
              "No se llegó a leer ninguna posición"],
    chequea=chequea_desconecta,
)

escenario(
    "10 disconnect lanza excepción",
    ["--plano", "--hz", "50"],
    prepara=lambda st: st.update({"disconnect_raises": True}),
    espera_rc=0,
    contiene=["error al desconectar", "corta la alimentación de 12V", "Guardado en"],
)

escenario(
    "11 --con-torque no toca el torque y avisa al salir",
    ["--plano", "--hz", "50", "--con-torque"],
    contiene=["Torque intacto", "el brazo puede CAER",
              "Sostén el brazo y pulsa Enter para desconectar"],
    chequea=lambda st, s, o: (_ for _ in ()).throw(
        AssertionError("apagó el torque con --con-torque"))
        if st["torque_off"] else None,
)

escenario(
    "12 sin dispositivos serie",
    ["--hz", "50"],
    byid=BYID_VACIO,
    espera_rc=1,
    contiene=["ERROR resolviendo el puerto", "ningún dispositivo serie"],
)

escenario(
    "13 serial equivocado (solo la placa del leader)",
    ["--hz", "50"],
    byid=BYID_OTRO,
    espera_rc=1,
    contiene=["ERROR resolviendo el puerto", "5AAF219633"],
)

escenario(
    "14 hz inválido rechazado por argparse",
    ["--hz", "0"],
    espera_rc=2,
)

escenario(
    "15 Ctrl+C en la pausa del torque sale limpio",
    ["--plano", "--hz", "50"],
    entrada=hacer_input_interrumpe_primero(),
    espera_rc=0,
    contiene=["Ctrl+C recibido", "el brazo puede CAER",
              "Sostén el brazo y pulsa Enter para desconectar",
              "No se llegó a leer ninguna posición"],
    chequea=chequea_desconecta,
)

escenario(
    "16 stdin no interactivo usa pausa temporizada",
    ["--plano", "--hz", "50"],
    entrada=input_eof,
    contiene=["stdin no interactivo", "Torque DESACTIVADO", "Rangos observados"],
    chequea=chequea_normal,
)

escenario(
    "17 fallo transitorio de lectura se reintenta",
    ["--plano", "--hz", "50"],
    prepara=lambda st: st["obs_fail_at"].update({3, 7}),
    espera_rc=0,
    contiene=["Fallo de lectura (1/3)", "paquete perdido simulado",
              "Rangos observados"],
    no_contiene=["ERROR durante el monitoreo"],
)

escenario(
    "18 voltaje bajo dispara ALERTA sin abortar",
    ["--plano", "--hz", "50"],
    prepara=lambda st: st.update({"vitales_volt_raw": 51}),
    espera_rc=0,
    contiene=["ALERTA", "5.1V", "fuente de 12V", "Rangos observados"],
)

escenario(
    "19 excepción a mitad de connect limpia el bus",
    ["--hz", "50"],
    prepara=lambda st: st.update({"connect_raises": True}),
    espera_rc=1,
    contiene=["ERROR al conectar", "fallo simulado a mitad de connect",
              "Limpieza: puerto cerrado y torque apagado"],
    chequea=chequea_desconecta,
)

# --- Resumen ---
print()
fallidos = [n for n, f, _ in RESULTADOS if f]
print(f"{len(RESULTADOS) - len(fallidos)}/{len(RESULTADOS)} escenarios PASS")
if fallidos:
    print("FALLIDOS:", ", ".join(fallidos))
    sys.exit(1)
