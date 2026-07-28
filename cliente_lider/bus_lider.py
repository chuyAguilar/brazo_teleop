"""Bus Feetech del LÍDER (scservo_sdk, bajo nivel) para el cliente ligero.

Regla de oro física: el líder va a 5V (placa SKU 100011625) y se opera SIN
torque — se mueve con la mano. Este módulo:
  1. abre el puerto a 1 Mbaud y hace ping a los 6 servos (err=0);
  2. APAGA el torque de los 6 (imprescindible: con torque, el líder no se
     puede mover a mano y forcejearlo daña los engranes);
  3. VERIFICA que el Homing_Offset en la EEPROM de cada servo coincide con
     el JSON de calibración — el STS3215 aplica el offset él mismo, así que
     si la EEPROM no coincide con el JSON, la normalización estaría en otro
     frame y el follower iría a poses EQUIVOCADAS: se aborta;
  4. lee Present_Position de los 6 y devuelve la pose normalizada.

API de scservo_sdk: ping/read1ByteTxRx verificados en hardware por el
preflight del proyecto; read2ByteTxRx/write1ByteTxRx son del mismo SDK
(inferidos: todo protegido con try/except y diagnóstico).

Las pruebas monkeypatchean `_importar_scs` para inyectar un doble del SDK
(nunca un módulo llamado serial.py / scservo_sdk.py que sombree al real).
"""

import time

from normalizacion import (
    BIT_SIGNO_HOMING_OFFSET,
    MOTORES,
    REG_HOMING_OFFSET,
    REG_PRESENT_POSITION,
    REG_TORQUE_ENABLE,
    decode_sign_magnitude,
    leer_posicion_normalizada,
)

BAUDRATE = 1_000_000
MODELO_ESPERADO = 777  # STS3215


def _importar_scs():
    """scservo_sdk, importado tarde (las pruebas monkeypatchean ESTA función)."""
    try:
        import scservo_sdk
        return scservo_sdk, ""
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


