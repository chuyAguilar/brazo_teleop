"""FuenteWebSocket: fuente de comandos alimentada por la red (thread-safe).

El hilo de RED (asyncio) escribe bajo lock el estado de mando: controles
activos, flags de paro/rearme/salir, paso y el instante del último mensaje
del controlador. El hilo de CONTROL llama sondear() a ~15 Hz y deriva los
deltas, exactamente igual que FuenteTeclado convierte teclas mantenidas.

WATCHDOG / HOMBRE-MUERTO (regla #1 del brief):
- Si no llegó ningún mensaje del controlador en `watchdog_ms`, o no hay
  controlador conectado, sondear() devuelve deltas CERO y vacía los
  controles activos (un paquete tardío no reanuda un movimiento).
- El brazo se CONGELA en su lugar: el torque sigue ACTIVO sosteniendo la
  posición. El watchdog NUNCA corta el torque — cortar torque dejaría caer
  el brazo, y eso es exclusivo del PARO explícito.

LÁSER (Fase 1): `_laser_pedido` es la intención del controlador, con las
MISMAS reglas hombre-muerto que `_activos`: se limpia en paro, REARME,
watchdog, desconexión, conexión nueva y soltar_todo. La limpieza en
pedir_paro() es CRÍTICA: el núcleo obedece `cmd.laser` al instante tras el
rearme (ADR-019), así que ese borrado impide que el láser reviva solo al
rearmar. La de pedir_rearmar() cierra la carrera del ON en vuelo que cruza
un paro ajeno (ver su docstring): tras un paro, orden POSTERIOR AL REARME
o nada.

MODO POSE (Fase 2, líder remoto): `set_objetivo_pose()` guarda la última
pose ABSOLUTA del líder; sondear() la convierte en deltas hacia ella
(`pose − objetivo`, acotados a POSE_TOPE_POR_TICK: el límite de velocidad
del seguimiento). El stream de poses ES el heartbeat. Mientras haya pose
FRESCA (≤ ventana del watchdog) los botones se IGNORAN — una sola
modalidad de control a la vez (ADR-022); pose rancia se borra y los
botones vuelven. La pose se limpia en los mismos puntos que `_activos`
(paro, watchdog, desconexión, conexión nueva, soltar_todo): un stream
viejo jamás reanima el movimiento.

Toda la seguridad física (clamp, correa, guardia de dirección,
max_relative_target, paro/rearme) la aplica bucle_control: esta fuente solo
produce Comandos, nunca toca el robot.
"""

import math
import threading
import time

from config import MOTORES, PASO_INICIAL, PASO_MAX, PASO_MIN
from config_ws import POSE_TOPE_POR_TICK, WATCHDOG_MS
from nucleo import Comando, EstadoBrazo, FuenteDeComandos


