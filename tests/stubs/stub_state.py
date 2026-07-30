"""Estado compartido entre los stubs y el driver de pruebas."""

_DEFAULTS = {
    "ping_err": {},          # id -> byte err simulado
    "ping_fail": set(),      # ids que no responden (comm != COMM_SUCCESS)
    "ping_called": [],
    "connect_called": 0,
    "connect_calibrate_arg": None,
    "connect_raises": False,
    "connect_fail_veces": 0,  # fallos transitorios antes de conectar bien
    "obs_limit": 10,         # tras N get_observation -> KeyboardInterrupt (simula Ctrl+C)
    "obs_count": 0,
    "obs_fail_at": set(),    # números de llamada que fallan con RuntimeError (transitorio)
    "missing_key": None,     # motor a omitir en la observación
    "no_bus": False,
    "bus_no_disable": False,
    "disconnect_raises": False,
    "torque_off": False,
    "connected": False,
    "vitales_volt_raw": 121,  # registro crudo (x0.1 V) devuelto por sync_read
    "vitales_temp_raw": 35,
    # --- cámara (stub de cv2) ---
    "cam_ok": {0: True, 2: True},      # índices que abren
    "cam_entrega": {0: True, 2: False},  # índices que ENTREGAN frame
    "cam_muertas": set(),              # dejan de entregar en caliente
    "cam_lecturas": 0,
    "enable_fail": False,       # enable_torque() lanza (rearme fallido)
    # --- ESP32 (stub_serial: doble de pyserial + firmware virtual) ---
    "esp_puertos": {},           # ruta -> {"responde": bool}
    "esp_write_falla": False,
    "esp_silencio": False,
    "esp_basura_arranque": False,
    "esp_watchdog_s": 1.0,
    "esp_escrituras": [],        # (t, puerto, texto)
    "esp_abiertos": [],          # (t, puerto)
    "esp_cerrados": [],
    "esp_kwargs": [],            # kwargs de cada Serial() (exclusive, etc.)
    "esp_ruido_continuo": False,  # readline devuelve basura sin fin
    "disable_fail_veces": 0,    # disable_torque() falla N veces (transitorio)
    "vitales_fail_veces": 0,    # sync_read falla N veces (transitorio)
    # --- cliente ligero del LÍDER (Fase 2; stub scservo_sdk extendido) ---
    "lider_puertos": {},        # ruta -> True: SOLO ahí responden los pings
    "lider_pos": {},            # id -> Present_Position crudo (sign-mag bit 15)
    "lider_homing": {},         # id -> Homing_Offset crudo (sign-mag bit 11)
    "lider_read_fail": set(),   # ids cuyo read2ByteTxRx falla (transitorio)
    "lider_open_fail": set(),   # rutas cuyo openPort falla
    "lider_torque": [],         # escrituras (ruta, id, addr, valor)
    "lider_write_falla": False,
    # --- panel del operador (Fase 3; stub_panel.py, scriptado) ---
    "panel_puertos": {},        # ruta -> True: ahí vive el panel
    "panel_rx": [],             # líneas que el panel "emite" (las empuja el test)
    "panel_tx": [],             # (ruta, línea) escritas por el host
    "panel_open_fail": set(),
    "panel_auto_pong": True,    # PING -> PONG PANEL automático (probe)
    "panel_abiertos": [],
    "panel_cerrados": [],
    # Física simulada para la V2: la posición sigue al objetivo con vel. limitada
    "modo_fisica": False,
    "fisica_pos": {m: 0.0 for m in ["shoulder_pan", "shoulder_lift", "elbow_flex",
                                    "wrist_flex", "wrist_roll", "gripper"]},
    "fisica_goal": {},
    "fisica_vel": 5.0,        # unidades por lectura
    "atascados": set(),       # motores que no se mueven (correa)
    "acciones": [],           # todas las acciones enviadas con send_action
}

state = dict(_DEFAULTS)


def reset():
    state.clear()
    state.update({k: (v.copy() if isinstance(v, (dict, list, set)) else v)
                  for k, v in _DEFAULTS.items()})
