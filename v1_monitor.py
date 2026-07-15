#!/usr/bin/env python
"""V1 — Monitor de SOLO LECTURA del brazo follower SO-ARM101.

NO envía ninguna acción (no hay código que lo haga en esta versión): solo
imprime las 6 posiciones a ~10 Hz y registra el mín/máx observado por
articulación. Al salir con Ctrl+C desconecta limpio (torque off) y escribe
`rangos_observados.json`, base para los límites y pasos de la V2.

Uso (laptop Linux, entorno conda `lerobot`):
    python v1_monitor.py                 # modo normal (redibuja un bloque)
    python v1_monitor.py --plano         # una línea por muestra (para pegar la salida)
    python v1_monitor.py --hz 5
    python v1_monitor.py --sin-preflight # omite el chequeo de servos (solo si el
                                         # chequeo en sí falla; pega el error al chat)
    python v1_monitor.py --con-torque    # no intenta apagar el torque
"""

import argparse
import json
import sys
import time
import traceback

from config import (
    ARCHIVO_RANGOS,
    FRECUENCIA_MONITOR_HZ,
    ID_CALIBRACION,
    MOTORES,
    SERIAL_PLACA_FOLLOWER,
)
from puerto import resolver_puerto

# Líneas del bloque redibujado: 2 de encabezado + una por motor.
_LINEAS_BLOQUE = 2 + len(MOTORES)


def parsear_argumentos() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Monitor de solo lectura del follower SO-ARM101 (V1).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--hz", type=float, default=FRECUENCIA_MONITOR_HZ,
                   help="frecuencia de muestreo (0.5 a 50)")
    p.add_argument("--plano", action="store_true",
                   help="imprime una línea por muestra en vez de redibujar "
                        "(ideal para copiar/pegar la salida)")
    p.add_argument("--sin-preflight", dest="sin_preflight", action="store_true",
                   help="omite el chequeo previo de servos con scservo_sdk")
    p.add_argument("--con-torque", dest="con_torque", action="store_true",
                   help="no intenta apagar el torque (el brazo sostiene su posición "
                        "y no podrás moverlo a mano)")
    args = p.parse_args()
    if not (0.5 <= args.hz <= 50):
        p.error("--hz debe estar entre 0.5 y 50")
    return args


def imprimir_bloque(pos: dict, rangos: dict, n: int, primera: bool) -> None:
    partes = []
    if not primera:
        partes.append(f"\x1b[{_LINEAS_BLOQUE}A")  # subir el cursor para redibujar
    partes.append(f"\x1b[2KMuestra {n} | mueve el brazo a mano | Ctrl+C: salir y guardar rangos\n")
    partes.append(f"\x1b[2K{'articulación':<15}{'pos':>10}{'mín':>10}{'máx':>10}\n")
    for motor in MOTORES:
        r = rangos[motor]
        partes.append(
            f"\x1b[2K{motor:<15}{pos[motor]:>10.2f}{r['min']:>10.2f}{r['max']:>10.2f}\n"
        )
    sys.stdout.write("".join(partes))
    sys.stdout.flush()


def bucle_monitor(brazo, args: argparse.Namespace, rangos: dict) -> None:
    periodo = 1.0 / args.hz
    n = 0
    proximo = time.monotonic()
    while True:
        pos = brazo.leer_posiciones()
        for motor, valor in pos.items():
            r = rangos.setdefault(motor, {"min": valor, "max": valor})
            r["min"] = min(r["min"], valor)
            r["max"] = max(r["max"], valor)
        n += 1

        if args.plano:
            linea = "  ".join(f"{m}={pos[m]:8.2f}" for m in MOTORES)
            print(f"[{n:5d}] {linea}")
        else:
            imprimir_bloque(pos, rangos, n, primera=(n == 1))

        proximo += periodo
        restante = proximo - time.monotonic()
        if restante > 0:
            time.sleep(restante)
        else:
            proximo = time.monotonic()  # no acumular atraso si una lectura tardó


def guardar_y_resumir(rangos: dict) -> None:
    if not rangos:
        print("No se llegó a leer ninguna posición: no se escribe el archivo de rangos.")
        return
    with open(ARCHIVO_RANGOS, "w", encoding="utf-8") as f:
        json.dump(rangos, f, indent=2, ensure_ascii=False)

    print("\n=== Rangos observados (unidades normalizadas de LeRobot) ===")
    print(f"{'articulación':<15}{'mín':>10}{'máx':>10}{'amplitud':>10}")
    for motor in MOTORES:
        if motor not in rangos:
            continue
        r = rangos[motor]
        print(f"{motor:<15}{r['min']:>10.2f}{r['max']:>10.2f}{r['max'] - r['min']:>10.2f}")
    print(f"\nGuardado en {ARCHIVO_RANGOS}.")
    print("Para que sirva de base a la V2: mueve cada articulación hasta sus topes")
    print("durante el monitoreo y pega esta salida completa en el chat.")


def main() -> int:
    args = parsear_argumentos()

    print("=" * 70)
    print("V1 — Monitor de SOLO LECTURA del follower SO-ARM101 (no envía acciones)")
    print("SEGURIDAD: follower a 12V | NUNCA conectar/desconectar servos con corriente")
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
            print("(Si el fallo es del propio chequeo y no del brazo, reintenta con")
            print(" --sin-preflight y pega el error en el chat.)")
            return 1

    # Import tardío de LeRobot: da un mensaje claro si falta el entorno.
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
        return 1
    except Exception:
        print("ERROR al conectar:")
        traceback.print_exc()
        print("Pega este error en el chat para iterar.")
        return 1
    print("Conectado.")

    rangos: dict = {}
    codigo_salida = 0
    try:
        if args.con_torque:
            print("Torque intacto (--con-torque): el brazo sostiene su posición.")
        else:
            print("Intentando desactivar el torque para que muevas el brazo a mano...")
            print("⚠ SOSTÉN EL BRAZO: sin torque puede caer por gravedad.")
            ok, detalle = brazo.intentar_desactivar_torque()
            if ok:
                print(f"Torque DESACTIVADO vía {detalle}. Ya puedes mover el brazo a mano.")
            else:
                print("No se pudo desactivar el torque; el monitor sigue en solo lectura")
                print("(el brazo quedará sosteniendo su posición).")
                print(f"Detalle para iterar: {detalle}")
        print()
        bucle_monitor(brazo, args, rangos)
    except KeyboardInterrupt:
        print("\nCtrl+C recibido: cerrando...")
    except Exception:
        codigo_salida = 1
        print("\nERROR durante el monitoreo:")
        traceback.print_exc()
        print("Pega este error en el chat para iterar.")
    finally:
        try:
            brazo.desconectar()
            print("Desconectado (torque apagado por disable_torque_on_disconnect).")
        except Exception as e:
            print(f"AVISO: error al desconectar: {type(e).__name__}: {e}")
            print("Si el brazo quedó con torque, corta la alimentación de 12V con cuidado.")
        try:
            guardar_y_resumir(rangos)
        except Exception as e:
            print(f"AVISO: no se pudo guardar {ARCHIVO_RANGOS}: {e}")
            if rangos:
                print("Rangos observados:", json.dumps(rangos, ensure_ascii=False))
    return codigo_salida


if __name__ == "__main__":
    sys.exit(main())
