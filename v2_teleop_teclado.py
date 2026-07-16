#!/usr/bin/env python
"""V2 — Control por TECLADO del brazo follower SO-ARM101.

Mueve las articulaciones con incrementos pequeños sobre un objetivo interno,
con clamp a los límites reales observados en V1 (margen del 5%), correa que
impide que el objetivo se adelante a la posición real, max_relative_target
de LeRobot como capa extra, PARO de emergencia (ESPACIO) y cierre limpio.

wrist_roll es rotación continua (excluida de la calibración): va sin clamp
duro, con paso reducido, acotada por la correa. Su escala real se confirma
en la primera prueba (el arranque imprime su norm mode).

Uso (laptop Linux, entorno conda `lerobot`, terminal interactiva):
    python v2_teleop_teclado.py
    python v2_teleop_teclado.py --paso 0.5 --hz 15
    python v2_teleop_teclado.py --sin-preflight
"""

import argparse
import signal
import sys
import time
import traceback

from config import (
    CORREA_MAX,
    FRECUENCIA_CONTROL_HZ,
    ID_CALIBRACION,
    LIMITES,
    MAX_RELATIVE_TARGET,
    MOTORES,
    PASO_FACTOR,
    PASO_INICIAL,
    PASO_MAX,
    PASO_MIN,
    PAUSA_TRAS_PREFLIGHT_S,
    SERIAL_PLACA_FOLLOWER,
)
from nucleo import bucle_control, limpiar_conexion_fallida, pausa_para_sostener
from puerto import resolver_puerto
from teclado import AYUDA_TECLAS, FuenteTeclado


def es_tty_stdin() -> bool:
    return sys.stdin.isatty()


def parsear_argumentos() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Control por teclado del follower SO-ARM101 (V2).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--hz", type=float, default=FRECUENCIA_CONTROL_HZ,
                   help="frecuencia del bucle de control (5 a 30)")
    p.add_argument("--paso", type=float, default=PASO_INICIAL,
                   help=f"incremento inicial por pulsación "
                        f"({PASO_MIN} a {PASO_MAX}; ajustable con 1/2)")
    p.add_argument("--sin-preflight", dest="sin_preflight", action="store_true",
                   help="omite el chequeo previo de servos con scservo_sdk")
    args = p.parse_args()
    if not (5 <= args.hz <= 30):
        p.error("--hz debe estar entre 5 y 30")
    if not (PASO_MIN <= args.paso <= PASO_MAX):
        p.error(f"--paso debe estar entre {PASO_MIN} y {PASO_MAX}")
    return args


def imprimir_configuracion(brazo, args: argparse.Namespace) -> None:
    print("Límites efectivos (rango observado en V1, margen del 5% hacia el centro):")
    for motor in MOTORES:
        lim = LIMITES.get(motor)
        if lim:
            print(f"  {motor:<15}{lim[0]:>9.2f} .. {lim[1]:>9.2f}")
        else:
            factor = PASO_FACTOR.get(motor, 1.0)
            print(f"  {motor:<15} sin clamp duro (correa ±{CORREA_MAX:.0f}, "
                  f"paso x{factor})")
    print(f"Paso inicial: {args.paso} | correa: ±{CORREA_MAX} | "
          f"max_relative_target: {MAX_RELATIVE_TARGET} | {args.hz:.0f} Hz")
    print(f"Diagnóstico wrist_roll norm mode: {brazo.describir_norm_mode('wrist_roll')}")
    print("(pega esa línea en el chat junto con lo que gire wrist_roll en la prueba)")
    print()
    print(AYUDA_TECLAS)
    print()
    print("⚠ RECUERDA: ESPACIO corta el torque y el brazo queda SUELTO (cae por")
    print("  gravedad). Haz la primera prueba de paro con el brazo en posición")
    print("  baja/plegada o sosteniéndolo con la otra mano.")
    print()


def main() -> int:
    args = parsear_argumentos()

    print("=" * 70)
    print("V2 — Control por TECLADO del follower SO-ARM101 (mueve el brazo REAL)")
    print("SEGURIDAD: follower a 12V | NUNCA conectar/desconectar servos con corriente")
    print("Despeja el área alrededor del brazo antes de empezar.")
    print("=" * 70)

    if not es_tty_stdin():
        print("ERROR: la V2 necesita una terminal interactiva (TTY) para leer el")
        print("teclado. Ejecútala directamente en la sesión SSH, sin redirigir stdin.")
        return 1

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
            print("(Si el fallo es del propio chequeo y no del brazo, reintenta con")
            print(" --sin-preflight y pega el error en el chat.)")
            return 1
        time.sleep(PAUSA_TRAS_PREFLIGHT_S)  # dejar el puerto bien liberado

    try:
        from brazo import BrazoFollower
    except ImportError as e:
        print(f"ERROR importando LeRobot: {e}")
        print("¿Está activado el entorno?  ->  conda activate lerobot")
        return 1
    try:
        import lerobot
        print(f"LeRobot {getattr(lerobot, '__version__', '?')} | id calibración: {ID_CALIBRACION}")
    except Exception:
        pass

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
        print("Pega este error en el chat para iterar.")
        return 1
    # Desde aquí el torque está ACTIVO: todo va dentro del try para que un
    # Ctrl+C en cualquier punto pase por la limpieza del finally.
    codigo_salida = 0
    try:
        print("Conectado. El brazo mantiene su posición (torque ACTIVO); el objetivo")
        print("inicial es la posición actual, así que no habrá ningún salto.")
        print()
        imprimir_configuracion(brazo, args)
        with FuenteTeclado(paso=args.paso) as fuente:
            bucle_control(brazo, fuente, hz=args.hz)
    except KeyboardInterrupt:
        print("\nCtrl+C recibido: cerrando...")
    except Exception:
        codigo_salida = 1
        print("\nERROR durante el control:")
        traceback.print_exc()
        print("Pega este error en el chat para iterar.")
    finally:
        # Ignorar Ctrl+C durante la limpieza (dejaría el torque a medias).
        try:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        except (ValueError, OSError):
            pass
        if brazo.conectado and brazo.torque_probablemente_activo:
            print("⚠ Al desconectar se apaga el torque y el brazo puede CAER.")
            try:
                pausa_para_sostener("  Sostén el brazo y pulsa Enter para desconectar... ")
            except KeyboardInterrupt:
                pass
        try:
            brazo.desconectar()
            print("Desconectado (torque apagado por disable_torque_on_disconnect).")
        except BaseException as e:
            print(f"AVISO: error al desconectar: {type(e).__name__}: {e}")
            print("Si el brazo quedó rígido (con torque): sosténlo con una mano y")
            print("entonces corta la alimentación de 12V (al cortarla, el brazo cae).")
    return codigo_salida


if __name__ == "__main__":
    sys.exit(main())
