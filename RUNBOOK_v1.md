# Runbook v1 — Teleoperación remota SO-ARM101 (líder-seguidor + láser)

Guía única para levantar y operar todo el sistema. Reúne lo que está repartido en los briefs, guías y READMEs.

---

## 1. Qué es el sistema

Un operador mueve con la mano un **brazo líder** (en su PC, probablemente Windows). Un **cliente** lee sus posiciones y las transmite por internet a un **servidor** en una Jetson, que mueve el **brazo follower** para que lo siga. El operador además tiene botones de **láser** y **PARO** (panel ESP32 con OLED), y el follower tiene un **láser** con su indicador (hub ESP32 con OLED). Toda la seguridad (límites, velocidad acotada, PARO, hombre-muerto, watchdogs) vive en el núcleo del servidor y en el firmware de los ESP32.

Modos: **local** (por la red Tailscale) o **remoto** (por un túnel público de Cloudflare). El mismo cliente sirve para ambos; solo cambia una URL.

---

## 2. Regla de oro (seguridad eléctrica)

**Follower = 12V. Líder = 5V. NUNCA cruzar los eliminadores.** Cada brazo con su propia fuente. (Aquí se quemó una placa por darle 12V al líder.)

Además: no conectar/desconectar servos con el brazo energizado; el láser real (KY-008) es Clase 2 — no apuntar a los ojos ni a superficies reflejantes.

---

## 3. Inventario de hardware

**Lado follower (en la Jetson):**
- Brazo follower SO-ARM101, **12V**, placa serial `5AAF219006` → `/dev/ttyACM0`.
- Hub ESP32 DevKit V1 (chip CP2102) → `/dev/ttyUSB0`: **láser en GPIO33** (por transistor 2N2222), **LED láser GPIO18**, **LED paro GPIO19**, **OLED I2C SDA=21/SCL=22**.
- Jetson Orin Nano (host `yahboom`), acceso `jetson@100.80.150.79` (Tailscale).

**Lado líder (en la PC del operador, Windows):**
- Brazo líder SO-ARM101, **5V**, placa correcta SKU 100011625. Su serial **cambia en cada conexión** → el cliente lo resuelve por *probe* (no por serial).
- Panel ESP32 DevKit V1 (CP2102): **botón láser GPIO4**, **botón PARO GPIO5**, **LED láser GPIO18**, **LED paro GPIO19**, **OLED SDA=21/SCL=22**.

---

## 4. Puesta a punto (una sola vez)

**Jetson:** entorno conda `lerobot`, repo `~/brazo_teleop` desplegado, `cloudflared` (arm64) en `~/cloudflared`, y las calibraciones del follower y del líder en `~/.cache/huggingface/lerobot/...`. `pyserial` instalado.

**Cliente Windows (`cliente_lider/`):** correr `instalar.bat` una vez (crea `.venv`, instala `pyserial` + `scservo_sdk` + `websocket-client`). El JSON de calibración del líder ya viaja con el cliente en `cliente_lider/teleoperators/so_leader/`.

**Firmware de los 2 ESP32:** flashear con Arduino IDE (instalar la librería **U8g2**): `esp32/panel_lider/` en el ESP32 del panel, `esp32/hub_salidas/` en el ESP32 del hub. Verify + Upload.

**Calibración del líder:** ya hecha (`lerobot-calibrate --teleop.type=so101_leader ... --teleop.id=my_awesome_leader_arm`); su JSON viaja con el cliente. Recalibrar solo si cambia el ensamblaje mecánico.

---

## 5. Levantar el sistema — modo LOCAL (Tailscale)

**Jetson** (SSH):
```bash
cd ~/brazo_teleop
printf 'token=<tu-token>\nmodo=local\nhost=100.80.150.79\nsin_esp32=no\n' > servidor.config
./arrancar.sh
```
Verifica en la consola: `Preflight OK` (6 servos), `[laser] Hub ESP32 iniciado`, `[esp32] conectado — /dev/ttyUSB0`. En la **OLED del hub**: `SERVIDOR OK` → `SIN CONTROLADOR`, LED de paro apagado.

> `sin_esp32=no` es lo que hace que el servidor conecte el hub del láser. Los valores del config usan **`si`/`no`** (en español), no yes/no.

**Windows (cliente):** conecta el líder (**5V**) y el panel. **Cierra el Arduino IDE / Serial Monitor** (si tiene abierto el COM del panel, el cliente no puede tomarlo). En `cliente_lider/config.txt`:
```
url=ws://100.80.150.79:8765/ws
token=<tu-token>
hz=30
```
Doble clic en `correr.bat`. Verifica: `[lider] líder encontrado en COMx`, `[panel] panel encontrado ...`, `[red] CONECTADO como controlador`. Las dos OLEDs deben pasar a `CONECTADO`.

---

## 6. Levantar el sistema — modo REMOTO (túnel Cloudflare)

