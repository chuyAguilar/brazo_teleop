"""Chequeo de seguridad PREVIO de los servos, con scservo_sdk (bajo nivel).

Se ejecuta ANTES de abrir el puerto con LeRobot (nunca conviven: aquí el
puerto se abre y se CIERRA). Hace ping a los 6 servos y lee su byte de
error, voltaje y temperatura.

Regla del brief (sección 8.4): si algún servo reporta err != 0, avisar y
NO mover. Este módulo devuelve False en ese caso y el programa principal
aborta.

API VERIFICADA en la instalación (sección 4 del brief):
    PacketHandler(0), setBaudRate(1000000), ping(ph, id),
    read1ByteTxRx(ph, id, addr).
    Registros: Present_Voltage=62 (x0.1 V), Present_Temperature=63 (°C).
API INFERIDA del SDK estándar (NO verificada; por eso todo el chequeo está
protegido con try/except y diagnóstico, y existe --sin-preflight):
    PortHandler(puerto), openPort(), closePort(), getTxRxResult(),
    las tuplas de retorno (modelo, comm, err) / (dato, comm, err),
    y la constante COMM_SUCCESS (con fallback a 0).
"""

import traceback

from config import (
    BAUDRATE,
    MODELO_SERVO_ESPERADO,
    MOTORES,
    VOLTAJE_MAX_V,
    VOLTAJE_MIN_V,
)

REG_PRESENT_VOLTAGE = 62  # x0.1 V
REG_PRESENT_TEMPERATURE = 63  # °C

# Byte `err` del servo (bitácora del proyecto): bit0=voltaje, bit2=sobretemperatura,
# bit5=sobrecarga.
BITS_ERROR = {0: "voltaje", 2: "sobretemperatura", 5: "sobrecarga"}


def _decodificar_err(err: int) -> str:
    causas = [nombre for bit, nombre in BITS_ERROR.items() if err & (1 << bit)]
    desconocidos = err & ~sum(1 << b for b in BITS_ERROR)
    if desconocidos:
        causas.append(f"bits desconocidos (0x{desconocidos:02x})")
    return ", ".join(causas) if causas else f"0x{err:02x}"


def verificar_servos(puerto: str) -> bool:
    """Chequea los 6 servos. True = todo bien (se puede continuar).

    False = problema detectado o chequeo imposible -> NO continuar.
    Imprime el detalle de cada servo (modelo, err, voltaje, temperatura).
    """
    print("--- Preflight: chequeo de los 6 servos (scservo_sdk) ---")
    try:
        import scservo_sdk as scs
    except ImportError as e:
        print(f"  FALLO: no se pudo importar scservo_sdk: {e}")
        print("  Causa más probable: entorno sin activar ->  conda activate lerobot")
        print("  (scservo_sdk viene con la instalación de LeRobot [feetech].)")
        print("  Solo si el entorno está bien y aun así falla, reintenta con")
        print("  --sin-preflight y pega este error en el chat para corregir el chequeo.")
        return False

    comm_success = getattr(scs, "COMM_SUCCESS", 0)
    ph = None
    try:
        ph = scs.PortHandler(puerto)
        if not ph.openPort():
            print(f"  FALLO: no se pudo abrir el puerto {puerto}.")
            print("  ¿Permisos? (usuario en grupo 'dialout') ¿Otro programa usando el puerto?")
            return False
        if not ph.setBaudRate(BAUDRATE):
            print(f"  FALLO: no se pudo fijar el baudrate a {BAUDRATE}.")
            return False

        pk = scs.PacketHandler(0)
        todo_bien = True
        for motor_id, nombre in enumerate(MOTORES, start=1):
            modelo, comm, err = pk.ping(ph, motor_id)
            if comm != comm_success:
                try:
                    detalle = pk.getTxRxResult(comm)
                except Exception:
                    detalle = f"comm={comm}"
                print(f"  ✗ {nombre:<14} (id {motor_id}): NO RESPONDE ({detalle})")
                print("      Revisa: alimentación de 12V puesta, cables de 3 pines firmes,")
                print("      o si OTRO proceso está usando el puerto (cierra lerobot-teleoperate")
                print("      u otros scripts sobre el brazo). NUNCA reasientes cables con corriente.")
                todo_bien = False
                continue

            # Lecturas informativas (si fallan no bloquean, solo se anota)
            voltaje = temperatura = None
            v, c_v, _ = pk.read1ByteTxRx(ph, motor_id, REG_PRESENT_VOLTAGE)
            if c_v == comm_success:
                voltaje = v / 10.0
            t, c_t, _ = pk.read1ByteTxRx(ph, motor_id, REG_PRESENT_TEMPERATURE)
            if c_t == comm_success:
                temperatura = t

            texto_v = f"{voltaje:.1f}V" if voltaje is not None else "V=?"
            texto_t = f"{temperatura}°C" if temperatura is not None else "T=?"

            if err != 0:
                print(
                    f"  ✗ {nombre:<14} (id {motor_id}): err=0x{err:02x} "
                    f"({_decodificar_err(err)})  {texto_v}  {texto_t}"
                )
                if err & 1:
                    print(
                        "      ALARMA DE VOLTAJE: recuerda follower=12V, leader=5V. "
                        "NO cruzar eliminadores."
                    )
                todo_bien = False
                continue

            avisos = []
            if modelo != MODELO_SERVO_ESPERADO:
                avisos.append(f"modelo={modelo}, se esperaba {MODELO_SERVO_ESPERADO}")
            if voltaje is not None and not (VOLTAJE_MIN_V <= voltaje <= VOLTAJE_MAX_V):
                avisos.append(
                    f"voltaje fuera del rango esperado {VOLTAJE_MIN_V}-{VOLTAJE_MAX_V}V"
                )
            texto_avisos = f"  ⚠ {'; '.join(avisos)}" if avisos else ""
            print(
                f"  ✓ {nombre:<14} (id {motor_id}): err=0  {texto_v}  {texto_t}{texto_avisos}"
            )

        if todo_bien:
            print("--- Preflight OK: los 6 servos responden con err=0 ---")
        else:
            print("--- Preflight NO superado ---")
        return todo_bien

    except Exception:
        print("  FALLO inesperado durante el preflight:")
        traceback.print_exc()
        print("  Pega este error en el chat para corregir el chequeo.")
        return False
    finally:
        if ph is not None:
            try:
                ph.closePort()
            except Exception:
                pass
