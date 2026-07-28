"""Stub de scservo_sdk con la API que usan preflight.py (servidor) y
bus_lider.py (cliente ligero del líder, Fase 2).

Extensión LÍDER (aditiva; el comportamiento del preflight no cambia):
- `lider_puertos` en stub_state ({ruta: True}): si NO está vacío, los pings
  solo responden en esos puertos (emula el probe multi-COM de Windows).
- `lider_pos` {id: crudo_2_bytes} — Present_Position (signo-magnitud bit 15).
- `lider_homing` {id: crudo} — Homing_Offset EEPROM (signo-magnitud bit 11).
- `lider_read_fail` (set de ids) — read2ByteTxRx falla (transitorio del bus).
- `lider_open_fail` (set de rutas) — openPort devuelve False.
- `lider_torque` — registro de escrituras (ruta, id, addr, valor).
- `lider_write_falla` — write1ByteTxRx falla.
"""

import stub_state

COMM_SUCCESS = 0

REG_PRESENT_VOLTAGE = 62
REG_PRESENT_TEMPERATURE = 63
REG_HOMING_OFFSET = 31
REG_PRESENT_POSITION = 56


class PortHandler:
    def __init__(self, port):
        self.port = port
        self.abierto = False

    def openPort(self):
        if self.port in stub_state.state["lider_open_fail"]:
            return False
        self.abierto = True
        return True

    def setBaudRate(self, baud):
        return True

    def closePort(self):
        self.abierto = False


class PacketHandler:
    def __init__(self, protocol_end):
        assert protocol_end == 0, "el brief especifica PacketHandler(0)"

    def _puerto_responde(self, ph):
        puertos = stub_state.state["lider_puertos"]
        return not puertos or puertos.get(ph.port, False)

    def ping(self, ph, servo_id):
        st = stub_state.state
        st["ping_called"].append(servo_id)
        if not self._puerto_responde(ph):
            return 0, -1000, 0
        if servo_id in st["ping_fail"]:
            return 0, -1000, 0
        return 777, COMM_SUCCESS, st["ping_err"].get(servo_id, 0)

    def getTxRxResult(self, comm):
        return f"[TxRxResult] comm={comm}"

    def read1ByteTxRx(self, ph, servo_id, addr):
        if addr == REG_PRESENT_VOLTAGE:
            return 121, COMM_SUCCESS, 0  # 12.1 V
        if addr == REG_PRESENT_TEMPERATURE:
            return 33, COMM_SUCCESS, 0
        return 0, COMM_SUCCESS, 0

    def read2ByteTxRx(self, ph, servo_id, addr):
        st = stub_state.state
        if not self._puerto_responde(ph) or servo_id in st["lider_read_fail"]:
            return 0, -1000, 0
        if addr == REG_HOMING_OFFSET:
            return st["lider_homing"].get(servo_id, 0), COMM_SUCCESS, 0
        if addr == REG_PRESENT_POSITION:
            return st["lider_pos"].get(servo_id, 2048), COMM_SUCCESS, 0
        return 0, COMM_SUCCESS, 0

    def write1ByteTxRx(self, ph, servo_id, addr, valor):
        st = stub_state.state
        if st["lider_write_falla"] or not self._puerto_responde(ph):
            return -1000, 0
        st["lider_torque"].append((ph.port, servo_id, addr, valor))
        return COMM_SUCCESS, 0
