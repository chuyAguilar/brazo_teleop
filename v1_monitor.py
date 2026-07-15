#!/usr/bin/env python
"""V1 — Monitor de SOLO LECTURA del brazo follower SO-ARM101.

NO envía ninguna acción (no hay código que lo haga en esta versión): solo
imprime las 6 posiciones a ~10 Hz y registra el mín/máx observado por
articulación. Al salir con Ctrl+C desconecta limpio (torque off) y escribe
`rangos_observados.json` junto al código, base para los límites de la V2.

El err de los servos se verifica en el preflight (antes de conectar);
durante el monitoreo se vigilan voltaje y temperatura por el bus si la
instalación lo permite (se reporta si no).

Uso (laptop Linux, entorno conda `lerobot`):
    python v1_monitor.py                 # modo normal (redibuja un bloque)
    python v1_monitor.py --plano --hz 2  # una línea por muestra (para pegar la salida)
    python v1_monitor.py --sin-preflight # omite el chequeo de servos (solo si el
                                         # chequeo en sí falla; pega el error al chat)
    python v1_monitor.py --con-torque    # no intenta apagar el torque
"""

import argparse
import json
import signal
import sys
import time
import traceback

from config import (
    ARCHIVO_RANGOS,
    FALLOS_LECTURA_MAX,
    FRECUENCIA_MONITOR_HZ,
    ID_CALIBRACION,
    MOTORES,
    PAUSA_SIN_TTY_S,
    SERIAL_PLACA_FOLLOWER,
    TEMP_MAX_C,
    VITALES_CADA_MUESTRAS,
    VOLTAJE_MAX_V,
    VOLTAJE_MIN_V,
)
from puerto import resolver_puerto

# Líneas del bloque redibujado: 3 de encabezado + una por motor.
_LINEAS_BLOQUE = 3 + len(MOTORES)


def parsear_argumentos() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Monitor de solo lectura del follower SO-ARM101 (V1).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--hz", type=float, default=FRECUENCIA_MONITOR_HZ,
                   help="frecuencia de muestreo (0.5 a 50)")
    p.add_argument("--plano", action="store_true",
                   help="imprime una línea por muestra en vez de redibujar "
                        "(ideal para copiar/pegar la salida; combina bien con --hz 2)")
    p.add_argument("--sin-preflight", dest="sin_preflight", action="store_true",
                   help="omite el chequeo previo de servos con scservo_sdk")
    p.add_argument("--con-torque", dest="con_torque", action="store_true",
                   help="no intenta apagar el torque (el brazo sostiene su posición "
                        "y no podrás moverlo a mano)")
    args = p.parse_args()
    if not (0.5 <= args.hz <= 50):
        p.error("--hz debe estar entre 0.5 y 50")
    return args


def pausa_para_sostener(mensaje: str) -> None:
    """Pausa BLOQUEANTE antes de una acción que puede dejar caer el brazo.

    Con terminal interactiva espera Enter; sin ella (stdin redirigido),
    espera unos segundos anunciándolo. Un Ctrl+C aquí propaga
    KeyboardInterrupt y lo maneja quien llama.
    """
    try:
        input(mensaje)
    except EOFError:
        print(f"  (stdin no interactivo: continuando en {PAUSA_SIN_TTY_S:.0f} s, "
              "sostén el brazo)")
        time.sleep(PAUSA_SIN_TTY_S)


