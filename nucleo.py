"""Núcleo de control de la V2 (y del futuro servidor WebSocket).

Diseño clave del proyecto: el bucle de control NO sabe de dónde vienen las
órdenes. Recibe una `FuenteDeComandos` (en V2 el teclado; después la red) y
en cada tick hace: leer -> sondear fuente -> aplicar deltas acotados ->
send_action. Paro de emergencia y rearme son parte del bucle.

Garantías de movimiento (cada una responde a un fallo real detectado):
- El objetivo cambia como máximo |delta| por tick y SIEMPRE en el sentido
  del delta: una articulación que arranque fuera de los límites suaves
  reentra gradualmente, nunca salta hacia el límite ni contra la tecla.
- Correa por motor: el objetivo nunca se aleja de la posición real más que
  la correa, venga el delta que venga de la fuente.
- El PARO tiene prioridad absoluta (veta el rearme del mismo tick), se
  reintenta si el torque sigue posiblemente activo, y se atiende también
  durante los fallos transitorios de lectura del bus.
- El rearme refresca Goal_Position (enviar con torque aún apagado) ANTES de
  reactivar el torque: sin tirones hacia el goal previo al paro.

También aloja pequeños ayudantes compartidos con la V1.
"""

import math
import sys
import time
from dataclasses import dataclass, field

