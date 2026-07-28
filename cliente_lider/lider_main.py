#!/usr/bin/env python
"""Cliente ligero del brazo LÍDER (Fase 2) — corre en la máquina del operador.

Lee el líder (SIN torque, se mueve con la mano) a ~30 Hz, normaliza con la
calibración del JSON (fórmula EXACTA de lerobot) y transmite la pose por
WebSocket al servidor de la Jetson, que mueve el follower con TODA la
seguridad del núcleo (clamp, correa, tope de velocidad, PARO, hombre-muerto).

SIN lerobot, SIN torch: solo pyserial + scservo_sdk + websocket-client.

Uso:
    python lider_main.py --url ws://100.80.150.79:8765/ws --token TOKEN
    python lider_main.py --url wss://xxxx.trycloudflare.com/ws  (token por
        variable de entorno BRAZO_TOKEN si no se pasa --token)
    python lider_main.py --solo-leer     (diagnóstico: imprime la pose
        normalizada sin conectarse — para el cross-check con lerobot)

Teclas (Windows): ESPACIO = PARO · X = rearmar · ESC = salir.
En otros sistemas: Ctrl+C para salir (el cierre es limpio igual).

SEGURIDAD: líder a 5V (placa SKU 100011625). El PARO del navegador y de
cualquier espectador sigue funcionando; este cliente es "el controlador".
"""

import argparse
import os
import sys
import time

from bus_lider import BusLider
from normalizacion import RUTA_CALIBRACION_DEFECTO, cargar_calibracion
from puerto_lider import resolver_puerto_lider
from red_lider import RedLider

HZ_DEFECTO = 30.0
REINTENTO_WS_S = 3.0       # espera entre reconexiones al servidor
REINTENTO_ESPECTADOR_S = 5.0   # espera cuando el rol de controlador está tomado
REINTENTO_BUS_S = 2.0      # espera para reabrir el líder tras un replug


def _leer_teclas():
    """Teclas pendientes (Windows, msvcrt). En otros SO devuelve []."""
    try:
        import msvcrt
    except ImportError:
        return []
    teclas = []
    while msvcrt.kbhit():
        teclas.append(msvcrt.getwch())
    return teclas


def _abrir_lider(args, calibracion) -> BusLider:
    puerto = resolver_puerto_lider(args.puerto)
    bus = BusLider(puerto, calibracion)
    bus.abrir()
    print(f"[lider] listo en {puerto}: 6 servos, torque APAGADO, "
          "EEPROM verificada contra el JSON.")
    return bus


def modo_solo_leer(bus: BusLider) -> int:
    """Imprime la pose normalizada a ~5 Hz. Es la herramienta del cross-check
    de aceptación: para una misma pose física, estos números deben ser LOS
    MISMOS que imprime lerobot en la Jetson."""
    print("Modo solo-leer (Ctrl+C para salir). Compara contra lerobot:")
    try:
        while True:
            pose = bus.leer_pose()
            if pose is None:
                linea = "(fallo transitorio de lectura)"
            else:
                linea = "  ".join(f"{m}:{v:7.2f}" for m, v in pose.items())
            print("\r" + linea + " " * 8, end="", flush=True)
            time.sleep(0.2)
    except KeyboardInterrupt:
        print()
        return 0


def bucle_teleop(args, bus: BusLider, calibracion) -> int:
    periodo = 1.0 / args.hz
    ultimo_reporte = 0.0
    fallo_lider_avisado = False

    # holder: si el bus se REABRE tras un replug, el finally debe cerrar el
    # ACTUAL, no el original
    actual = [bus]
    try:
        return _bucle_teleop(args, actual, calibracion, periodo,
                             ultimo_reporte, fallo_lider_avisado)
    finally:
        actual[0].cerrar()


