"""Stub de scservo_sdk con la API que usa preflight.py."""

import stub_state

COMM_SUCCESS = 0

REG_PRESENT_VOLTAGE = 62
REG_PRESENT_TEMPERATURE = 63


class PortHandler:
    def __init__(self, port):
        self.port = port
        self.abierto = False

    def openPort(self):
        self.abierto = True
        return True

    def setBaudRate(self, baud):
        return True

    def closePort(self):
        self.abierto = False


class PacketHandler:
    def __init__(self, protocol_end):
        assert protocol_end == 0, "el brief especifica PacketHandler(0)"

    def ping(self, ph, servo_id):
        st = stub_state.state
        st["ping_called"].append(servo_id)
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
