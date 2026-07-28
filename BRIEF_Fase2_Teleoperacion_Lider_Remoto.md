# BRIEF — Fase 2: Teleoperación líder-seguidor REMOTA (cliente del líder en Windows)

**Para:** el agente del proyecto (Fable 5 / Claude Code en Windows).
**De:** revisión de arquitectura (Cowork).
**Fecha:** 2026-07-24.
**Estado previo:** Fase 1 (láser/ESP32) terminada. El sistema ya teleopera el follower remotamente por navegador (botones/sliders) con video, watchdog, PARO y túnel Cloudflare. Ahora se agrega un **brazo líder físico** como fuente de control, ubicado en la **máquina del operador remoto**.

---

## 0. Regla de oro del trabajo (igual que en Fase 1)

Por CADA cambio: (1) un **commit** git; (2) **actualizar los 3 docs** (`ARCHITECTURE.md`, `DECISIONS.md`, `CONTEXT.md`); (3) **pruebas constantes** (regresión de las 130 + pruebas nuevas). No hay hardware en la nube; se codifica, se prueba, se itera. Cowork revisa el código real antes de correrlo en hardware.

⚠️ **REGLA DE ORO DE VOLTAJE (crítica — aquí se quemó una placa):** el **líder va a 5V** en su placa correcta (SKU 100011625, "Servo Driver Board for LeRobot"); el **follower a 12V**. NUNCA cruzar los eliminadores.

---

## 1. Qué se quiere lograr

El operador remoto **mueve con la mano un brazo líder** físico (SO-ARM101, 6 servos Feetech, torque APAGADO para poder moverlo), conectado por USB a **su** máquina (probablemente Windows). Un **cliente ligero** en esa máquina lee las 6 posiciones del líder y las **transmite por WebSocket** al servidor de la Jetson, que mueve el **follower** para que lo siga. El navegador del operador queda para ver el **video**.

Topología: **líder + cliente en la máquina remota → internet (túnel Cloudflare / LAN / Tailscale) → servidor en la Jetson → follower**. El líder NO se conecta a la Jetson.

**Restricción central del usuario:** el cliente debe ser **lo más plug-and-play posible** de instalar en Windows (venv + instalador).

---

## 2. Decisiones de diseño ya tomadas (por Cowork, con el usuario)

1. **Cliente LIGERO, sin lerobot completo ni PyTorch.** Leer 6 servos solo necesita paquetes puros-Python (sin compilar): `pyserial`, `scservo_sdk` (Feetech SDK) y un cliente WebSocket (`websocket-client` o `websockets`). Torch/lerobot en Windows es lo que rompe la instalación y NO se necesita para leer.
2. **Calibración una sola vez.** El líder se calibra UNA vez (con lerobot, en la Jetson o un equipo de desarrollo) y el **JSON de calibración viaja con el cliente**. El operador remoto no instala lerobot ni calibra; el cliente ligero solo LEE ese JSON y reimplementa la normalización (raw ticks → -100..100 con homing offset + rango). *(Opción futura: un wizard de calibración ligero en el propio cliente; por ahora, ship-the-JSON.)*
3. **Mismo código local y remoto.** El cliente recibe la dirección del servidor como argumento: IP LAN/Tailscale del Jetson para validar de cerca, o la URL `wss://...trycloudflare.com` para remoto. Idéntico binario/código.
4. **El navegador = espectador de video.** El control lo lleva el cliente del líder (es "el controlador"); el navegador se conecta aparte solo para ver la cámara.
5. **Reutilizar TODA la seguridad del núcleo.** El cliente manda POSES; el servidor las convierte en **deltas hacia la pose del líder cada tick** y `bucle_control` les aplica clamp/correa/tope-por-tick/PARO/hombre-muerto — sin tocar el bucle.

---

## 3. Arquitectura — dos partes

### 3.1 Cliente del líder (nuevo, en `cliente_lider/`, corre en Windows)

Carpeta autocontenida y portable. Responsabilidades:

