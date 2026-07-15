"""Envoltorio del SO101Follower de LeRobot con las operaciones del proyecto.

API verificada en esta instalación (LeRobot 0.4.4, fork Seeed) — brief sección 5:
    SO101Follower / SO101FollowerConfig, connect(calibrate=False),
    get_observation() -> {"<motor>.pos": float, ...}, disconnect().

En V1 este módulo NO expone ninguna forma de enviar acciones: así el monitor
es de solo lectura por construcción. send_action() se añadirá en V2.
"""

from lerobot.robots.so_follower import SO101Follower, SO101FollowerConfig

from config import ID_CALIBRACION, MAX_RELATIVE_TARGET, MOTORES


class BrazoFollower:
    def __init__(self, puerto: str):
        self._cfg = SO101FollowerConfig(
            port=puerto,
            id=ID_CALIBRACION,
            max_relative_target=MAX_RELATIVE_TARGET,
            use_degrees=False,
        )
        self.robot = SO101Follower(self._cfg)
        self.conectado = False

    def conectar(self) -> None:
        # calibrate=False: usa la calibración guardada con ID_CALIBRACION, NO recalibra.
        self.robot.connect(calibrate=False)
        self.conectado = True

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

    def intentar_desactivar_torque(self) -> tuple[bool, str]:
        """Intenta apagar el torque para poder mover el brazo a mano (V1).

        El método exacto NO está en la API verificada del brief, así que se
        prueba el candidato conocido de LeRobot 0.4.x y se reporta el
        resultado con diagnóstico. Si falla, el monitor sigue funcionando en
        solo lectura (el brazo queda sosteniendo su posición con torque).
        """
        bus = getattr(self.robot, "bus", None)
        if bus is None:
            atributos = [a for a in dir(self.robot) if not a.startswith("_")]
            return False, (
                "el robot no tiene atributo 'bus'. Atributos públicos del robot: "
                + ", ".join(atributos)
            )
        try:
            bus.disable_torque()
            return True, "robot.bus.disable_torque()"
        except Exception as e:
            relacionados = [a for a in dir(bus) if "torque" in a.lower()]
            return False, (
                f"robot.bus.disable_torque() falló con {type(e).__name__}: {e}. "
                f"Atributos del bus relacionados con torque: {relacionados or 'ninguno'}"
            )

    def desconectar(self) -> None:
        """Desconexión limpia. LeRobot apaga el torque al desconectar
        (disable_torque_on_disconnect=True por defecto en el config)."""
        if not self.conectado:
            return
        self.conectado = False
        self.robot.disconnect()
