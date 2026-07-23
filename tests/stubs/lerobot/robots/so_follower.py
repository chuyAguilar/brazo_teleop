"""Stub de lerobot.robots.so_follower con la API verificada del brief (sección 5)."""

import math

import stub_state

MOTORES = ["shoulder_pan", "shoulder_lift", "elbow_flex",
           "wrist_flex", "wrist_roll", "gripper"]


class SO101FollowerConfig:
    def __init__(self, port, id, max_relative_target=None,
                 use_degrees=False, disable_torque_on_disconnect=True,
                 cameras=None):
        self.port = port
        self.id = id
        self.max_relative_target = max_relative_target
        self.use_degrees = use_degrees
        self.disable_torque_on_disconnect = disable_torque_on_disconnect
        self.cameras = cameras or {}


class _Bus:
    def disable_torque(self):
        st = stub_state.state
        if st["disable_fail_veces"] > 0:
            st["disable_fail_veces"] -= 1
            raise ConnectionError("disable_torque transitorio (simulado)")
        st["torque_off"] = True

    def enable_torque(self):
        if stub_state.state["enable_fail"]:
            raise RuntimeError("enable_torque falló (simulado)")
        stub_state.state["torque_off"] = False

    @property
    def motors(self):
        class _Motor:
            norm_mode = "RANGE_M100_100 (stub)"
        return {m: _Motor() for m in MOTORES}

    def sync_read(self, nombre, normalize=True):
        st = stub_state.state
        if st["vitales_fail_veces"] > 0:
            st["vitales_fail_veces"] -= 1
            raise ConnectionError("sync_read transitorio (simulado)")
        if nombre == "Present_Voltage":
            return {m: st["vitales_volt_raw"] for m in MOTORES}
        if nombre == "Present_Temperature":
            return {m: st["vitales_temp_raw"] for m in MOTORES}
        raise KeyError(nombre)


class _BusSinDisable:
    """Bus sin disable_torque ni sync_read, para probar los diagnósticos."""

    def torque_enabled(self):
        return True


class SO101Follower:
    def __init__(self, cfg):
        self.cfg = cfg
        st = stub_state.state
        if not st["no_bus"]:
            self.bus = _BusSinDisable() if st["bus_no_disable"] else _Bus()

    def connect(self, calibrate=True):
        st = stub_state.state
        st["connect_called"] += 1
        st["connect_calibrate_arg"] = calibrate
        if st["connect_fail_veces"] > 0:
            st["connect_fail_veces"] -= 1
            st["connected"] = True  # el bus quedó abierto a medias
            raise ConnectionError("no status packet (transitorio simulado)")
        if st["connect_raises"]:
            st["connected"] = True
            raise RuntimeError("fallo simulado a mitad de connect()")
        st["connected"] = True

    def _avanzar_fisica(self):
        st = stub_state.state
        for m in MOTORES:
            if m in st["atascados"]:
                continue
            goal = st["fisica_goal"].get(m, st["fisica_pos"][m])
            actual = st["fisica_pos"][m]
            delta = goal - actual
            vel = st["fisica_vel"]
            if abs(delta) <= vel:
                st["fisica_pos"][m] = goal
            else:
                st["fisica_pos"][m] = actual + (vel if delta > 0 else -vel)

    def get_observation(self):
        st = stub_state.state
        st["obs_count"] += 1
        if st["obs_count"] in st["obs_fail_at"]:
            raise RuntimeError("paquete perdido simulado en el bus")
        if st["obs_count"] > st["obs_limit"]:
            raise KeyboardInterrupt  # simula Ctrl+C tras N muestras
        n = st["obs_count"]
        if st["modo_fisica"]:
            self._avanzar_fisica()
            return {f"{m}.pos": st["fisica_pos"][m] for m in MOTORES
                    if m != st["missing_key"]}
        obs = {}
        for i, m in enumerate(MOTORES):
            if m == st["missing_key"]:
                continue
            obs[f"{m}.pos"] = 10.0 * i - 30.0 + 25.0 * math.sin(0.4 * n + i)
        return obs

    def send_action(self, accion):
        st = stub_state.state
        st["acciones"].append(dict(accion))
        for clave, valor in accion.items():
            st["fisica_goal"][clave[:-len(".pos")]] = float(valor)
        return dict(accion)

    def disconnect(self):
        st = stub_state.state
        st["connected"] = False
        if st["disconnect_raises"]:
            raise RuntimeError("fallo simulado al desconectar")