- **Resolver el puerto del líder** en Windows (COMx) **por PROBE de protocolo**, NO por serial. HALLAZGO CONFIRMADO EN HARDWARE (2026-07-29): la placa correcta del líder (WCH 1a86) **genera un serial distinto en cada replug** (visto 5B90041154 / 5B90040973 / 5B7B015218), así que by-id/serial NO sirve para identificarla. Método: enumerar los COM candidatos (`pyserial.tools.list_ports`, filtrando por VID de WCH 1a86 si ayuda a acotar), y para cada uno **abrir el bus Feetech y pingear los 6 servos (IDs 1-6)**; quedarse con el puerto donde responden. Igual patrón que el hub del ESP32 (identificación por protocolo).
- **Abrir el bus Feetech** con `scservo_sdk` a 1 Mbaud, **DESACTIVAR el torque** de los 6 servos (el líder se mueve con la mano) y confirmar que responden (ping, err=0). Recordar el voltaje: 5V.
- **Leer las 6 posiciones** a ~20–30 Hz y **normalizarlas** con la calibración (JSON): por motor, `norm = f(raw, homing_offset, range_min, range_max)` a escala -100..100 (misma que usa el follower). wrist_roll es RANGE_M100_100 igual que los demás (ver CONTEXT.md).
- **Transmitir por WebSocket** al servidor: autenticar con el token, y mandar `{type:"objetivo", pos:{...}}` cada ciclo (sirve también de heartbeat). Manejar reconexión.
- **Controles de seguridad del operador**: teclas/botones para **PARO** y **rearmar** (mandan `{type:"paro"}` / `{type:"rearmar"}`), y soltar todo al cerrar. Un `Ctrl+C` cierra limpio.
- **NO** renderiza video (eso es el navegador). Puede imprimir en consola el estado que le devuelve el servidor.

**Dependencias (todas puras-Python, sin compilar):** `pyserial`, `scservo_sdk` (feetech-servo-sdk), y `websocket-client` (síncrono, más simple) o `websockets` (asyncio). Recomiendo `websocket-client` por simplicidad de instalación y de hilo.

### 3.2 Lado servidor (Jetson) — cambio ADITIVO

- **Nuevo mensaje `objetivo`** en `servidor_ws.py::_procesar_mensaje` (región solo-controlador, tras la guardia de identidad `ws is estado.controlador`): valida que `pos` sea dict de motores conocidos con floats finitos; lo pasa a la fuente. Sirve de heartbeat (alimenta el watchdog como `set_control`).
- **`FuenteWebSocket` gana un modo pose** (aditivo): `set_objetivo_pose(pose)` guarda la última pose del líder bajo lock + refresca `_ultimo_mensaje`. En `sondear()`, cuando `vivo` y hay pose fresca, en vez de (o además de) los `_activos` de botones, produce `deltas[m] = pose[m] - estado.objetivo[m]` por motor. El núcleo ya limita eso con la **correa** (cuánto puede alejarse el objetivo de la posición real), el **tope por tick** (velocidad máx del follower) y el **clamp a límites**. Si el líder salta, el follower lo sigue *gradual y acotado*, nunca de golpe.
  - Limpiar la pose en los mismos puntos que `_activos` (paro, desconexión, no-vivo) para que un stream viejo no reanime el movimiento.
  - Decidir precedencia botones vs pose: recomiendo que, mientras haya stream de pose fresco, se ignoren los botones (una sola modalidad de control a la vez). Documentarlo (ADR).
- **Tuning**: el tope-por-tick y la correa deben permitir seguir el movimiento humano normal sin latigazos ni lag excesivo. Exponer/ajustar por config; validar en hardware.

---

## 4. Instalador plug-and-play (Windows)

Objetivo: que el operador pase de cero a operando con **un doble-clic / un comando**.

- Carpeta `cliente_lider/` con: el código, `requirements.txt` (las 3 deps puras-Python), el **JSON de calibración** del líder, y scripts:
  - `instalar.bat` (o `.ps1`): verifica Python, crea un **venv** local (`.venv`), `pip install -r requirements.txt`. Sin torch → segundos, sin compilar.
  - `correr.bat`: activa el venv y lanza el cliente con la dirección del servidor y el token (pedidos por argumento o un `config.txt` local, NUNCA hardcodeados).
- **Stretch (más plug-and-play aún):** empaquetar con **PyInstaller** a un `.exe` único (sin necesidad de Python instalado). Evaluar después de que el cliente funcione; el serial + el JSON embebido complican, así que no bloquear la Fase 2 con esto.
- Documentar en un `README` del cliente: conectar el líder a 5V, enchufar USB, correr `instalar.bat` una vez, luego `correr.bat` con la URL + token.

---

## 5. Validación local primero (mismo código)