**Jetson:**
```bash
cd ~/brazo_teleop
printf 'token=<tu-token>\nmodo=tunel\nsin_esp32=no\n' > servidor.config
./arrancar.sh
```
Imprime `url=wss://xxxx.trycloudflare.com/ws`. Cópiala.

**Windows:** en `config.txt` cambia solo la línea `url` por esa `wss://.../ws`. `correr.bat`.

**Seguridad del modo remoto:** la URL + el token dan control total del brazo. Compártelos solo con la persona indicada, por canal privado. Usa un token largo (20+ caracteres). Al terminar, Ctrl+C en la Jetson cierra el túnel y el servidor. La URL del quick tunnel es efímera (cambia cada vez).

---

## 7. Operar

- **Mover el líder** (con la mano, sin torque) → el follower lo sigue, acotado y seguro. Si sueltas el líder, cae; bájalo con la mano.
- **Botón LÁSER** (mantener) → enciende el láser del follower + LED láser (hub y panel) + OLED `LASER:on`. Soltar → apaga.
- **Botón PARO** → corta el torque del follower (el brazo **CAE**, tenlo bajo), apaga el láser, enciende el LED de paro (panel **y** hub) y las OLED muestran `PARO:ACTIVO`. **El PARO se enclava.**
- **REARMAR**: tecla **X** en la ventana del cliente (NO hay botón físico de rearme — a propósito, para que un roce no re-energice el brazo). Rearmar devuelve el torque y apaga el LED de paro.
- Teclado del cliente: **ESPACIO** = PARO (respaldo), **X** = rearmar, **ESC** = salir.
- El campo `FALLOS` de la OLED es el contador de fallos de lectura del líder; **0 = sano**.

---

## 8. Watchdogs / hombre-muerto (por qué el sistema es seguro)

- **Control (500 ms):** sin mensajes del controlador → el follower se **congela con torque** (no cae, no sigue moviéndose).
- **Láser del hub (1 s):** sin línea válida del servidor → el láser se apaga y latchea `TRIPPED`; nada se reenciende solo.
- **Enlace de las OLED (3 s):** sin tráfico → aviso `SIN ENLACE` y apagado del LED de paro (estado desconocido).
- **Intención del láser** (cliente y hub): reconciliada por estado; un botón "soltado" perdido no deja el láser pegado.

---

## 9. Apagar

- **Jetson:** `Ctrl+C` en `arrancar.sh` → ceremonia completa (avisa 3 s y apaga el torque; **el brazo cae**, déjalo bajo). En modo túnel también detiene cloudflared.
- **Windows:** `ESC` o cerrar la ventana → la OLED del panel muestra `CLIENTE CERRADO` y ~3 s después `SIN ENLACE`.

---

## 10. Solución de problemas

- **`[panel] no se encontró el panel`** → el Arduino IDE / Serial Monitor tiene tomado el COM del panel. Ciérralo y re-corre `correr.bat`.
- **El cliente no conecta (`getaddrinfo failed` / no responde)** → revisa la `url` del `config.txt`: local es `ws://100.80.150.79:8765/ws`, remoto es `wss://...trycloudflare.com/ws`. Y que el `token` sea idéntico en Jetson y cliente.
- **El servidor no encuentra el hub** → verifica `sin_esp32=no` y que el hub esté en `/dev/ttyUSB*` (CP2102). El servidor lo identifica por `PING→PONG`.
- **El COM/serial del líder o del panel cambió** → normal (la placa WCH cambia de serial); el cliente los encuentra por *probe*, no por serial.
- **Consola llena de `WARNING:root:Relative goal position ... clamped`** → cosmético (reconciliación correa/`max_relative_target`); el fix `CORREA_MAX=7.5` lo elimina.
- **`⚠ WATCHDOG / recuperado` repetido** → jitter de red; si molesta, subir `watchdog_ms` en `servidor.config`.
- **No hay `nano` en la Jetson** → escribe el config con `printf` (como arriba) o `sudo apt install nano`.
- **Transitorio del bus al conectar** (`Failed to write ... There is no status packet`) → reintenta y conecta solo; es benigno.

---

## 11. Dónde vive el código

- `brazo_teleop/` — servidor (`servidor_ws.py`, `nucleo.py`, `fuente_ws.py`, `esp32_hub.py`, `camara.py`, `brazo.py`, `arrancar.sh`, `arranque_jetson.py`) y cliente (`cliente_lider/`).
- `esp32/panel_lider/` y `esp32/hub_salidas/` — firmwares (repo aparte).
- Docs de arquitectura: `ARCHITECTURE.md`, `DECISIONS.md` (ADRs), `CONTEXT.md`. Briefs de cada fase: `BRIEF_*.md`. Instalación de LeRobot: `Guia_Instalacion_LeRobot_SO-ARM.md`.

---

*v1 — teleoperación líder-seguidor remota con láser, panel del operador y hub del follower. Validado en hardware.*
