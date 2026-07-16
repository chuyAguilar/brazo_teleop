"""Núcleo de control de la V2 (y del futuro servidor WebSocket).

Diseño clave del proyecto: el bucle de control NO sabe de dónde vienen las
órdenes. Recibe una `FuenteDeComandos` (en V2 el teclado; después la red) y
en cada tick hace: leer -> sondear fuente -> aplicar deltas con clamp y
correa -> send_action. Paro de emergencia y rearme son parte del bucle.

También aloja pequeños ayudantes compartidos con la V1 (pausas de seguridad,
formato de vitales, limpieza de conexión fallida).
"""

import sys
import time
from dataclasses import dataclass, field

from config import (
    CORREA_MAX,
    FALLOS_LECTURA_MAX,
    LIMITES,
    MOTORES,
    PAUSA_SIN_TTY_S,
    TEMP_MAX_C,
    VITALES_CADA_MUESTRAS,
    VOLTAJE_MAX_V,
    VOLTAJE_MIN_V,
)


# ---------------------------------------------------------------------------
# Interfaz fuente de comandos
# ---------------------------------------------------------------------------

@dataclass
class Comando:
    """Lo que una fuente pide en un tick. deltas ya viene escalado (unidades
    normalizadas); el bucle igualmente lo acota con la correa y los límites."""
    deltas: dict = field(default_factory=dict)  # motor -> incremento
    paro: bool = False       # paro de emergencia (torque off, dejar de enviar)
    rearmar: bool = False    # salir del paro (torque on, objetivo = posición actual)
    salir: bool = False      # terminar el bucle limpiamente


@dataclass
class EstadoBrazo:
    """Contexto que el bucle entrega a la fuente en cada sondeo."""
    posiciones: dict
    objetivo: dict
    paro: bool


class FuenteDeComandos:
    """Interfaz. V2: FuenteTeclado. Futuro: FuenteWebSocket."""

    def sondear(self, estado: EstadoBrazo) -> Comando:
        raise NotImplementedError

    def descripcion_paso(self) -> str:
        """Texto corto para el display (p. ej. 'paso 1.00')."""
        return ""


# ---------------------------------------------------------------------------
# Ayudantes compartidos (V1 y V2)
# ---------------------------------------------------------------------------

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


def recortar(valor: float, limites: tuple | None) -> float:
    if limites is None:
        return valor
    minimo, maximo = limites
    return min(max(valor, minimo), maximo)


# ---------------------------------------------------------------------------
# Display del bucle de control
# ---------------------------------------------------------------------------

_LINEAS_BLOQUE = 3 + len(MOTORES)


def _imprimir_bloque(pos, objetivo, limites, n, paro, texto_paso, linea_vitales,
                     subir: bool) -> None:
    estado = "⛔ PARO (X = rearmar)" if paro else "ACTIVO"
    partes = []
    if subir:
        partes.append(f"\x1b[{_LINEAS_BLOQUE}A")
    partes.append(f"\x1b[2KV2 teleop | {estado} | {texto_paso} | tick {n} | "
                  "ESPACIO=paro ESC=salir\n")
    partes.append(f"\x1b[2K{linea_vitales}\n")
    partes.append(f"\x1b[2K{'articulación':<15}{'pos':>10}{'objetivo':>10}"
                  f"{'mín':>10}{'máx':>10}\n")
    for motor in MOTORES:
        lim = limites.get(motor)
        texto_min = f"{lim[0]:>10.2f}" if lim else f"{'—':>10}"
        texto_max = f"{lim[1]:>10.2f}" if lim else f"{'—':>10}"
        partes.append(
            f"\x1b[2K{motor:<15}{pos[motor]:>10.2f}{objetivo[motor]:>10.2f}"
            f"{texto_min}{texto_max}\n"
        )
    sys.stdout.write("".join(partes))
    sys.stdout.flush()


# ---------------------------------------------------------------------------
# Bucle de control
# ---------------------------------------------------------------------------

