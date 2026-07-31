# brazo_teleop — Control del brazo SO-ARM101 (follower) con LeRobot

conda activate lerobot
cd ~/brazo_teleop
export BRAZO_TOKEN='<tu token>'
python servidor_ws.py --host 100.80.150.79 --sin-esp32

Control del brazo follower, construido por capas validadas:

- **V1: monitor de solo lectura — VALIDADA en hardware (2026-07-15).** Sus rangos reales ya están integrados en `config.py`.
- **V2: control por teclado — VALIDADA en hardware (2026-07-15)**, incluida la escala de `wrist_roll`. Su bucle (`nucleo.py`) es el núcleo que reutilizan las capas siguientes.
- **Servidor WebSocket — fase (a): VALIDADA en hardware (2026-07-17)**, watchdog incluido.
- **Página web — fase (b): VALIDADA en hardware**, en producción por el **túnel Cloudflare (paso 5, validado: se controla desde el celular con datos móviles)**.
- **Cámara (paso 4) — fase (a): VALIDADA en hardware (Jetson).** Video MJPEG de la webcam en la misma página, auto-detección y control simultáneo confirmados.
- **Cámara — fase (b): en producción en la Jetson.** Selector de cámara, re-escaneo y toggle «ocultar video» en la página (solo cambió `web/index.html`; el servidor no se tocó).
- **Fase 2 (teleoperación líder-seguidor remota) — pasos 2 y 3 hechos:** el servidor convierte poses del líder en deltas acotados con toda la seguridad del núcleo (modo pose, ADR-022), y el **cliente ligero** ([cliente_lider/](cliente_lider/README.md), sin lerobot ni torch: 3 deps puras-Python) lee el líder (5V, sin torque), normaliza con la fórmula EXACTA de lerobot (EEPROM verificada contra el JSON al arrancar) y transmite a 30 Hz — mismo código en LAN y por el túnel. COM por probe (el serial del WCH cambia al replug). El **instalador doble-clic** está probado en un Windows real, y el **GATE LOCAL PASÓ EN HARDWARE (2026-07-29)**: 6 articulaciones sin inversiones, ±100 clavado en topes, seguridad (brusco→acotado, soltar→baja acotado, PARO, hombre-muerto) OK, `POSE_TOPE_POR_TICK` afinado a **8.0** ([cliente_lider/VALIDACION_PASO5.md](cliente_lider/VALIDACION_PASO5.md)). Sigue el paso 6: lo mismo por el túnel Cloudflare (`wss://`).
- **Fase 3 (panel físico del operador) — código listo, PENDIENTE de validar en hardware:** un segundo ESP32 en la máquina del operador (botones LÁSER/PARO + OLED + 2 LEDs) integrado en el cliente ([cliente_lider/panel.py](cliente_lider/panel.py), ADR-028): PARO por flanco con reconciliación desde el `ESTADO` periódico, láser hold-to-fire donde el `ESTADO` es la autoridad (un flanco perdido jamás lo deja pegado), OLED/LEDs con el estado REAL del servidor, probe por `PONG PANEL`, y 100% opcional (sin panel, todo sigue).
- **Hub v2 (LED de paro + OLED del hub) — código listo, PENDIENTE de validar en hardware:** el servidor refleja en el hub el paro latcheado (`LED PARO ON|OFF` en cada latido del heartbeat del láser — ADR-029) y pinta su OLED con estado real (láser confirmado, paro, operador conectado), on-change + refresco. El control del láser (Fase 1) no cambió; el follower queda con UN láser.
- **Fase 1 (láser por hub ESP32) — pasos 1-5 hechos, PENDIENTE de validar en hardware:** la cadena va de la pantalla al cable — botón **hold-to-fire** en la página con indicador del estado real (ADR-021) → intención hombre-muerto en la fuente WS → decisión en el núcleo (`set_laser(deseo AND no-paro)` cada tick, ADR-019) → `HiloEsp32` aislado (ADR-018/020). Verificada sin hardware con serial emulado y E2E de navegador. Falta el paso 6: prueba en la Jetson con el ESP32 y el LED reales. Firmware `hub_salidas.ino` (Fase 0) ya validado en hardware.