1. **Local:** líder en la máquina Windows (o la del desarrollador), cliente apuntando a la **IP LAN/Tailscale del Jetson**; follower en la Jetson. Verificar que el follower sigue al líder con seguridad. Red simple, fácil de depurar.
2. **Remoto:** el MISMO cliente apuntando a la **URL de Cloudflare** (`wss://`). Solo cambia la dirección.

---

## 6. Seguridad (además del voltaje 5V)

- **Líder sin torque** (se mueve con la mano). Si el operador lo suelta, el líder cae por gravedad; el follower intentaría seguirlo, pero **clamp + correa + tope-por-tick + límites** lo contienen (se mueve acotado, no de golpe). Aun así, avisar en el README que suelten el líder con cuidado.
- **Hombre-muerto**: sin pose en `watchdog_ms` → el follower CONGELA con torque activo (ya existe). El stream de pose ES el heartbeat.
- **PARO**: corta torque del follower y (Fase 1) apaga el láser. El cliente debe tener un PARO accesible (tecla/botón). El del navegador y el de cualquier cliente siguen valiendo.
- **Identidad/token**: el cliente es "el controlador"; aplica la guardia `ws is estado.controlador` y el token. Un espectador (navegador) no puede mandar poses.
- **Tope-por-tick como límite de velocidad**: es la red de seguridad contra un movimiento brusco del líder. Ajustar con cuidado.

---

## 7. Pruebas

**Unitarias (sin hardware):**
- Normalización de la calibración: raw ticks → -100..100 con casos límite (fuera de rango, wrist_roll).
- Conversión pose→deltas en `FuenteWebSocket`: pose fresca → deltas hacia ella; watchdog vencido → cero + pose limpiada; paro/desconexión limpian la pose; precedencia botones vs pose.
- Cliente: parseo del JSON, resolución de COM (con `list_ports` simulado), reconexión, PARO/rearmar, cierre limpio. Serial simulado (como en el hub del ESP32; NO llamar el módulo de prueba `serial.py`).

**Integración local (hardware):** líder Windows → server Jetson en LAN → el follower sigue; latencia y suavidad; PARO desde el cliente corta; soltar el líder no dispara latigazo; hombre-muerto congela.

**Integración remota (hardware):** lo mismo por el túnel Cloudflare (`wss://`).

**Regresión:** las 130 pruebas de Fase 1 intactas (el cambio es aditivo).

---

## 8. Docs a actualizar

- `ARCHITECTURE.md`: nueva fuente/modo pose y el cliente remoto del líder (diagrama del flujo líder→cliente→WS→núcleo→follower).
- `DECISIONS.md`: ADRs — (a) cliente ligero sin lerobot/torch; (b) calibrar-una-vez-ship-JSON; (c) pose→deltas reusando el núcleo; (d) precedencia botones vs pose; (e) mismo cliente local/remoto.
- `CONTEXT.md`: invariantes — líder 5V; líder sin torque; el stream de pose es heartbeat; tope-por-tick = límite de velocidad; normalización debe empatar con la calibración del follower. Fila en "si tocas X".
- `README` del cliente (`cliente_lider/README.md`): instalación y uso plug-and-play.

---

## 9. Orden de trabajo sugerido (un commit por paso, con pruebas)

1. **Calibrar el líder** una vez (lerobot) y guardar el JSON. *(Paso de hardware del usuario; coordinar comandos.)*
2. Lado servidor: mensaje `objetivo` + modo pose en `FuenteWebSocket` (aditivo) + tests. Commit.
3. Cliente ligero `cliente_lider/`: lectura del líder + normalización + stream WS + PARO/rearmar + reconexión + tests con serial y WS simulados. Commit.
4. Instalador (`instalar.bat`/`correr.bat` + venv + requirements + README). Commit.
5. Validación **local** (líder Windows → Jetson LAN). Ajustar tope-por-tick/correa. Commit con resultados.
6. Validación **remota** (túnel Cloudflare). Commit.
7. (Stretch) empaquetar `.exe` con PyInstaller.

**Preguntas abiertas para confirmar antes de codear el paso 2/3:**
- El serial de la placa del líder NO es estable (cambia cada replug) → el puerto se resuelve por PROBE de servos, no por serial (ver §3.1). Confirmar en Windows con `python -m serial.tools.list_ports -v` cuántos COM aparecen y su VID (WCH 1a86) para acotar candidatos.
- Frecuencia del stream de pose (arranco con 30 Hz; el watchdog del server es 500 ms).
- ¿Precedencia: mientras hay pose, se ignoran los botones del navegador? (recomendado sí).
