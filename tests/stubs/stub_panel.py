"""Doble de pyserial para el PANEL del operador (Fase 3) — SCRIPTADO.

A diferencia de stub_serial (que emula el firmware del hub con timers),
este doble es determinista: las pruebas EMPUJAN las líneas que el panel
"emite" (stub_state["panel_rx"]) y leen todo lo que el host escribió
(stub_state["panel_tx"]). Identidad: si el puerto está en
stub_state["panel_puertos"], un PING recibe PONG PANEL automático (para
el probe); un puerto ajeno no responde nada. Se inyecta monkeypatcheando
panel._importar_serial — jamás un módulo llamado serial.py.

Knobs en stub_state:
  panel_puertos {ruta: True} · panel_rx [líneas str] · panel_tx [str]
  panel_open_fail {rutas} · panel_auto_pong (bool, default True)
  panel_abiertos / panel_cerrados (registro)
"""

import time

import stub_state


class SerialException(Exception):
    pass


class Serial:
    def __init__(self, port, baudrate=115200, timeout=0.1, write_timeout=1.0,
                 **kwargs):
        st = stub_state.state
        if port in st["panel_open_fail"]:
            raise SerialException(f"no se pudo abrir {port}")
        self.port = port
        self.timeout = timeout
        self._abierto = True
        st["panel_abiertos"].append(port)

    def _es_panel(self):
        return stub_state.state["panel_puertos"].get(self.port, False)

    def readline(self):
        st = stub_state.state
        if self._es_panel() and st["panel_rx"]:
            linea = st["panel_rx"].pop(0)
            return (linea + "\n").encode("ascii", "replace")
        time.sleep(min(self.timeout, 0.005))
        return b""

    def write(self, datos):
        st = stub_state.state
        if not self._abierto:
            raise SerialException("puerto cerrado")
        texto = datos.decode("ascii", "replace").strip()
        st["panel_tx"].append((self.port, texto))
        if self._es_panel() and texto == "PING" \
                and st.get("panel_auto_pong", True):
            st["panel_rx"].append("PONG PANEL")
        return len(datos)

    def reset_input_buffer(self):
        if self._es_panel():
            stub_state.state["panel_rx"].clear()

    def close(self):
        self._abierto = False
        stub_state.state["panel_cerrados"].append(self.port)