## ⚠️ SEGURIDAD — leer antes de conectar nada

1. **Voltaje: follower → 12V, leader → 5V. NUNCA cruzarlos.** 12V en un servo de 7.4V dispara la alarma de sobrevoltaje (err bit0, LED parpadeando). Etiqueta los eliminadores.
2. **NUNCA conectes o desconectes un servo o la placa con la corriente puesta** (hot-plug): puede quemar la placa controladora (ya ocurrió, incidente 2026-06-22).
3. El `err` de los servos se verifica **al arrancar** (preflight): si algún servo reporta `err != 0`, el programa avisa y **no continúa**. Durante el monitoreo se vigilan **voltaje y temperatura** por el bus (si la instalación lo permite; el programa avisa si no) — no es un re-chequeo completo de `err`.
4. En V1 el programa intenta **apagar el torque** para que muevas el brazo a mano. Antes de cortarlo (y antes de desconectar si el torque sigue activo) **se detiene y pide Enter**: sostén el brazo en ese momento, porque sin torque cae por gravedad.

## Requisitos

- Jetson Orin Nano (host `yahboom`, usuario `jetson`) con el entorno instalado: conda env `lerobot` (LeRobot 0.4.4, fork Seeed), usuario en grupo `dialout`. (La guía original del laptop, `Guia_Instalacion_LeRobot_SO-ARM.md`, sigue siendo la referencia del setup.)
- Brazo follower conectado por USB (placa con serial `5AAF219006`) y alimentado a **12V**.
- La calibración existente con id `my_awesome_follower_arm` (no se recalibra: `connect(calibrate=False)`).

## Copiar a la Jetson (desde la PC Windows)

Desde PowerShell (NO desde la sesión SSH), en la carpeta que contiene `brazo_teleop`. **Borra primero la copia del Linux**: la carpeta `.git` que viaja con el proyecto tiene archivos de solo lectura y hace fallar la segunda copia con `Permission denied` (además, así los archivos renombrados/eliminados no dejan copias viejas):

```powershell
cd "C:\Users\aguil\Claude\Projects\Brazos robot"
ssh jetson@100.80.150.79 "rm -rf ~/brazo_teleop"
scp -r brazo_teleop jetson@100.80.150.79:~/
```

(Los dos comandos, en ese orden, en cada iteración.)

## V1 — Monitor de solo lectura

```bash
conda activate lerobot
cd ~/brazo_teleop
python v1_monitor.py
```

Qué hace, en orden:

1. Resuelve el puerto por serial en `/dev/serial/by-id/` (los `ttyACM` se reordenan).
2. **Preflight**: ping a los 6 servos con `scservo_sdk` y lectura de `err`, voltaje y temperatura. Si algún servo tiene `err != 0` o no responde, aborta sin tocar nada.
3. Conecta con LeRobot usando la calibración existente (`calibrate=False`).
4. **Pide Enter con el brazo sostenido** y entonces intenta **apagar el torque** para que lo muevas a mano (si el método no existe en esta versión de LeRobot, lo reporta y sigue en solo lectura — en ese caso el estado del torque puede ser incierto: no sueltes el brazo hasta comprobar que opone resistencia).
5. Imprime las 6 posiciones a ~10 Hz con el **mín/máx observado** por articulación, y cada ~2 s los **vitales** del bus (voltaje/temperatura, con alerta si salen de rango).
6. `Ctrl+C`: desconecta limpio (torque off) y escribe `rangos_observados.json` junto al código. Si el torque seguía activo, antes de desconectar pide Enter (al desconectar el torque se apaga y el brazo cae).

Opciones:

| Opción | Efecto |
|---|---|
| `--plano` | Una línea por muestra en vez de redibujar (para copiar/pegar; combina bien con `--hz 2`). Se activa solo si la salida no es un terminal |
| `--hz N` | Frecuencia de muestreo (por defecto 10) |
| `--con-torque` | No intenta apagar el torque (el brazo sostiene su posición) |
| `--sin-preflight` | Omite el chequeo de servos (solo si el chequeo en sí falla) |