class BusLider:
    """Dueño del puerto serie del líder. Uso:
        bus = BusLider(puerto, calibracion)
        bus.abrir()          # ping + torque OFF + verificación de EEPROM
        pose = bus.leer_pose()   # dict motor -> unidades normalizadas (o None)
        bus.cerrar()
    """

    def __init__(self, puerto: str, calibracion: dict):
        self.puerto = puerto
        self.calibracion = calibracion
        self._ph = None
        self._pk = None
        self._scs = None
        self._comm_ok = 0
        self.fallos_seguidos = 0   # lecturas fallidas consecutivas (diagnóstico)

    # ------------------------------------------------------------------

    def abrir(self) -> None:
        """Abre y deja el líder listo. Lanza RuntimeError con diagnóstico
        claro si algo impide operar con seguridad."""
        scs, detalle = _importar_scs()
        if scs is None:
            raise RuntimeError(
                f"no se pudo importar scservo_sdk ({detalle}). "
                "Instala las dependencias: pip install -r requirements.txt")
        self._scs = scs
        self._comm_ok = getattr(scs, "COMM_SUCCESS", 0)

        ph = scs.PortHandler(self.puerto)
        if not ph.openPort():
            raise RuntimeError(
                f"no se pudo abrir {self.puerto} (¿otro programa lo tiene "
                "abierto? ¿el líder sigue enchufado?)")
        if not ph.setBaudRate(BAUDRATE):
            ph.closePort()
            raise RuntimeError(f"no se pudo fijar {BAUDRATE} baud en {self.puerto}")
        self._ph = ph
        self._pk = scs.PacketHandler(0)

        try:
            self._ping_todos()
            self._apagar_torque()
            self._verificar_homing_eeprom()
        except Exception:
            self.cerrar()
            raise

    def _ping_todos(self) -> None:
        for motor_id, nombre in enumerate(MOTORES, start=1):
            modelo, comm, err = self._pk.ping(self._ph, motor_id)
            if comm != self._comm_ok:
                raise RuntimeError(
                    f"{nombre} (id {motor_id}) no responde en {self.puerto}. "
                    "Revisa el 5V del líder y los cables de 3 pines. "
                    "RECUERDA: líder=5V, follower=12V — NUNCA cruzarlos.")
            if err != 0:
                raise RuntimeError(
                    f"{nombre} (id {motor_id}) reporta err=0x{err:02x}. "
                    "Con un servo en error no se opera (¿voltaje? líder=5V).")
            if modelo != MODELO_ESPERADO:
                print(f"[lider] AVISO: {nombre} reporta modelo {modelo} "
                      f"(se esperaba {MODELO_ESPERADO}).")

    def _apagar_torque(self) -> None:
        """Torque OFF en los 6: el líder se mueve con la MANO."""
        for motor_id, nombre in enumerate(MOTORES, start=1):
            comm, err = self._pk.write1ByteTxRx(
                self._ph, motor_id, REG_TORQUE_ENABLE, 0)
            if comm != self._comm_ok or err != 0:
                raise RuntimeError(
                    f"no se pudo apagar el torque de {nombre} (id {motor_id}): "
                    f"comm={comm} err={err}. NO muevas el líder a la fuerza "
                    "con torque puesto.")

    def _verificar_homing_eeprom(self) -> None:
        """La EEPROM de cada servo debe traer el MISMO homing_offset que el
        JSON: el servo aplica ese offset a Present_Position, así que un
        desajuste significa que la calibración del JSON no corresponde a
        ESTE líder (o se recalibró después) — normalizaríamos en otro frame
        y el follower iría a poses equivocadas. Se aborta, no se adivina."""
        for motor, cal in self.calibracion.items():
            motor_id = cal["id"]
            crudo, comm, err = self._pk.read2ByteTxRx(
                self._ph, motor_id, REG_HOMING_OFFSET)
            if comm != self._comm_ok or err != 0:
                raise RuntimeError(
                    f"no se pudo leer el Homing_Offset de {motor} "
                    f"(comm={comm} err={err})")
            eeprom = decode_sign_magnitude(crudo, BIT_SIGNO_HOMING_OFFSET)
            if eeprom != cal["homing_offset"]:
                raise RuntimeError(
                    f"Homing_Offset de {motor} NO coincide: EEPROM={eeprom}, "
                    f"JSON={cal['homing_offset']}. El JSON no corresponde a "
                    "este líder (¿se recalibró?). Actualiza el JSON del "
                    "cliente con el de la calibración vigente — con el frame "
                    "equivocado el follower iría a poses ERRÓNEAS.")

    # ------------------------------------------------------------------

    def leer_pose(self):
        """Pose normalizada {motor: valor} o None si ALGÚN motor falló esta
        vuelta (el bus half-duplex tiene transitorios conocidos: se salta el
        ciclo entero — una pose parcial congelaría articulaciones sueltas y
        una pose corrupta movería mal). El llamador decide reintentar."""
        pose = {}
        for motor, cal in self.calibracion.items():
            crudo, comm, err = self._pk.read2ByteTxRx(
                self._ph, cal["id"], REG_PRESENT_POSITION)
            if comm != self._comm_ok or err != 0:
                self.fallos_seguidos += 1
                return None
            pose[motor] = leer_posicion_normalizada(motor, crudo, self.calibracion)
        self.fallos_seguidos = 0
        return pose

    def cerrar(self) -> None:
        if self._ph is not None:
            try:
                self._ph.closePort()
            except Exception:
                pass
            self._ph = None


def probar_puerto(puerto: str, espera_s: float = 0.0) -> int:
    """PROBE de identificación: ¿cuántos de los 6 servos del líder responden
    en este puerto? (0-6). NUNCA lanza: un puerto ajeno (u ocupado) devuelve
    0 y el llamador sigue con el siguiente candidato."""
    scs, _ = _importar_scs()
    if scs is None:
        return 0
    comm_ok = getattr(scs, "COMM_SUCCESS", 0)
    ph = None
    try:
        ph = scs.PortHandler(puerto)
        if not ph.openPort():
            return 0
        if not ph.setBaudRate(BAUDRATE):
            return 0
        if espera_s > 0:
            time.sleep(espera_s)
        pk = scs.PacketHandler(0)
        respondieron = 0
        for motor_id in range(1, len(MOTORES) + 1):
            try:
                _, comm, _ = pk.ping(ph, motor_id)
            except Exception:
                return respondieron
            if comm == comm_ok:
                respondieron += 1
        return respondieron
    except Exception:
        return 0
    finally:
        if ph is not None:
            try:
                ph.closePort()
            except Exception:
                pass