def bucle_control(brazo, fuente: FuenteDeComandos, hz: float,
                  limites: dict | None = None, correa: float = CORREA_MAX) -> None:
    """Bucle genérico: leer -> sondear fuente -> clamp+correa -> enviar.

    Seguridad por capas: el objetivo nunca sale de `limites` (clamp), nunca se
    adelanta más de `correa` a la posición real (articulación atascada), y
    LeRobot recorta además cada envío con max_relative_target. El paro de
    emergencia apaga el torque y detiene los envíos hasta rearmar.
    """
    if limites is None:
        limites = LIMITES
    periodo = 1.0 / hz
    objetivo = brazo.leer_posiciones()  # arranque sin salto: objetivo = posición
    paro = False
    n = 0
    fallos_lectura = 0
    fallos_envio = 0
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
            proximo = time.monotonic()

    while True:
        # 1) Leer posiciones (tolerante a transitorios del bus)
        try:
            pos = brazo.leer_posiciones()
            fallos_lectura = 0
        except KeyboardInterrupt:
            raise
        except Exception as e:
            fallos_lectura += 1
            if fallos_lectura >= FALLOS_LECTURA_MAX:
                print(f"\n{fallos_lectura} fallos de lectura consecutivos: se aborta.")
                raise
            print(f"⚠ Fallo de lectura ({fallos_lectura}/{FALLOS_LECTURA_MAX}): "
                  f"{type(e).__name__}: {e} — reintentando...")
            bloque_en_pantalla = False
            esperar_siguiente_tick()
            continue
        n += 1

        # 2) Vitales en caliente (si el bus lo permite)
        if n == 1 or n % VITALES_CADA_MUESTRAS == 0:
            vitales, detalle = brazo.leer_vitales()
            if vitales is None:
                if not vitales_caidos_reportado:
                    vitales_caidos_reportado = True
                    linea_vitales = ("vitales del bus: NO disponibles "
                                     "(err verificado solo en el preflight)")
                    print(f"Nota: vigilancia de voltaje/temp no disponible: {detalle}")
                    bloque_en_pantalla = False
            else:
                linea_vitales, alertas = formatear_vitales(vitales)
                if alertas != alertas_previas:
                    for a in alertas:
                        print(a)
                    if alertas:
                        bloque_en_pantalla = False
                    alertas_previas = alertas

        # 3) Sondear la fuente de comandos
        cmd = fuente.sondear(EstadoBrazo(posiciones=dict(pos),
                                         objetivo=dict(objetivo), paro=paro))

        if cmd.salir:
            print("\nSaliendo del bucle de control...")
            return

        if cmd.paro and not paro:
            paro = True
            ok, detalle = brazo.intentar_desactivar_torque()
            if ok:
                print("\n⛔ PARO DE EMERGENCIA: torque desactivado. "
                      "X = rearmar, ESC = salir.")
            else:
                print("\n⛔ PARO DE EMERGENCIA: ¡NO se pudo confirmar el torque off!")
                print(f"   {detalle}")
                print("   Si el brazo sigue rígido y hace falta: sosténlo con una "
                      "mano y corta el 12V.")
            bloque_en_pantalla = False
        elif paro and cmd.rearmar:
            ok, detalle = brazo.intentar_activar_torque()
            if ok:
                objetivo = dict(pos)  # rearme sin salto: objetivo = posición actual
                paro = False
                print("\n✓ Rearmado: torque activo, objetivo = posición actual.")
            else:
                print(f"\nNo se pudo rearmar (se sigue en paro): {detalle}")
            bloque_en_pantalla = False

        # 4) Aplicar deltas y enviar (solo si no hay paro)
        if not paro:
            for motor, delta in cmd.deltas.items():
                if not delta or motor not in objetivo:
                    continue
                nuevo = objetivo[motor] + delta
                # Correa DURA: el objetivo nunca se aleja de la posición real
                # más que `correa`, venga el delta que venga de la fuente.
                nuevo = min(max(nuevo, pos[motor] - correa), pos[motor] + correa)
                objetivo[motor] = recortar(nuevo, limites.get(motor))
            try:
                brazo.enviar(objetivo)
                fallos_envio = 0
            except KeyboardInterrupt:
                raise
            except Exception as e:
                fallos_envio += 1
                if fallos_envio >= FALLOS_LECTURA_MAX:
                    print(f"\n{fallos_envio} fallos de envío consecutivos: se aborta.")
                    raise
                print(f"⚠ Fallo al enviar ({fallos_envio}/{FALLOS_LECTURA_MAX}): "
                      f"{type(e).__name__}: {e} — reintentando...")
                bloque_en_pantalla = False

        # 5) Display
        _imprimir_bloque(pos, objetivo, limites, n, paro,
                         fuente.descripcion_paso(), linea_vitales,
                         subir=bloque_en_pantalla)
        bloque_en_pantalla = True

        esperar_siguiente_tick()