**Criterio de aceptación:** con el monitor corriendo, mueve **cada articulación a mano por todo su rango** (suavemente, hasta los topes). Excepción: **`wrist_roll` es giro continuo** (la calibración lo excluye): dale una vuelta suave en cada sentido, sin buscar topes. Los números deben cambiar de forma coherente y, al salir, la tabla de rangos debe reflejar los topes reales. **Lo que hay que pegar en el chat es la tabla final de rangos** (o `rangos_observados.json`) junto con los mensajes de arranque — no hacen falta las miles de muestras intermedias.

## V2 — Control por teclado

```bash
conda activate lerobot
cd ~/brazo_teleop
python v2_teleop_teclado.py
```

Necesita **terminal interactiva** (la sesión SSH normal sirve; no redirigir stdin). **Despeja el área alrededor del brazo antes de empezar.** Al conectar, el torque queda ACTIVO y el objetivo inicial es la posición actual: no hay ningún salto de arranque.

Esquema de teclas (fila superior = `+`, fila del medio = `−`; mantener pulsada = movimiento continuo):

| Articulación | + | − |
|---|---|---|
| 1 shoulder_pan (base) | `Q` | `A` |
| 2 shoulder_lift (hombro) | `W` | `S` |
| 3 elbow_flex (codo) | `E` | `D` |
| 4 wrist_flex (muñeca) | `R` | `F` |
| 5 wrist_roll (giro) | `T` | `G` |
| 6 gripper (garra) | `Y` hacia 100 | `H` hacia 0 |

`ESPACIO` = **paro de emergencia**: corta el torque al instante — **el brazo queda SUELTO y CAE por gravedad** — y deja de enviar · `X` = rearmar (refresca el objetivo a la posición actual y reactiva el torque, sin salto) · `ESC`/`Ctrl+C` = salir limpio · `1`/`2` = paso ÷2/×2. En el gripper, confirma en la primera prueba cuál extremo es abrir y cuál cerrar. Las flechas y demás teclas de navegación se ignoran (no las uses). Si la pantalla se congela, `Ctrl+Q`.

Capas de seguridad del bucle (`nucleo.py`):

1. **Clamp** a los límites reales observados en V1, con margen hacia el centro del 5% (1% en el gripper, para no perder cierre). Tabla en `config.py:LIMITES`. Si una articulación arranca fuera de los límites (reposando en un tope), **reentra gradualmente** al ritmo del paso — nunca salta.
2. **Cambio máximo por tick = el paso**, siempre en el sentido de la tecla.
3. **Correa**: el objetivo nunca se adelanta a la posición real más de ±7.5 unidades (siempre por debajo del `max_relative_target` de LeRobot — ADR-027) — si una articulación se atasca o choca, el objetivo deja de avanzar.
4. **`max_relative_target=8`** de LeRobot recorta además cada envío.
5. **Paro de emergencia** con `ESPACIO` (prioridad absoluta: anula cualquier otra orden del mismo instante y se reintenta si el bus falló); rearme explícito con `X`.
6. Al salir con torque activo, pide **Enter con el brazo sostenido** antes de desconectar (al desconectar el torque se apaga y el brazo cae).

**`wrist_roll`** es rotación continua (sin topes mecánicos), pero está en la **misma escala −100..100** que el resto (`norm mode RANGE_M100_100`, confirmado en hardware). Se maneja igual que las demás articulaciones: mismo paso, misma correa, con un **clamp manual de (−95, 95)** que le deja casi una vuelta completa de forma segura (`config.py:LIMITES_MANUALES`).

Opciones: `--paso N` (incremento inicial, 0.25–2.0), `--hz N` (frecuencia del bucle, 5–30, por defecto 15), `--sin-preflight`.

**Criterio de aceptación:** cada tecla mueve la articulación esperada, lento y suave; los límites detienen el movimiento en los topes definidos; el PARO corta el torque al instante y `X` rearma sin salto; la salida es limpia. Prueba en este orden:

1. **Paro y salida limpia** — con el brazo en posición baja/plegada o sosteniéndolo con la otra mano (al pulsar ESPACIO cae).
2. Una sola articulación con `--paso 0.25`.
3. El resto de articulaciones.
4. Llevar una articulación a su límite y verificar que se detiene sin golpe.
5. `wrist_roll` con `T`/`G`: ahora gira a la misma velocidad que el resto y se detiene en el clamp (−95, 95).

## Servidor WebSocket — fase (a): transporte + watchdog

Teleoperación por red reutilizando el mismo `bucle_control` (hereda clamp, correa, guardia de dirección, paro/rearme). **Requiere una dependencia nueva** en el entorno:

```bash
conda activate lerobot
pip install aiohttp pyserial
```
(`pyserial` es para el hub ESP32 del láser — Fase 1; sin él, el servidor
funciona igual y solo se deshabilita el láser.)

### Arrancar el servidor (en la Jetson) — plug-and-play

Una sola vez: copia la config y pon el token (vive SOLO en la Jetson,
`servidor.config` está en `.gitignore`):

```bash
cd ~/brazo_teleop
cp servidor.config.ejemplo servidor.config
nano servidor.config          # token=..., modo=local|tunel, host=IP-Tailscale
```

Y desde entonces, un comando (activa conda, chequea dependencias y arranca):

```bash
./arrancar.sh
```

- `modo=local` → imprime la página (`http://IP:8765/`) y la URL del cliente
  (`ws://IP:8765/ws`).
- `modo=tunel` → arranca servidor **y** `~/cloudflared` juntos, y al salir el
  túnel imprime la URL **`wss://.../ws` lista para pegar** en el `config.txt`
  del cliente del líder (log del túnel en `tunel.log`).
- **Ctrl+C apaga con la ceremonia completa** (torque off avisado). El
  lanzador jamás mata al servidor: en modo local el script hace `exec` (el
  proceso ES el servidor) y en túnel solo espera y luego para cloudflared
  (ADR-026). Si falta algo (env `lerobot`, aiohttp, pyserial, cloudflared),
  el error dice exactamente qué instalar.

Arranque manual (equivalente, por si quieres controlar todo a mano):

```bash
conda activate lerobot
cd ~/brazo_teleop
export BRAZO_TOKEN='un-token-largo-y-unico'   # OBLIGATORIO: sin token no arranca
python servidor_ws.py                          # escucha solo en 127.0.0.1
python servidor_ws.py --host 100.80.150.79     # expone al tailnet (para probar desde Windows)
```

**Seguridad remota:** en remoto NADIE sostiene el brazo. Déjalo en **posición segura** (bajo/plegado) antes de operar y antes de apagar el servidor — al apagar (Ctrl+C) el torque se corta tras un aviso de 3 s y el brazo cae. El **watchdog** congela el brazo (deltas cero, torque activo sosteniendo; el objetivo pendiente se repliega a la posición real) si el controlador deja de mandar mensajes por más de 500 ms o su conexión se cierra; **nunca** corta torque — eso es solo del PARO explícito. Además, el servidor manda PING de protocolo cada 5 s: si la red de un cliente muere en silencio (wifi caído, laptop suspendido), su conexión se libera en segundos.

**Roles:** el primer cliente autenticado es el **controlador**; los demás entran como **espectadores** (solo lectura). Si el controlador se desconecta, los espectadores **siguen siendo espectadores**: el control lo toma la **siguiente conexión nueva** (reconecta para tomarlo). Excepción deliberada de seguridad: el **PARO se acepta de cualquier cliente autenticado** (quien esté viendo el brazo debe poder detenerlo); el rearme, solo del controlador.

Opciones del servidor:

| Opción | Efecto |
|---|---|
| `--host IP` | Interfaz donde escuchar (por defecto `127.0.0.1`; `100.80.150.79` para el tailnet). Bindear a todas las interfaces está bloqueado |
| `--puerto N` | Puerto (por defecto 8765) |
| `--paso N` | Paso inicial 0.25–2.0 (recomendado `--paso 0.25` en la primera sesión por red) |
| `--hz N` | Frecuencia del bucle de control (5–30, por defecto 15) |
| `--watchdog-ms N` | Timeout del hombre-muerto (200–2000, por defecto 500) |
| `--sin-preflight` | Omite el chequeo de servos (solo si el chequeo en sí falla) |
| `--camara N` | Fuerza el índice de webcam (por defecto: auto-detección) |
| `--sin-camara` | Deshabilita el video por completo |
| `--puerto-esp32 RUTA` | Fuerza el puerto serie del hub ESP32 (por defecto: detección por PING→PONG; un `ttyACM` se rechaza siempre) |
| `--sin-esp32` | Deshabilita el láser por completo (no se abre serie alguno) |

**Láser (Fase 1):** el servidor arranca el hub ESP32 en segundo plano (tolerante: sin ESP32, el control sigue y la telemetría lo dice). Solo el **controlador** puede pedir el láser (mensaje `{"type":"laser","active":true|false}`, bool estricto); un espectador tiene el PARO, que además apaga el láser y borra la intención. El broadcast de estado lleva el estado **real** confirmado por el firmware (`laser: {conectado, encendido, watchdog, detalle}`; `null` = deshabilitado). Al apagar el servidor, el `STOP` sale por el cable antes de morir el proceso; si algo muere feo, el watchdog de 1 s del propio ESP32 apaga la salida.

### Cliente de prueba (fase a)

Desde la propia Jetson u otra máquina del tailnet (necesita `aiohttp` y los `.py` del proyecto):

```bash
python cliente_prueba.py --token 'el-token'                                # localhost
python cliente_prueba.py --url ws://100.80.150.79:8765/ws --token 'el-token'
```

Comandos: `m <motor|1-6> <+|->` (mantener), `s` (soltar todo), `mover <motor> <+|-> <seg>` (el `paro` sigue disponible durante el movimiento), `paro`, `rearmar`, `paso <v>`, `salir` — y los dos de la **prueba del watchdog**: `congelar` (pausa el heartbeat con el socket abierto → el brazo debe congelarse en <1 s) y `matar` (mata el proceso de golpe → el servidor suelta los controles al detectar el cierre). `Ctrl+C` en el cliente también detiene el brazo (el cierre del WS congela). **Tras un congelado del watchdog los controles quedan SUELTOS por seguridad**: `latir` reanuda el heartbeat, y hay que re-emitir `m ...` para volver a mover — no es un bug.

**Secuencia de validación del servidor — fase (a), con el cliente de consola** (primera sesión con `--paso 0.25`; VALIDADA en hardware 2026-07-17):

1. `mover 4 + 1` mueve wrist_flex y se detiene solo.
2. `paro` corta torque — **con el brazo en posición baja/plegada: al parar, cae** — y `rearmar` recupera sin salto.
3. Con `m 3 +` activo, `congelar` → el brazo se detiene en <1 s **con torque puesto** (el servidor imprime `⚠ WATCHDOG: ...`). `latir` + `m 3 +` para volver a mover.
4. De nuevo moviéndose, `matar` → el servidor imprime `controlador desconectado: controles sueltos` y el brazo se detiene. Reconecta el cliente (vuelve a ser controlador).

⚠ El respaldo de autenticación `?token=` del WS es SOLO para pruebas contra `127.0.0.1`: **jamás lo uses contra la URL del túnel** (la URL con el token maestro atravesaría — y podría quedar registrada en — el edge de Cloudflare). Por el túnel, siempre auth por primer mensaje (la página y `cliente_prueba.py` ya lo hacen así).

### Página web — fase (b)

Con el servidor corriendo, abre **`http://<IP-del-servidor>:8765/`** en cualquier navegador (desde Windows por el tailnet: `http://100.80.150.79:8765/`, con el servidor arrancado con `--host 100.80.150.79`). Es una sola página autocontenida ([web/index.html](web/index.html)), sin dependencias externas; funciona con mouse y con toque (móvil).

