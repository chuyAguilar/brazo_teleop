"""Envoltorio del SO101Follower de LeRobot con las operaciones del proyecto.

API verificada en esta instalación (LeRobot 0.4.4, fork Seeed) — brief sección 5:
    SO101Follower / SO101FollowerConfig, connect(calibrate=False),
    get_observation() -> {"<motor>.pos": float, ...},
    send_action({"<motor>.pos": ...}) -> acción aplicada (recortada), disconnect().

CONFIRMADO además en hardware (validación V1, 2026-07-15):
    robot.bus.disable_torque() apaga el torque.
API aún NO confirmada (protegida con try/except y diagnóstico):
    robot.bus.enable_torque() (rearme), robot.bus.sync_read(...) (vitales),
    robot.bus.motors[...] (diagnóstico de norm mode).
"""

import time

from lerobot.robots.so_follower import SO101Follower, SO101FollowerConfig

from config import (
    CONEXION_INTENTOS,
    CONEXION_REINTENTO_S,
    FALLOS_LECTURA_MAX,
    ID_CALIBRACION,
    MAX_RELATIVE_TARGET,
    MOTORES,
)


class BrazoFollower:
    def __init__(self, puerto: str):
        self._cfg = SO101FollowerConfig(
            port=puerto,
            id=ID_CALIBRACION,
            max_relative_target=MAX_RELATIVE_TARGET,
            use_degrees=False,
            # Es el valor por defecto, pero se fija explícito por ser la
            # garantía de salida segura (torque off al desconectar).
            disable_torque_on_disconnect=True,
        )
        self.robot = SO101Follower(self._cfg)
        self.conectado = False
        # Mejor estimación del estado del torque, para decidir avisos de caída.
        self.torque_probablemente_activo = False
        # vitales_caidos = la API de vitales NO existe en esta instalación
        # (definitivo); los fallos transitorios del bus solo cuentan en
        # _vitales_fallos y se reintenta.
        self.vitales_caidos = False
        self._vitales_fallos = 0
        self._vitales_detalle = ""

    def conectar(self) -> None:
        """connect(calibrate=False) con reintentos.

        El bus Feetech half-duplex produce transitorios ocasionales
        ("no status packet") que se resuelven reintentando (confirmado en
        hardware, 2026-07-15). NO recalibra: usa la calibración guardada
        con ID_CALIBRACION.
        """
        for intento in range(1, CONEXION_INTENTOS + 1):
            try:
                self.robot.connect(calibrate=False)
                self.conectado = True
                self.torque_probablemente_activo = True  # connect() deja torque habilitado
                return
            except KeyboardInterrupt:
                raise
            except Exception as e:
                if intento == CONEXION_INTENTOS:
                    raise
                print(f"Conexión fallida (intento {intento}/{CONEXION_INTENTOS}): "
                      f"{type(e).__name__}: {e} — reintentando en {CONEXION_REINTENTO_S}s...")
                try:
                    self.robot.disconnect()
                except Exception:
                    pass
                time.sleep(CONEXION_REINTENTO_S)

    def leer_posiciones(self) -> dict[str, float]:
        """Posiciones actuales de los 6 motores, en unidades normalizadas."""
        obs = self.robot.get_observation()
        posiciones = {}
        for motor in MOTORES:
            clave = f"{motor}.pos"
            if clave not in obs:
                raise KeyError(
                    f"La observación no contiene '{clave}'. "
                    f"Claves recibidas: {sorted(obs)}"
                )
            posiciones[motor] = float(obs[clave])
        return posiciones

    def _bus_o_diagnostico(self):
        bus = getattr(self.robot, "bus", None)
        if bus is None:
            atributos = [a for a in dir(self.robot) if not a.startswith("_")]
            return None, (
                "el robot no tiene atributo 'bus'. Atributos públicos del robot: "
                + ", ".join(atributos)
            )
        return bus, ""

    def intentar_desactivar_torque(self) -> tuple[bool, str]:
        """Apaga el torque (mover a mano / paro de emergencia).

        robot.bus.disable_torque() está CONFIRMADO en hardware (2026-07-15);
        se mantiene protegido por si el entorno cambia.
        """
        bus, diagnostico = self._bus_o_diagnostico()
        if bus is None:
            return False, diagnostico
        try:
            bus.disable_torque()
            self.torque_probablemente_activo = False
            return True, "robot.bus.disable_torque()"
        except Exception as e:
            relacionados = [a for a in dir(bus) if "torque" in a.lower()]
            return False, (
                f"robot.bus.disable_torque() falló con {type(e).__name__}: {e}. "
                f"Atributos del bus relacionados con torque: {relacionados or 'ninguno'}"
            )

    def intentar_activar_torque(self) -> tuple[bool, str]:
        """Reactiva el torque (rearme tras un paro).

        Contraparte de disable_torque(); aún NO confirmada en hardware, por
        eso va protegida y con diagnóstico. Si falla, el bucle se queda en
        paro y reporta el detalle.
        """
        bus, diagnostico = self._bus_o_diagnostico()
        if bus is None:
            return False, diagnostico
        try:
            bus.enable_torque()
            self.torque_probablemente_activo = True
            return True, "robot.bus.enable_torque()"
        except Exception as e:
            # enable_torque escribe motor a motor: un fallo A MEDIAS puede haber
            # dejado torque ON en parte de los motores. Estado incierto = asumir
            # lo peor, para que la salida pida sostener el brazo.
            self.torque_probablemente_activo = True
            relacionados = [a for a in dir(bus) if "torque" in a.lower()]
            return False, (
                f"robot.bus.enable_torque() falló con {type(e).__name__}: {e} "
                "(estado del torque INCIERTO: pudo quedar activo en parte de los "
                "motores). Atributos del bus relacionados con torque: "
                f"{relacionados or 'ninguno'}"
            )

    def enviar(self, objetivo: dict[str, float]) -> dict:
        """send_action() con claves '<motor>.pos' (API verificada).

        Devuelve la acción realmente aplicada, ya recortada por
        max_relative_target (capa de seguridad de LeRobot).
        """
        accion = {f"{motor}.pos": float(valor) for motor, valor in objetivo.items()}
        return self.robot.send_action(accion)

    def describir_norm_mode(self, motor: str) -> str:
        """Diagnóstico del modo de normalización de un motor (API no verificada:
        robot.bus.motors). Solo informativo; nunca lanza."""
        try:
            m = self.robot.bus.motors[motor]
            return str(getattr(m, "norm_mode", m))
        except Exception as e:
            return f"no disponible ({type(e).__name__}: {e})"

    def leer_vitales(self) -> tuple[dict | None, str]:
        """Voltaje (V) y temperatura (°C) de cada motor por el bus YA abierto
        de LeRobot, para vigilar alarmas durante el monitoreo.

        NO VERIFICADO en el brief (usa bus.sync_read con los nombres de la
        tabla de control Feetech de LeRobot). Degradación en dos niveles:
        un error de FORMA de la API (AttributeError/TypeError/KeyError:
        la instalación no la tiene) desactiva la vigilancia para siempre
        (vitales_caidos=True); un error de comunicación (transitorios del
        bus, frecuentes y confirmados) solo cuenta y se reintenta, y recién
        tras FALLOS_LECTURA_MAX consecutivos se da por caída.

        Devuelve ({motor: (voltaje | None, temp | None)}, "") o (None, detalle).
        """
        if self.vitales_caidos:
            return None, self._vitales_detalle
        try:
            bus = self.robot.bus
            crudo_v = bus.sync_read("Present_Voltage", normalize=False)
            crudo_t = bus.sync_read("Present_Temperature", normalize=False)
            vitales = {}
            for motor in MOTORES:
                v = crudo_v.get(motor)
                t = crudo_t.get(motor)
                vitales[motor] = (
                    v / 10.0 if v is not None else None,  # registro en x0.1 V
                    float(t) if t is not None else None,
                )
            self._vitales_fallos = 0
            return vitales, ""
        except (AttributeError, TypeError, KeyError, NameError) as e:
            # La API no tiene la forma esperada en esta instalación: definitivo.
            self.vitales_caidos = True
            self._vitales_detalle = f"{type(e).__name__}: {e}"
            return None, self._vitales_detalle
        except Exception as e:
            self._vitales_fallos += 1
            self._vitales_detalle = f"{type(e).__name__}: {e}"
            if self._vitales_fallos >= FALLOS_LECTURA_MAX:
                self.vitales_caidos = True
            return None, self._vitales_detalle

    def desconectar(self) -> None:
        """Desconexión limpia. LeRobot apaga el torque al desconectar
        (disable_torque_on_disconnect=True por defecto en el config)."""
        if not self.conectado:
            return
        self.conectado = False
        self.robot.disconnect()