from config import (
    CORREA_MAX,
    CORREA_POR_MOTOR,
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
    laser: bool = False      # la fuente QUIERE el láser encendido ESTE tick
                             # (intención sostenida, no evento: si deja de
                             # venir True, el láser se apaga — mismo modelo
                             # hombre-muerto que los deltas)
    avisos: list = field(default_factory=list)  # mensajes de la fuente al operador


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

    Descarta la entrada pendiente del tty (un Enter tecleado minutos antes
    NO debe saltarse la pausa), y espera Enter; sin terminal interactiva,
    espera unos segundos anunciándolo. Un Ctrl+C aquí propaga
    KeyboardInterrupt y lo maneja quien llama.
    """
    if sys.stdin.isatty():
        try:
            import termios
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
        except Exception:
            pass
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


def leer_con_reintentos(brazo, pausa_s: float = 0.2) -> dict:
    """Lectura de posiciones tolerante a los transitorios del bus (confirmados
    en este hardware): reintenta hasta FALLOS_LECTURA_MAX veces."""
    for intento in range(1, FALLOS_LECTURA_MAX + 1):
        try:
            return brazo.leer_posiciones()
        except KeyboardInterrupt:
            raise
        except Exception as e:
            if intento == FALLOS_LECTURA_MAX:
                raise
            print(f"⚠ Fallo leyendo posiciones ({intento}/{FALLOS_LECTURA_MAX}): "
                  f"{type(e).__name__}: {e} — reintentando...")
            time.sleep(pausa_s)
    raise RuntimeError("inalcanzable")


# ---------------------------------------------------------------------------
# Display del bucle de control
# ---------------------------------------------------------------------------

_LINEAS_BLOQUE = 3 + len(MOTORES)


def _imprimir_bloque(pos, objetivo, limites, n, paro, texto_paso, linea_vitales,
                     subir: bool) -> None:
    # Cabecera corta a propósito: si superara el ancho del terminal (80 col.)
    # el wrap rompería la aritmética del redibujado justo durante un paro.
    estado = "⛔PARO (X=rearma)" if paro else "ACTIVO"
    partes = []
    if subir:
        partes.append(f"\x1b[{_LINEAS_BLOQUE}A")
    partes.append(f"\x1b[2KV2 | {estado} | {texto_paso} | t{n} | "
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
                  limites: dict | None = None, correa: float = CORREA_MAX,
                  mostrar_display: bool = True, hub=None) -> None:
    """Bucle genérico: leer -> sondear fuente -> deltas acotados -> enviar.

    Seguridad por capas: cambio de objetivo <= |delta| por tick y en el
    sentido del delta; clamp a `limites`; correa por motor contra la posición
    real; max_relative_target de LeRobot en cada envío; paro de emergencia
    con prioridad absoluta.

    mostrar_display=False (modo servidor) omite SOLO el bloque ANSI que se
    redibuja cada tick — que pelearía con los logs del servidor —; todos los
    prints de eventos (paro, watchdog, alertas, fallos) se conservan.

    hub (opcional): HiloEsp32 del láser. La DECISIÓN vive aquí:
    `set_laser(bool(cmd.laser) and not paro)` se llama en CADA tick,
    incondicionalmente — la intención caduca en el hub
    (ESP32_DESEO_FRESCURA_S) y llamar solo "al cambiar" la dejaría vencer a
    los 2 s en pleno uso. También se reafirma durante los fallos de lectura
    del bus (el láser es un dispositivo aparte: un bus caído no debe
    apagarlo, pero un PARO sí, incluso con el bus caído). Al salir se manda
    un OFF explícito; el apagado ordenado (detener()+join()) es de quien
    creó el hub. Con hub=None nada cambia (V1/V2/teclado intactos).
    """
    if limites is None:
        limites = LIMITES
    periodo = 1.0 / hz
    objetivo = leer_con_reintentos(brazo, pausa_s=periodo)  # arranque sin salto
    ultima_pos = dict(objetivo)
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

    def comandar_hub(cmd) -> None:
        """Reafirma hacia el hub, en CADA tick y con el `paro` YA resuelto
        por atender_paro/rearme (el estado final del tick):
        - el deseo del LÁSER (la intención caduca en el hub: sin
          reafirmación constante, OFF a los 2 s). El AND con el paro es la
          capa de seguridad del núcleo: paro ⇒ láser apagado, pida lo que
          pida la fuente;
        - el PARO LATCHEADO para el LED del hub (v2): paro ⇒ LED ON, rearme
          ⇒ LED OFF. Es display de estado real, reafirmado por el mismo
          camino que el láser (robusto ante líneas perdidas)."""
        if hub is not None:
            hub.set_laser(bool(cmd.laser) and not paro)
            hub.set_paro(paro)

    def apagar_laser_al_salir() -> None:
        if hub is not None:
            hub.set_laser(False)  # OFF explícito; el STOP ordenado
            #                       (detener+join) es de quien creó el hub

    def atender_paro(cmd) -> None:
        """El paro se aplica (y REINTENTA) siempre que el torque pueda seguir
        activo: un transitorio del bus no debe dejar el paro en no-op."""
        nonlocal paro, bloque_en_pantalla
        if cmd.paro and (not paro or brazo.torque_probablemente_activo):
            paro = True
            ok, detalle = brazo.intentar_desactivar_torque()
            if ok:
                print("\n⛔ PARO DE EMERGENCIA: torque desactivado. "
                      "X = rearmar, ESC = salir.")
            else:
                print("\n⛔ PARO DE EMERGENCIA: ¡NO se pudo confirmar el torque off!")
                print(f"   {detalle}")
                print("   Pulsa ESPACIO de nuevo para reintentar. Si el brazo sigue")
                print("   rígido y hace falta: sosténlo con una mano y corta el 12V.")
            bloque_en_pantalla = False

    while True:
        # 1) Leer posiciones (tolerante a transitorios del bus)
        try:
            pos = brazo.leer_posiciones()
            ultima_pos = dict(pos)
            fallos_lectura = 0
        except KeyboardInterrupt:
            raise
        except Exception as e:
            fallos_lectura += 1
            print(f"⚠ Fallo de lectura ({fallos_lectura}/{FALLOS_LECTURA_MAX}): "
                  f"{type(e).__name__}: {e}"
                  + ("" if fallos_lectura >= FALLOS_LECTURA_MAX else " — reintentando..."))
            bloque_en_pantalla = False
            # El PARO y la salida se atienden TAMBIÉN con el bus fallando:
            # es justo cuando más pueden hacer falta.
            cmd = fuente.sondear(EstadoBrazo(posiciones=dict(ultima_pos),
                                             objetivo=dict(objetivo), paro=paro))
            for aviso in cmd.avisos:
                print(aviso)
            atender_paro(cmd)
            if cmd.rearmar:
                # No rearmar a ciegas con posiciones viejas; avisar para que
                # el operador (quizá remoto) sepa que debe reintentar.
                print("Rearme IGNORADO durante fallo del bus; reintenta cuando "
                      "la lectura se recupere.")
            if cmd.salir:
                apagar_laser_al_salir()
                print("\nSaliendo del bucle de control...")
                return
            # El láser se reafirma TAMBIÉN con el bus fallando: es un
            # dispositivo aparte (un bus caído no lo apaga; un paro sí).
            comandar_hub(cmd)
            if fallos_lectura >= FALLOS_LECTURA_MAX:
                print(f"{fallos_lectura} fallos de lectura consecutivos: se aborta.")
                raise
            esperar_siguiente_tick()
            continue
        n += 1

        # 2) Vitales en caliente (si el bus lo permite)
        if n == 1 or n % VITALES_CADA_MUESTRAS == 0:
            vitales, detalle = brazo.leer_vitales()
            if vitales is None:
                if getattr(brazo, "vitales_caidos", True):
                    if not vitales_caidos_reportado:
                        vitales_caidos_reportado = True
                        linea_vitales = ("vitales del bus: NO disponibles "
                                         "(err verificado solo en el preflight)")
                        print(f"Nota: vigilancia de voltaje/temp no disponible: {detalle}")
                        bloque_en_pantalla = False
                else:
                    linea_vitales = "vitales del bus: fallo transitorio, reintentando"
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
        for aviso in cmd.avisos:
            print(aviso)
        if cmd.avisos:
            bloque_en_pantalla = False

        # El PARO se atiende ANTES de salir (igual que en la rama de fallo):
        # un paro simultáneo con el apagado debe cortar el torque primero.
        atender_paro(cmd)
        if cmd.salir:
            apagar_laser_al_salir()
            print("\nSaliendo del bucle de control...")
            return

        if paro and cmd.rearmar and not cmd.paro:
            # Refrescar Goal_Position ANTES de reactivar el torque: si el
            # firmware retomara el goal previo al paro, habría un tirón.
            # Escribir el goal con torque apagado no tiene efecto físico.
            try:
                brazo.enviar(dict(pos))
            except KeyboardInterrupt:
                raise
            except Exception as e:
                print(f"\nNo se pudo rearmar (goal no refrescado): "
                      f"{type(e).__name__}: {e} — se sigue en paro; reintenta con X.")
            else:
                ok, detalle = brazo.intentar_activar_torque()
                if ok:
                    objetivo = dict(pos)  # rearme sin salto
                    paro = False
                    print("\n✓ Rearmado: torque activo, objetivo = posición actual.")
                else:
                    print(f"\nNo se pudo rearmar (se sigue en paro): {detalle}")
            bloque_en_pantalla = False

        # 4) Hub (láser + LED de paro): reafirmar con el paro YA resuelto
        #    (atender_paro y rearme de este tick incluidos). Cada tick.
        comandar_hub(cmd)

        # 5) Aplicar deltas y enviar (solo si no hay paro)
        if not paro:
            for motor, delta in cmd.deltas.items():
                if motor not in objetivo:
                    continue
                if not isinstance(delta, (int, float)) or not math.isfinite(delta) \
                        or delta == 0:
                    continue  # defensa del núcleo (fuentes futuras: NaN/basura)
                obj = objetivo[motor]
                correa_motor = CORREA_POR_MOTOR.get(motor, correa)
                candidato = obj + delta
                # Correa DURA contra la posición real, venga el delta que venga.
                candidato = min(max(candidato, pos[motor] - correa_motor),
                                pos[motor] + correa_motor)
                candidato = recortar(candidato, limites.get(motor))
                paso_real = candidato - obj
                # El objetivo solo se mueve en el sentido de la tecla y como
                # máximo |delta| por tick: si arranca fuera de límites, reentra
                # gradualmente y la tecla "hacia afuera" no hace nada (nunca
                # salta hacia el límite ni contra la orden).
                if paso_real * delta <= 0:
                    continue
                if abs(paso_real) > abs(delta):
                    paso_real = math.copysign(abs(delta), paso_real)
                objetivo[motor] = obj + paso_real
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

        # 6) Display
        if mostrar_display:
            _imprimir_bloque(pos, objetivo, limites, n, paro,
                             fuente.descripcion_paso(), linea_vitales,
                             subir=bloque_en_pantalla)
            bloque_en_pantalla = True

        esperar_siguiente_tick()