- **Token + Conectar**, con indicador de color: gris = sin conectar, verde = conectado (dice si CONTROLAS o eres espectador), rojo = desconectado.
- **Mantener pulsado** `+`/`−` mueve la articulación; al soltar (o al salir el puntero del botón, perder el foco la pestaña, u ocultarse) se detiene. Barra + número muestran la posición en vivo.
- **⛔ PARO** grande siempre visible (corta torque: el brazo cae) y **Rearmar** (solo controlador, solo en paro). El paro funciona también como espectador.
- **🔦 Láser** (si el servidor tiene hub ESP32): botón **hold-to-fire** — mantener = encendido, soltar = apagado. También se apaga al perder el foco la pestaña, ocultarla, cerrarla, quedarse sin datos frescos, **al enterarse de un PARO** (aunque lo pulse otro) y al rearmar; tras cualquiera de esas, hace falta **volver a pulsar** (orden fresca). El indicador de al lado muestra el estado **real** que confirma el firmware: verde = encendido confirmado, gris = apagado, ámbar = ESP32 desconectado (con el motivo). Los espectadores lo ven pero no pueden dispararlo. Con `--sin-esp32` la tarjeta no aparece.
- **Paso** ajustable con el rango que anuncia el servidor.
- Si la conexión se cae: la página suelta todo, marca DESCONECTADO y el watchdog del servidor congela el brazo. Reconexión manual con «Conectar».
- Como **espectador** (ya hay controlador): controles deshabilitados con aviso; ves las posiciones en vivo y puedes dar PARO.
- Si los datos del servidor dejan de llegar >1,5 s, la página **suelta los controles y bloquea el movimiento** (banner ámbar): nunca se pilota a ciegas con las posiciones congeladas.

**Secuencia de validación de la fase (b)** (servidor con `--paso 0.25 --host 100.80.150.79`; brazo en posición baja/plegada):

1. Abrir `http://100.80.150.79:8765/` desde Windows, conectar con el token → indicador verde «CONTROLAS el brazo».
2. Mantener/soltar cada articulación (`+`/`−`): se mueve mientras pulsas y se congela al soltar; la barra y el número siguen la posición.
3. **⛔ PARO** (recuerda: el brazo cae) → banner rojo; **Rearmar** → recupera sin salto y sin ningún movimiento espontáneo.
4. Abrir una **segunda pestaña**, conectar → espectador: no puede mover, ve posiciones, y su **PARO sí corta** (rearma desde la primera pestaña).
5. **Cerrar la pestaña del controlador de golpe con un movimiento activo** → en la consola del servidor: `controlador desconectado: controles sueltos`; el brazo se congela en <1 s. Reconectar: vuelve a ser controlador.
6. En móvil (opcional): mismo flujo con toque.

Reporta latencia percibida, cualquier movimiento no ordenado (especialmente tras un rearme) y los mensajes del servidor.

### Cámara — video en vivo (paso 4, fase a)

Video MJPEG de una webcam USB en la misma página, servido por el mismo servidor (y por el mismo túnel). **La cámara es totalmente opcional y NUNCA afecta al control**: sin webcam (o si falla en caliente) el servidor arranca, el control funciona igual y la página muestra «📷 Cámara no disponible».

