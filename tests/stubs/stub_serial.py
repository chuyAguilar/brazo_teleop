"""Doble de pyserial que EMULA el firmware hub_salidas.ino (contrato §2 del
BRIEF de Fase 1): PING->PONG, LASER 1 ON/OFF->OK, STATUS, STOP, ERR ante
basura, y el watchdog de 1 s con latch TRIPPED que solo limpian los comandos
de mando. Se inyecta monkeypatcheando esp32_hub._importar_serial — NUNCA se
llama serial.py (sombrearía a pyserial).

Knobs en stub_state: esp_puertos {ruta: {"responde": bool}}, esp_write_falla,
esp_silencio, esp_basura_arranque, esp_watchdog_s, esp_escrituras (registro
con timestamps), esp_abiertos / esp_cerrados.
"""

import time

import stub_state


class SerialException(Exception):
    pass


class Serial:
    def __init__(self, port, baudrate=115200, timeout=0.2, write_timeout=1.0,
                 exclusive=False):
        st = stub_state.state
        if port not in st["esp_puertos"]:
            raise SerialException(f"no existe el puerto {port}")
        if st["esp_puertos"][port].get("ocupado"):
            raise SerialException(
                f"could not open port {port}: Device or resource busy")
        self.port = port
        self.timeout = timeout
        self.exclusive = exclusive
        self._abierto = True
        self._rx = []          # líneas pendientes (bytes)
        st["esp_abiertos"].append((time.monotonic(), port))
        st["esp_kwargs"].append({"port": port, "exclusive": exclusive})
        # ---- firmware virtual ----
        self._salida_on = False
        self._wd_ultimo = time.monotonic()
        self._wd_tripped = False
        if st["esp_basura_arranque"]:
            self._rx.extend([b"\x1b[0;32mrst:0x1 (POWERON_RESET)\x1b[0m\n",
                             b"configsip: 0, SPIWP:0xee\n"])

    # ---- superficie de pyserial usada por esp32_hub ----

    @property
    def in_waiting(self):
        self._watchdog()
        if stub_state.state["esp_ruido_continuo"]:
            return 999  # siempre hay basura disponible
        return sum(len(x) for x in self._rx)

    def readline(self):
        self._watchdog()
        if stub_state.state["esp_ruido_continuo"]:
            # cable dañado: líneas de basura sin fin (no-protocolo)
            return b"\x00\xff\xfe RUIDO \x00\n"
        if self._rx:
            return self._rx.pop(0)
        time.sleep(min(self.timeout, 0.01))  # emula el timeout de lectura
        return b""

    def write(self, datos):
        st = stub_state.state
        if not self._abierto:
            raise SerialException("puerto cerrado")
        if st["esp_write_falla"]:
            raise SerialException("write falló (simulado)")
        texto = datos.decode("ascii", "replace")
        st["esp_escrituras"].append((time.monotonic(), self.port, texto))
        if st["esp_silencio"]:
            return len(datos)  # el ESP32 calla (cable medio muerto)
        if not st["esp_puertos"][self.port].get("responde", True):
            return len(datos)  # dispositivo equivocado: mudo
        for linea in texto.split("\n"):
            self._procesar(linea.strip())
        return len(datos)

    def reset_input_buffer(self):
        self._rx.clear()

    def close(self):
        self._abierto = False
        stub_state.state["esp_cerrados"].append(self.port)

    # ---- firmware virtual (contrato hub_salidas.ino) ----

    def _watchdog(self):
        wd_s = stub_state.state["esp_watchdog_s"]
        if not self._wd_tripped and time.monotonic() - self._wd_ultimo >= wd_s:
            self._salida_on = False
            self._wd_tripped = True

    def _procesar(self, linea):
        if not linea:
            return
        self._watchdog()
        mayus = " ".join(linea.upper().split())  # colapsa espacios
        if mayus == "PING":
            self._wd_ultimo = time.monotonic()
            self._rx.append(b"PONG\n")
        elif mayus == "STATUS":
            self._wd_ultimo = time.monotonic()
            s = (f"STATUS LASER1={'ON' if self._salida_on else 'OFF'} "
                 f"WATCHDOG={'TRIPPED' if self._wd_tripped else 'OK'}\n")
            self._rx.append(s.encode("ascii"))
        elif mayus == "STOP":
            self._salida_on = False
            self._wd_ultimo = time.monotonic()
            self._wd_tripped = False
            self._rx.append(b"OK\n")
        elif mayus.startswith("LASER 1 "):
            accion = mayus.split()[-1]
            if accion in ("ON", "OFF"):
                self._salida_on = (accion == "ON")
                self._wd_ultimo = time.monotonic()
                self._wd_tripped = False
                self._rx.append(b"OK\n")
            else:
                self._rx.append(b"ERR accion invalida (ON u OFF)\n")
        elif mayus.startswith("LED PARO ") or mayus.startswith("LINEA ") \
                or mayus == "LIMPIAR":
            # hub v2: LED de paro y OLED — SIN ack; alimentan el watchdog
            # pero NO limpian el latch TRIPPED (solo los mandos lo limpian)
            if mayus.startswith("LED PARO ") \
                    and mayus.split()[-1] not in ("ON", "OFF"):
                self._rx.append(b"ERR led invalido\n")
            else:
                self._wd_ultimo = time.monotonic()
        else:
            self._rx.append(b"ERR comando desconocido\n")