def formatear_vitales(vitales: dict) -> tuple[str, list[str]]:
    """Devuelve (línea de estado resumida, lista de alertas)."""
    voltajes = [v for v, _ in vitales.values() if v is not None]
    temps = [t for _, t in vitales.values() if t is not None]
    partes = []
    if voltajes:
        partes.append(f"{min(voltajes):.1f}-{max(voltajes):.1f}V")
    if temps:
        partes.append(f"temp máx {max(temps):.0f}°C")
    linea = "vitales del bus: " + (", ".join(partes) if partes else "sin datos")

    alertas = []
    for motor, (v, t) in vitales.items():
        if v is not None and not (VOLTAJE_MIN_V <= v <= VOLTAJE_MAX_V):
            alertas.append(
                f"⚠ ALERTA {motor}: voltaje {v:.1f}V fuera de "
                f"{VOLTAJE_MIN_V}-{VOLTAJE_MAX_V}V (¿fuente de 12V correcta?)"
            )
        if t is not None and t >= TEMP_MAX_C:
            alertas.append(
                f"⚠ ALERTA {motor}: temperatura {t:.0f}°C ≥ {TEMP_MAX_C}°C "
                "— deja reposar esa articulación"
            )
    return linea, alertas


def imprimir_bloque(pos: dict, rangos: dict, n: int, linea_vitales: str,
                    subir: bool) -> None:
    partes = []
    if subir:
        partes.append(f"\x1b[{_LINEAS_BLOQUE}A")  # subir el cursor para redibujar
    partes.append(f"\x1b[2KMuestra {n} | mueve el brazo a mano | "
                  "Ctrl+C: salir y guardar rangos\n")
    partes.append(f"\x1b[2K{linea_vitales}\n")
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
    fallos_seguidos = 0
    bloque_en_pantalla = False
    linea_vitales = "vitales del bus: (pendiente de primera lectura)"
    vitales_caidos_reportado = False
    alertas_previas: list[str] = []
    proximo = time.monotonic()

    def esperar_siguiente_tick():
        nonlocal proximo
        proximo += periodo
        restante = proximo - time.monotonic()
        if restante > 0:
            time.sleep(restante)
        else:
            proximo = time.monotonic()  # no acumular atraso si una lectura tardó

    while True:
        try:
            pos = brazo.leer_posiciones()
            fallos_seguidos = 0
        except KeyboardInterrupt:
            raise
        except Exception as e:
            fallos_seguidos += 1
            if fallos_seguidos >= FALLOS_LECTURA_MAX:
                print(f"\n{fallos_seguidos} fallos de lectura consecutivos: se aborta.")
                raise
            print(f"⚠ Fallo de lectura ({fallos_seguidos}/{FALLOS_LECTURA_MAX}): "
                  f"{type(e).__name__}: {e} — reintentando...")
            bloque_en_pantalla = False
            esperar_siguiente_tick()
            continue

        for motor, valor in pos.items():
            r = rangos.setdefault(motor, {"min": valor, "max": valor})
            r["min"] = min(r["min"], valor)
            r["max"] = max(r["max"], valor)
        n += 1

        # Vigilancia en caliente de voltaje/temperatura (si el bus lo permite)
        if n == 1 or n % VITALES_CADA_MUESTRAS == 0:
            vitales, detalle = brazo.leer_vitales()
            if vitales is None:
                if not vitales_caidos_reportado:
                    vitales_caidos_reportado = True
                    linea_vitales = ("vitales del bus: NO disponibles "
                                     "(err verificado solo en el preflight)")
                    print(f"Nota: vigilancia de voltaje/temp en caliente no disponible: {detalle}")
                    print("      El err de los servos quedó verificado solo en el preflight.")
                    bloque_en_pantalla = False
            else:
                linea_vitales, alertas = formatear_vitales(vitales)
                if alertas != alertas_previas:
                    for a in alertas:
                        print(a)
                    if alertas:
                        bloque_en_pantalla = False
                    alertas_previas = alertas
                if args.plano:
                    print(f"[vitales] {linea_vitales}")

        if args.plano:
            linea = "  ".join(f"{m}={pos[m]:8.2f}" for m in MOTORES)
            print(f"[{n:5d}] {linea}")
        else:
            imprimir_bloque(pos, rangos, n, linea_vitales, subir=bloque_en_pantalla)
            bloque_en_pantalla = True

        esperar_siguiente_tick()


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
    print(f"\nGuardado en {ARCHIVO_RANGOS}")
    print("Para que sirva de base a la V2: mueve cada articulación hasta sus topes")
    print("durante el monitoreo (wrist_roll no tiene topes: una vuelta suave en cada")
    print("sentido) y pega en el chat esta tabla final (o el JSON).")