- **Auto-detección al arrancar**: se enumeran los `/dev/video*`, se prueba cuáles **entregan frame** de verdad y se etiquetan con su nombre (`/sys/class/video4linux/videoN/name`). Se usa la primera que funcione; `--camara N` fuerza una e `--sin-camara` deshabilita el video.
- **Captura en hilo dedicado** (OpenCV, ya instalado con LeRobot): buffer de último frame con lock; 640×480 @ 15 fps, JPEG 70 (ajustable en `config_ws.py`); si la cámara falla, reintento suave cada 3 s.
- **`GET /camara`**: stream MJPEG (máx. 3 simultáneos). **`GET /camaras`**: lista detectada. Ambos requieren el **token de sesión** (`?s=...`) que el servidor emite al autenticar el WS — el `BRAZO_TOKEN` real jamás va en una URL. La sesión muere con la conexión y su stream se corta solo.
- Mensajes WS (solo controlador): `{"type":"camara","indice":N}` cambia de cámara sin reiniciar; `{"type":"reescanear_camaras"}` re-escanea si conectas una después.
- **Fase (b) — controles en la página** (bajo el video): **selector de cámara** (índice + nombre; el controlador cambia y el stream reconecta solo en ~1-2 s; los espectadores lo ven deshabilitado con la activa marcada y sincronizada), botón **↻ re-escanear** (solo controlador; la webcam recién conectada aparece en el selector de todos) y **«Ocultar video»** (local, para cualquier rol: corta el stream y ahorra datos móviles; «Mostrar video» lo restaura; nada puede relanzar un video oculto).
- La webcam va **conectada directo a la Jetson** (no por hub, igual que los brazos).

**Validación de la cámara — paso 4, fase (a)** (webcam USB conectada directo):

1. Arrancar el servidor → la consola lista las cámaras detectadas, dice **cuál quedó activa** y con qué modo real se abrió (`cámara N abierta: WxH @ fps`).
2. Abrir la página → el video aparece sobre los controles (el placeholder solo hasta el primer frame).
3. **Mover el brazo con el video corriendo**: el control no debe degradarse (referencia con brazo simulado: 53.3 acciones/s con y sin 3 streams).
4. **Desconectar la webcam en caliente** → el control sigue, y en la página el video se corta y aparece el placeholder «sin señal» (nunca un frame congelado que parezca en vivo). Reconectarla → el video vuelve solo.
5. Arrancar **sin webcam enchufada** (sin `--sin-camara`): consola `[camara] Sin webcams: el video queda deshabilitado` y el control funciona; enchufarla y pedir re-escaneo.
6. `--sin-camara` → todo funciona sin video.
7. Seguridad: `curl -i "http://127.0.0.1:8765/camara"` (sin `?s=`) → `401 sesión inválida`; ídem `/camaras`.

Reporta fluidez y latencia del video por el túnel (si va pesado, bajamos fps/calidad/resolución en `config_ws.py`).

**Validación de la cámara — fase (b)** (con el servidor corriendo y la página abierta):

1. **Selector**: cambiar de cámara desde el dropdown → el video vuelve con la nueva en ~1-2 s, **con el control del brazo activo** durante el cambio.
2. **Espectador** (segunda pestaña/celular): ve el selector deshabilitado con la activa marcada, y se le actualiza solo cuando el controlador cambia.
3. **Hot-plug + ↻**: conectar una webcam nueva en caliente y pulsar re-escanear → aviso «buscando cámaras…», luego «Re-escaneo: N cámara(s)», y la nueva aparece en el selector de todos (la activa se conserva).
4. **«Ocultar video»** corta el stream (placeholder «Video oculto») y NADA lo relanza (ni cambios de cámara ni caídas/vueltas de la webcam) hasta pulsar **«Mostrar video»**.
5. Arrancar el servidor **sin webcam**, conectarla después y re-escanear → el selector muestra «— ninguna activa —» hasta que el controlador elige una (elegirla activa el video).
6. En el **celular**: la fila de cámara no desborda ni tapa la barra de ⛔ PARO; la tarjeta «Paso por pulso» sigue visible al fondo del scroll.

## Hub ESP32 (láser) — diagnóstico rápido en consola

El hub habla solo por la consola del servidor. Qué significan sus líneas:

- `ESP32: conectado en /dev/ttyUSBx` — PING→PONG confirmado; el láser queda OFF hasta que alguien lo pida.
- `ningún candidato sirvió (...)` — revisa cable/puerto; el motivo real por candidato va entre paréntesis (busy = otro proceso tiene el puerto).
- `watchdog del ESP32 se DISPARÓ EN SESIÓN` — el heartbeat se retrasó >1 s con el puerto vivo: mira carga de CPU o cable; el TRIPPED de justo tras conectar es normal (reset por DTR).
- `intención de láser RANCIA` — quien decide dejó de reafirmar `set_laser(True)` (>2 s) y el hub mandó OFF por seguridad.