def _bucle_teleop(args, actual, calibracion, periodo, ultimo_reporte,
                  fallo_lider_avisado) -> int:
    while True:                                  # bucle de RECONEXIÓN al WS
        red = RedLider(args.url, args.token)
        try:
            rol = red.conectar()
        except RuntimeError as e:
            print(f"\n[red] {e} — reintento en {REINTENTO_WS_S:.0f} s "
                  "(Ctrl+C para salir)")
            time.sleep(REINTENTO_WS_S)
            continue
        if rol != "controlador":
            print("\n[red] otro cliente tiene el CONTROL (somos espectador): "
                  "cierra el otro controlador; reintento en "
                  f"{REINTENTO_ESPECTADOR_S:.0f} s")
            red.cerrar()
            time.sleep(REINTENTO_ESPECTADOR_S)
            continue
        print("[red] CONECTADO como controlador — el follower sigue al líder. "
              "ESPACIO=PARO  X=rearmar  ESC=salir")

        proximo = time.monotonic()
        try:
            while red.viva:                      # bucle de CONTROL a args.hz
                # 1) teclas del operador (PARO manda)
                for tecla in _leer_teclas():
                    if tecla == " ":
                        red.enviar_paro()
                        print("\n⛔ PARO enviado.")
                    elif tecla in ("x", "X"):
                        red.enviar_rearmar()
                        print("\n[red] rearme pedido.")
                    elif tecla == "\x1b":        # ESC
                        print("\nSaliendo...")
                        return 0

                # 2) leer el líder y transmitir (la pose ES el heartbeat)
                bus = actual[0]
                pose = bus.leer_pose()
                if pose is not None:
                    fallo_lider_avisado = False
                    red.enviar_pose(pose)
                else:
                    # transitorio del bus half-duplex: mantener vivo el
                    # control (el follower se queda quieto en su objetivo)
                    red.enviar_latido()
                    if bus.fallos_seguidos > args.hz and not fallo_lider_avisado:
                        fallo_lider_avisado = True
                        print("\n[lider] ~1 s sin poder leer el líder "
                              "(¿USB?): el follower queda quieto; "
                              "reintentando...")
                    if bus.fallos_seguidos > 3 * args.hz:
                        # replug probable: reabrir el bus sin tirar el WS
                        print("\n[lider] reabriendo el puerto del líder...")
                        bus.cerrar()
                        while True:
                            try:
                                bus = actual[0] = _abrir_lider(args, calibracion)
                                break
                            except RuntimeError as e:
                                print(f"[lider] {e} — reintento en "
                                      f"{REINTENTO_BUS_S:.0f} s")
                                red.enviar_latido()
                                time.sleep(REINTENTO_BUS_S)
                                if not red.viva:
                                    break

                # 3) errores y estado del servidor (compacto, ~1 Hz)
                for err in red.errores_pendientes():
                    print(f"\n[servidor] ERROR: {err}")
                ahora = time.monotonic()
                if ahora - ultimo_reporte >= 1.0:
                    ultimo_reporte = ahora
                    est = red.estado()
                    if est:
                        texto = "⛔ PARO ACTIVO (X = rearmar)" if est.get("paro") \
                            else "siguiendo"
                        print(f"\r[{texto}] fallos_lider={bus.fallos_seguidos}   ",
                              end="", flush=True)

                proximo += periodo
                resto = proximo - time.monotonic()
                if resto > 0:
                    time.sleep(resto)
                else:
                    proximo = time.monotonic()
        finally:
            red.cerrar()
        print("\n[red] conexión perdida: el watchdog del servidor congela el "
              f"follower. Reintento en {REINTENTO_WS_S:.0f} s (Ctrl+C sale).")
        time.sleep(REINTENTO_WS_S)


def main() -> int:
    p = argparse.ArgumentParser(
        description="Cliente ligero del brazo líder (Fase 2).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("--url", help="ws://IP:8765/ws o wss://...trycloudflare.com/ws")
    p.add_argument("--token", default=None,
                   help="token de acceso (si falta, se usa BRAZO_TOKEN)")
    p.add_argument("--hz", type=float, default=HZ_DEFECTO,
                   help="frecuencia del stream de poses (10-60)")
    p.add_argument("--puerto", default=None,
                   help="forzar el COM del líder (por defecto: probe por protocolo)")
    p.add_argument("--calibracion", default=RUTA_CALIBRACION_DEFECTO,
                   help="ruta del JSON de calibración del líder")
    p.add_argument("--solo-leer", dest="solo_leer", action="store_true",
                   help="imprime la pose normalizada sin conectarse (diagnóstico)")
    args = p.parse_args()

    if not (10 <= args.hz <= 60):
        p.error("--hz debe estar entre 10 y 60 (el watchdog del servidor es "
                "de 500 ms: a <10 Hz el seguimiento parpadea)")
    if not args.solo_leer:
        if not args.url:
            p.error("--url es obligatorio (o usa --solo-leer para diagnóstico)")
        args.token = args.token or os.environ.get("BRAZO_TOKEN", "").strip()
        if not args.token:
            p.error("falta el token: --token o variable de entorno BRAZO_TOKEN")

    print("=" * 68)
    print("Cliente del brazo LÍDER — mueve un brazo follower REAL a distancia")
    print("SEGURIDAD: líder a 5V (nunca el eliminador de 12V del follower).")
    print("El líder va SIN torque: si lo sueltas, cae — bájalo con la mano.")
    print("=" * 68)

    calibracion = cargar_calibracion(args.calibracion)
    try:
        bus = _abrir_lider(args, calibracion)
    except RuntimeError as e:
        print(f"ERROR: {e}")
        return 1

    try:
        if args.solo_leer:
            return modo_solo_leer(bus)
        return bucle_teleop(args, bus, calibracion)
    except KeyboardInterrupt:
        print("\nSaliendo (Ctrl+C)...")
        return 0
    finally:
        bus.cerrar()
        print("[lider] puerto cerrado. Hasta luego.")


if __name__ == "__main__":
    sys.exit(main())