def limpiar_conexion_fallida(brazo) -> None:
    """connect() pudo dejar el bus abierto y el torque activado a medias."""
    try:
        brazo.robot.disconnect()
        print("Limpieza: puerto cerrado y torque apagado (disconnect).")
    except Exception as e:
        if "notconnected" in type(e).__name__.lower():
            print("El puerto no llegó a abrirse: no hay nada que limpiar.")
        else:
            print(f"No se pudo limpiar tras el fallo ({type(e).__name__}: {e}).")
            print("Si el brazo quedó rígido (con torque): sosténlo con una mano y")
            print("entonces corta la alimentación de 12V (al cortarla, el brazo cae).")


def main() -> int:
    args = parsear_argumentos()

    if not args.plano and not sys.stdout.isatty():
        args.plano = True
        print("stdout no es un terminal: usando modo --plano.")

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
        limpiar_conexion_fallida(brazo)
        return 1
    except Exception:
        print("ERROR al conectar:")
        traceback.print_exc()
        limpiar_conexion_fallida(brazo)
        print("Pega este error en el chat para iterar.")
        return 1
    print("Conectado.")

    rangos: dict = {}
    codigo_salida = 0
    torque_activo = True  # connect() de LeRobot deja el torque habilitado
    try:
        if args.con_torque:
            print("Torque intacto (--con-torque): el brazo sostiene su posición.")
        else:
            print("⚠ El torque se va a DESACTIVAR: sin torque el brazo cae por gravedad.")
            pausa_para_sostener(
                "  Sostén el brazo y pulsa Enter para cortar el torque "
                "(Ctrl+C para salir)... "
            )
            ok, detalle = brazo.intentar_desactivar_torque()
            if ok:
                torque_activo = False
                print(f"Torque DESACTIVADO vía {detalle}. Ya puedes mover el brazo a mano.")
            else:
                print("⚠ ATENCIÓN: no se pudo desactivar el torque de forma confirmada.")
                print("  El estado del torque es INCIERTO: pudo quedar apagado en PARTE")
                print("  de los motores. SIGUE SOSTENIENDO EL BRAZO hasta comprobar si")
                print("  opone resistencia. El monitor sigue en solo lectura.")
                print(f"  Detalle para iterar: {detalle}")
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
        # Ignorar Ctrl+C durante la limpieza: un segundo Ctrl+C a medias de la
        # desconexión dejaría el torque en estado desconocido y sin guardar rangos.
        try:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
        except (ValueError, OSError):
            pass
        if torque_activo and brazo.conectado:
            print("⚠ Al desconectar se apaga el torque y el brazo puede CAER.")
            try:
                pausa_para_sostener("  Sostén el brazo y pulsa Enter para desconectar... ")
            except KeyboardInterrupt:
                pass  # con SIGINT ignorado no debería ocurrir; desconectar igual
        try:
            brazo.desconectar()
            print("Desconectado (torque apagado por disable_torque_on_disconnect).")
        except BaseException as e:
            print(f"AVISO: error al desconectar: {type(e).__name__}: {e}")
            print("Si el brazo quedó rígido (con torque): sosténlo con una mano y")
            print("entonces corta la alimentación de 12V (al cortarla, el brazo cae).")
        try:
            guardar_y_resumir(rangos)
        except Exception as e:
            print(f"AVISO: no se pudo guardar {ARCHIVO_RANGOS}: {e}")
            if rangos:
                print("Rangos observados:", json.dumps(rangos, ensure_ascii=False))
    return codigo_salida


if __name__ == "__main__":
    sys.exit(main())