class FuenteWebSocket(FuenteDeComandos):
    def __init__(self, paso: float = PASO_INICIAL, watchdog_ms: int = WATCHDOG_MS):
        self._lock = threading.Lock()
        # --- estado de mando (escribe la red, lee el control) ---
        self._activos: set = set()          # {(motor, direccion)}
        self._laser_pedido = False          # intención del láser (hombre-muerto,
        #                                     mismas limpiezas que _activos)
        self._pose = None                   # última pose del líder (modo pose,
        self._pose_ts = 0.0                 #  Fase 2); mismas limpiezas
        self._paro = False
        self._rearmar = False
        self._salir = False
        self._paso = float(paso)
        self._watchdog_s = watchdog_ms / 1000.0
        self._hay_controlador = False
        self._ultimo_mensaje = None         # monotonic; None = sin controlador
        self._watchdog_disparado = False
        # --- estado del brazo (escribe el control, lee la red) ---
        self._ultimo_estado: EstadoBrazo | None = None

    # ------------------------------------------------------------------
    # Lado RED (hilo asyncio) — todo bajo lock, nunca toca el robot
    # ------------------------------------------------------------------

    def controlador_conectado(self) -> None:
        with self._lock:
            self._hay_controlador = True
            self._activos.clear()
            self._laser_pedido = False  # un controlador nuevo no hereda nada
            self._pose = None           # ...ni una pose ajena
            self._ultimo_mensaje = time.monotonic()
            self._watchdog_disparado = False

    def controlador_desconectado(self) -> None:
        """Al cerrarse el WS del controlador: deltas cero DE INMEDIATO (sin
        esperar al timeout). El estado de paro del núcleo no se toca. Esto
        cubre también el único cambio de rol que existe (el rol de
        controlador se suelta al cerrar su WS)."""
        with self._lock:
            self._hay_controlador = False
            self._activos.clear()
            self._laser_pedido = False  # el láser no sobrevive a su operador
            self._pose = None           # la pose tampoco
            self._ultimo_mensaje = None

    def latido(self) -> None:
        """Heartbeat del controlador: mantiene vivo el control sin mover."""
        with self._lock:
            self._ultimo_mensaje = time.monotonic()

    def set_control(self, motor: str, direccion: int, activo: bool) -> str | None:
        """Marca/desmarca un control activo. Devuelve mensaje de error o None."""
        if motor not in MOTORES:
            return f"motor desconocido: {motor!r}"
        if direccion not in (-1, 1):
            return f"dir debe ser -1 o 1 (recibido {direccion!r})"
        with self._lock:
            self._ultimo_mensaje = time.monotonic()
            if activo:
                self._activos.add((motor, direccion))
            else:
                self._activos.discard((motor, direccion))
        return None

    def soltar_todo(self) -> None:
        with self._lock:
            self._ultimo_mensaje = time.monotonic()
            self._activos.clear()
            self._laser_pedido = False
            self._pose = None

    def set_objetivo_pose(self, pose) -> str | None:
        """Pose ABSOLUTA del líder (modo pose, Fase 2). Devuelve mensaje de
        error o None, como set_control.

        Validación ESTRICTA con rechazo TOTAL: si un solo motor es
        desconocido o un solo valor no es un número finito, la pose entera
        se descarta (fail-loud: un bug de calibración o de nombres debe
        gritar al primer mensaje, no mover 5 de 6 articulaciones). Un
        mensaje inválido NO toca la pose previa (sigue el mismo contrato
        que un `control` inválido: cero efectos).

        El stream de poses ES el heartbeat del líder: cada pose válida
        refresca el watchdog, igual que set_control."""
        if not isinstance(pose, dict) or not pose:
            return (f"pos debe ser un objeto no vacío {{motor: valor}} "
                    f"(recibido {type(pose).__name__})")
        limpia = {}
        for motor, valor in pose.items():
            if motor not in MOTORES:
                return f"motor desconocido: {motor!r}"
            if isinstance(valor, bool) or not isinstance(valor, (int, float)) \
                    or not math.isfinite(valor):
                return f"pos[{motor!r}] debe ser un número finito (recibido {valor!r})"
            limpia[motor] = float(valor)
        with self._lock:
            self._ultimo_mensaje = time.monotonic()
            self._pose = limpia
            self._pose_ts = time.monotonic()
        return None

    def set_laser_pedido(self, activo) -> None:
        """Intención SOSTENIDA del láser (nivel, no evento): queda en True
        hasta que el operador la suelte o una limpieza hombre-muerto la
        borre. Cuenta como actividad del controlador (refresca el watchdog),
        igual que set_control."""
        with self._lock:
            self._ultimo_mensaje = time.monotonic()
            self._laser_pedido = bool(activo)

    def pedir_paro(self, es_controlador: bool = True) -> None:
        """Paro de emergencia. También suelta todos los controles activos.

        Borrar `_laser_pedido` aquí es CRÍTICO: el núcleo obedece cmd.laser
        al instante tras el rearme (ADR-019) — sin este borrado, el láser
        reviviría SOLO al rearmar. Tras un paro, orden fresca o nada.

        `es_controlador=False` (paro de un ESPECTADOR, que también se acepta
        por diseño) no refresca el reloj del hombre-muerto: si el operador
        murió en silencio, el paro de un tercero no debe hacer creer al
        watchdog que "el controlador volvió a latir"."""
        with self._lock:
            if es_controlador:
                self._ultimo_mensaje = time.monotonic()
            self._paro = True
            self._activos.clear()
            self._laser_pedido = False
            # La pose también: un stream viejo no debe reanimar el
            # movimiento tras el rearme. Si el líder sigue vivo, su PRÓXIMA
            # pose (~33 ms) la repone — eso es control activo, no residuo.
            self._pose = None

    def pedir_rearmar(self) -> None:
        """Borrar `_laser_pedido` TAMBIÉN aquí cierra una carrera real: un
        láser-ON del controlador ya EN VUELO puede llegar justo después del
        paro de un espectador (conexiones distintas, sin orden entre sí) y
        re-latchear la intención durante todo el paro. Con este borrado, el
        láser solo puede encender con una orden posterior al rearme — y como
        láser y rearme viajan por la MISMA conexión del controlador (orden
        TCP garantizado), un ON pre-paro jamás puede llegar después del
        rearme."""
        with self._lock:
            self._ultimo_mensaje = time.monotonic()
            self._rearmar = True
            self._laser_pedido = False

    def fijar_paso(self, valor) -> float:
        """Ajusta el paso con clamp a PASO_MIN..PASO_MAX. Devuelve el aplicado."""
        try:
            valor = float(valor)
        except (TypeError, ValueError):
            with self._lock:
                return self._paso
        if valor != valor:  # NaN
            with self._lock:
                return self._paso
        valor = min(PASO_MAX, max(PASO_MIN, valor))
        with self._lock:
            self._ultimo_mensaje = time.monotonic()
            self._paso = valor
        return valor

    def pedir_salir(self) -> None:
        """Apagado del servidor: el bucle de control termina limpiamente."""
        with self._lock:
            self._salir = True

    def instantanea(self) -> dict | None:
        """Último estado del brazo para publicar al navegador (o None)."""
        with self._lock:
            e = self._ultimo_estado
            if e is None:
                return None
            return {
                "posiciones": dict(e.posiciones),
                "objetivo": dict(e.objetivo),
                "paro": e.paro,
                "paso": self._paso,
                "hay_controlador": self._hay_controlador,
            }

    # ------------------------------------------------------------------
    # Lado CONTROL (hilo del bucle) — llamado a ~15 Hz por bucle_control
    # ------------------------------------------------------------------

    def sondear(self, estado: EstadoBrazo) -> Comando:
        cmd = Comando()
        with self._lock:
            self._ultimo_estado = estado  # bucle_control entrega dicts frescos

            # El PARO se consume ANTES del early-return de salir: un paro
            # simultáneo con el apagado del servidor debe cortar el torque.
            if self._paro:
                cmd.paro = True
                self._paro = False  # consumido; el núcleo latchea su propio paro
            if self._salir:
                cmd.salir = True
                return cmd
            if self._rearmar:
                cmd.rearmar = True
                self._rearmar = False

            vivo = (
                self._hay_controlador
                and self._ultimo_mensaje is not None
                and (time.monotonic() - self._ultimo_mensaje) <= self._watchdog_s
            )
            if vivo:
                if self._watchdog_disparado:
                    self._watchdog_disparado = False
                    cmd.avisos.append("Watchdog recuperado: el controlador volvió a latir.")
                # ---- modo POSE (Fase 2): precedencia sobre los botones ----
                # "Fresca" = recibida dentro de la ventana del watchdog. El
                # stream del líder corre a ~30 Hz, así que en operación
                # normal siempre es fresca; si el stream muere pero el
                # controlador sigue vivo por otros mensajes, la pose rancia
                # se BORRA (no debe resucitar más tarde ni seguir
                # bloqueando los botones).
                pose_fresca = (self._pose is not None and
                               (time.monotonic() - self._pose_ts)
                               <= self._watchdog_s)
                if self._pose is not None and not pose_fresca:
                    self._pose = None
                if pose_fresca:
                    # Deltas HACIA la pose, acotados: POSE_TOPE_POR_TICK es
                    # el límite de velocidad del seguimiento. El núcleo
                    # aplica además correa, clamp, guardia de dirección y
                    # max_relative_target — aquí no hay física, solo deseo.
                    # Una sola modalidad a la vez: con pose fresca, los
                    # botones se ignoran (ADR-022).
                    for motor, valor in self._pose.items():
                        obj = estado.objetivo.get(motor)
                        if obj is None:
                            continue
                        delta = valor - obj
                        delta = max(-POSE_TOPE_POR_TICK,
                                    min(POSE_TOPE_POR_TICK, delta))
                        if delta != 0.0:
                            cmd.deltas[motor] = delta
                else:
                    for motor, direccion in self._activos:
                        cmd.deltas[motor] = (cmd.deltas.get(motor, 0.0)
                                             + direccion * self._paso)
                # El láser solo se pide con controlador VIVO; el AND con el
                # paro es del núcleo (ADR-019). Si esta vez consumimos un
                # paro, _laser_pedido ya fue borrado por pedir_paro().
                cmd.laser = self._laser_pedido
            else:
                if self._activos:
                    # Defensivo: vaciar para que un paquete tardío no reanude.
                    self._activos.clear()
                # La intención del láser NO sobrevive a un congelado: al
                # volver a latir, hará falta orden fresca (cmd.laser queda
                # en su default False).
                self._laser_pedido = False
                # La pose tampoco: al recuperarse el watchdog, solo un
                # stream NUEVO del líder reanuda el seguimiento.
                self._pose = None
                if (self._hay_controlador and self._ultimo_mensaje is not None
                        and not self._watchdog_disparado):
                    self._watchdog_disparado = True
                    cmd.avisos.append(
                        "⚠ WATCHDOG: sin mensajes del controlador; brazo CONGELADO "
                        "en su posición (torque sigue activo)."
                    )
                # Caminar el objetivo hacia la posición REAL mientras no hay
                # controlador vivo: si el objetivo quedó adelantado (hasta la
                # correa) por una obstrucción, el brazo NO debe recorrer ese
                # residuo al liberarse minutos después sin nadie al mando.
                # Esto solo acerca el objetivo a donde el brazo YA está:
                # detiene movimiento pendiente, jamás lo genera.
                if not estado.paro:
                    for motor, obj in estado.objetivo.items():
                        pos = estado.posiciones.get(motor)
                        if pos is None:
                            continue
                        resto = pos - obj
                        if abs(resto) > 1e-6:
                            cmd.deltas[motor] = max(-self._paso,
                                                    min(self._paso, resto))
        return cmd

    def descripcion_paso(self) -> str:
        with self._lock:
            quien = "controlador" if self._hay_controlador else "sin controlador"
            return f"paso {self._paso:.2f} | ws:{quien}"