## Pruebas (sin hardware, en cualquier PC)

Las suites de regresión viven en `tests/` con dobles de `lerobot`, `cv2`,
`scservo_sdk` y `pyserial` (`tests/stubs/`): no tocan puerto serie, brazo ni
webcam. Dependencias: `pip install aiohttp Pillow`. Se corren una a una:

```bash
python tests/test_v1.py      # 19 escenarios: monitor V1
python tests/test_v2.py      # 42 casos: núcleo + teclado + hub (láser y LED de paro) + constitución
python tests/test_ws.py      # 42 casos: servidor WS (sockets reales) + láser + modo pose
python tests/test_camara.py  # 15 casos: cámara + MJPEG
python tests/test_esp32.py   # 25 casos: hub ESP32 (firmware emulado, v2: LED paro + OLED)
python tests/test_lider.py   # 13 casos: cliente del líder (normalización exacta, probe, full-stack)
python tests/test_arranque.py #  7 casos: lanzador Jetson (config, URL del túnel, argv sin token)
python tests/test_panel.py   #  9 casos: panel del operador (flancos, ESTADO, OLED/LEDs)
```

Cada una imprime `N/N casos PASS`; crean sus dispositivos falsos
(`tests/fake-*`, `tests/by-id*`) al vuelo y están ignorados por git.

## Estructura

| Archivo | Rol |
|---|---|
| `config.py` | Constantes del hardware y de seguridad (serial, id, límites reales, pasos) |
| `puerto.py` | Resuelve el puerto por serial en `/dev/serial/by-id/` |
| `preflight.py` | Chequeo previo de servos (err/voltaje/temp) con `scservo_sdk` |
| `brazo.py` | Envoltorio del `SO101Follower` (conectar con reintentos, leer, enviar, torque, vitales) |
| `nucleo.py` | Bucle de control genérico + interfaz `FuenteDeComandos` (núcleo del futuro servidor WebSocket) |
| `teclado.py` | `FuenteTeclado`: stdin en crudo vía termios, sin dependencias, funciona por SSH |
| `v1_monitor.py` | V1: monitor de solo lectura |
| `v2_teleop_teclado.py` | V2: control por teclado |
| `config_ws.py` | Constantes de la capa de red y de la cámara (watchdog, heartbeat, token, bind, fps/calidad/streams del video) |
| `fuente_ws.py` | `FuenteWebSocket`: buffer thread-safe + watchdog (misma interfaz que el teclado) |
| `servidor_ws.py` | Servidor HTTP+WS: hilo de control + hilo de red, token, roles, cierre limpio |
| `cliente_prueba.py` | Cliente de consola de la fase (a), con las pruebas del watchdog |
| `web/index.html` | Página de teleoperación (fase b): panel autocontenido HTML+CSS+JS servido por `servidor_ws.py`, sin dependencias externas |
| `camara.py` | Captura de webcam en hilo dedicado, aislada del control (detección, buffer JPEG, reintentos) |
| `config_esp32.py` | Constantes del hub ESP32 del láser (baudios, heartbeat, timeouts) |
| `esp32_hub.py` | `HiloEsp32`: serial del ESP32 en hilo aislado (láser; Fase 1 — pendiente de cablear al servidor) |
| `cliente_lider/` | Cliente ligero del líder para la máquina del operador (Fase 2; ver su README) |
| `arrancar.sh` + `arranque_jetson.py` | Arranque plug-and-play del servidor en la Jetson (local o túnel; ADR-026) |
| `tests/` | Suites de regresión sin hardware (173 casos) + stubs de lerobot/cv2/scservo/pyserial |
| `rangos_observados.json` | Generado por V1 al salir: mín/máx real por articulación |

## Próximo

- **Futuro:** WebRTC como optimización de latencia del video (MJPEG basta para un brazo lento).
