# CONTEXT — Reglas, límites de seguridad y guía de desarrollo

> Este documento es para **cuando vayas a tocar el código**. Reúne las **reglas
> de negocio**, los **límites de seguridad concretos** de los servos, los
> **invariantes que no se deben romper** al refactorizar, y una guía práctica de
> "si tocas X, cuidado con Y" — especialmente pensada para cuando uses la IA para
> refactorizar sin romper las garantías de seguridad.
>
> Todos los valores salen de `config.py`, `config_ws.py` y `config_esp32.py`.
> Si cambian ahí, cambian aquí.

---

## 1. Reglas de oro (físicas, no negociables)

Estas están **antes** que cualquier consideración de software. Vienen de la
bitácora del proyecto (`README.md` §Seguridad) y de incidentes reales.

1. **Voltaje: follower → 12V, leader → 5V. NUNCA cruzarlos.** 12V en un servo de
   7.4V dispara la alarma de sobrevoltaje (`err` bit0, LED parpadeando).
   Etiqueta físicamente los eliminadores.
2. **NUNCA conectes ni desconectes un servo o la placa con la corriente puesta**
   (hot-plug): puede quemar la placa controladora. **Ya ocurrió** (incidente
   2026-06-22).
3. **Sin torque, el brazo cae por gravedad.** Antes de cortar el torque (PARO, o
   al desconectar), **sostén el brazo** o déjalo en posición baja/plegada. En
   remoto **nadie lo sostiene**: déjalo en posición segura antes de operar y
   antes de apagar.
4. **Despeja el área** alrededor del brazo antes de mover nada.
5. La webcam y los brazos van **conectados directo a la Jetson** (no por hub USB).

---

## 2. Límites de seguridad concretos de los servos

### Alimentación y temperatura (`config.py:41-47`)

| Parámetro | Valor | Significado |
|---|---|---|
| Voltaje esperado follower | **12 V** | Alimentación correcta del follower |
| `VOLTAJE_MIN_V` | 10.5 V | Por debajo → alerta en pantalla |
| `VOLTAJE_MAX_V` | 13.0 V | Por encima → alerta (¿fuente equivocada?) |
| `TEMP_MAX_C` | 65 °C | A partir de aquí se alerta (el STS3215 protege por hardware ~70 °C) |

El byte `err` de cada servo se decodifica así (`preflight.py:37`):
`bit0 = voltaje`, `bit2 = sobretemperatura`, `bit5 = sobrecarga`.

### Bus y servos (`config.py:31-33`)

| Parámetro | Valor |
|---|---|
| `BAUDRATE` | 1 000 000 (1 Mbaud, half-duplex) |
| `MODELO_SERVO_ESPERADO` | 777 (Feetech STS3215) |
| Nº de motores | 6 (ids de bus 1..6) |

### Rangos por articulación

Los motores, en orden de id de bus (`config.py:22-29`):

| id | Motor | Rol |
|---|---|---|
| 1 | `shoulder_pan` | rotación de la base |
| 2 | `shoulder_lift` | hombro (sube/baja) |
| 3 | `elbow_flex` | codo |
| 4 | `wrist_flex` | muñeca arriba/abajo |
| 5 | `wrist_roll` | giro de la muñeca (rotación **continua**) |
| 6 | `gripper` | garra |

**Rangos reales observados en V1** (unidades normalizadas; validados en hardware
2026-07-15, `config.py:82-93`):

| Motor | mín observado | máx observado |
|---|---|---|
| `shoulder_pan` | −100.0 | 100.0 |
| `shoulder_lift` | −100.0 | 87.4 |
| `elbow_flex` | −95.78 | 98.72 |
| `wrist_flex` | −100.0 | 100.0 |
| `gripper` | 0.2 | 100.0 |
| `wrist_roll` | *rotación continua — no aplica* | |

**Límites efectivos** (`LIMITES`, el clamp duro de la V2): son los rangos
observados **con un margen de seguridad hacia el centro** — 5% general, 1% en el
gripper (`config.py:105-116`). `wrist_roll` se fija a mano a **(−95, 95)** por ser
giro continuo sin topes (`config.py:95-100`).

> ⚙️ **El valor exacto de cada límite efectivo se calcula al importar** (función
> `_con_margen`, `config.py:109-111`). La V2 lo **imprime al arrancar**
> (`v2_teleop_teclado.py:69-81`): esa es la fuente de verdad de los números
> exactos. Aproximadamente: `shoulder_pan` ≈ (−90, 90), `shoulder_lift` ≈
> (−90.6, 78.0), `elbow_flex` ≈ (−86.1, 89.0), `wrist_flex` ≈ (−90, 90),
> `gripper` ≈ (1.2, 99.0), `wrist_roll` = (−95, 95).

### Parámetros de movimiento (`config.py:119-154`)

| Parámetro | Valor | Qué controla |
|---|---|---|
| `MAX_RELATIVE_TARGET` | 8.0 | Tope que LeRobot recorta en cada `send_action` (capa 4) |
| `CORREA_MAX` | 7.5 | Máx. que el objetivo se adelanta a la posición real (capa 3). **SIEMPRE < `MAX_RELATIVE_TARGET`** con margen (ADR-027; test-constitución B00) |
| `PASO_INICIAL` | 1.0 | Incremento por pulsación al arrancar |
| `PASO_MIN` / `PASO_MAX` | 0.25 / 2.0 | Rango del paso (ajustable con `1`/`2` o el slider) |
| `MAX_EVENTOS_POR_TICK` | 3 | Tope de pulsaciones acumuladas por tick y motor |
| `MARGEN_SEGURIDAD` | 0.05 | Margen hacia el centro (1% en gripper) |

### Ritmos y tolerancias (`config.py:49-78`)

| Parámetro | Valor | Qué controla |
|---|---|---|
| `FRECUENCIA_MONITOR_HZ` | 10 | Muestreo de la V1 |
| `FRECUENCIA_CONTROL_HZ` | 15 | Ritmo del bucle de control |
| `FALLOS_LECTURA_MAX` | 3 | Fallos consecutivos del bus antes de abortar |
| `CONEXION_INTENTOS` | 3 | Reintentos de `connect()` |
| `VITALES_CADA_MUESTRAS` | 20 | Cada cuántas muestras se leen voltaje/temp |

### Red y cámara (`config_ws.py`)

| Parámetro | Valor | Qué controla |
|---|---|---|
| `WATCHDOG_MS` | 500 (rango 200–2000) | Sin mensajes en este lapso → brazo congelado |
| `HEARTBEAT_MS` | 100 | Cadencia recomendada del ping del cliente (5× más rápido que el watchdog) |
| `WS_HEARTBEAT_S` | 5 | Ping/pong de protocolo WS (detecta redes muertas en silencio) |
| `ESTADO_CADA_MS` | 100 | Frecuencia del broadcast de estado (~10 Hz) |
| `AUTH_TIMEOUT_S` | 3 | Plazo para autenticarse tras abrir el WS |
| `TOKEN_MIN_CARACTERES` | 8 | Longitud mínima del `BRAZO_TOKEN` |
| `MENSAJE_MAX_BYTES` | 1024 | Tope de tamaño de mensaje WS |
| `MAX_ESPECTADORES` | 5 | Espectadores simultáneos |
| `PAUSA_APAGADO_S` | 3 | Aviso antes de soltar torque al apagar |
| `POSE_TOPE_POR_TICK` | 8.0 | Modo pose (Fase 2): delta máx. por tick hacia la pose del líder = LÍMITE DE VELOCIDAD del seguimiento (× hz). **Validado en hardware** (paso 5, 2026-07-29; 6.0 se sentía a pasitos) |
| `CAMARA_ANCHO × ALTO` | 640 × 480 | Resolución del video |
| `CAMARA_FPS` | 15 | Cuadros por segundo |
| `CAMARA_CALIDAD_JPEG` | 70 | Calidad JPEG (baja = menos datos móviles) |
| `CAMARA_MAX_STREAMS` | 3 | Streams MJPEG simultáneos |

### Hub ESP32 — láser (`config_esp32.py`)

| Parámetro | Valor | Qué controla |
|---|---|---|
| `ESP32_BYID_PATRON` | "CP2102" | Filtro del by-id que ORDENA candidatos (la identificación final es PING→PONG) |
| `ESP32_BAUDIOS` | 115200 | Serie del ESP32 (contrato fijo) |
| `ESP32_HEARTBEAT_HZ` | 5 | Reenvío del estado deseado; el código impone piso de **2 Hz** (watchdog del firmware = 1 s) |
| `ESP32_DESEO_FRESCURA_S` | 2.0 | TTL de `set_laser(True)`: sin reafirmación en este lapso → OFF |
| `ESP32_INDICE_LASER` | 1 | Salida en la tabla del firmware (`LASER 1 ...`) |
| `ESP32_ESPERA_POST_OPEN_S` | 2.0 | Abrir el puerto RESETEA el ESP32 (DTR); esperar su arranque |
| `ESP32_TIMEOUT_LECTURA_S` | 0.2 | Timeout del `readline` del puerto |
| `ESP32_TIMEOUT_ESCRITURA_S` | 1.0 | Timeout de escritura serie |
| `ESP32_REINTENTO_S` | 2.0 | Backoff de reconexión |
| `ESP32_PING_INTENTOS` | 3 | PING→PONG confirmatorios tras abrir |
| `ESP32_ESPERA_PONG_S` | 0.5 | Ventana de espera del PONG por intento |
| `ESP32_SILENCIO_MAX_S` | 2.0 | Sin respuestas → tratar como desconexión |
| `ESP32_STATUS_CADA_S` | 1.0 | Sondeo del estado REAL (telemetría) |

---

## 3. Invariantes que NO se deben romper

Estas son las **garantías de seguridad** del sistema. Si un refactor (tuyo o de
la IA) rompe una de estas, aunque "funcione", es un bug de seguridad. Revísalas
después de cualquier cambio grande.

1. **Solo el hilo de control toca el robot.** Ninguna otra parte (red, cámara,
   HTTP) llama a `brazo.enviar/leer/torque`. La red solo escribe el buffer de
   `FuenteWebSocket`. → ADR-006.
2. **Las cinco capas de seguridad viven en `bucle_control`**, no en las fuentes.
   Una fuente solo propone deltas. → ADR-002, `nucleo.py:388-424`.
3. **El watchdog congela con torque activo; jamás corta torque.** Cortar torque
   es exclusivo del PARO explícito. → ADR-003, `fuente_ws.py:184-215`.
4. **El PARO tiene prioridad absoluta** y se atiende incluso durante fallos del
   bus; se acepta de cualquier cliente autenticado. → `nucleo.py:268-283`,
   `servidor_ws.py:355-360`.
5. **El puerto se resuelve por serial, sin fallback.** Nunca abrir un `ttyACM`
   arbitrario. → ADR-004, `puerto.py:17`.
6. **Preflight antes de abrir con LeRobot**; abortar si `err != 0`. → ADR-005.
7. **La cámara nunca bloquea ni afecta el control.** Hilo daemon, excepciones
   contenidas, buffer limpiado al perder señal. → ADR-007.
8. **El `BRAZO_TOKEN` nunca viaja en una URL** (usar token de sesión para el
   video); **nunca bindear a `0.0.0.0`**. → ADR-009, ADR-010.
9. **La limpieza ignora `SIGINT`** para no dejar el torque a medias, y avisa
   antes de soltar torque. → ADR-015.
10. **Arranque sin salto:** el objetivo inicial es siempre la posición actual, y
    el rearme refresca `Goal_Position` antes de reactivar el torque. →
    `nucleo.py:233`, `nucleo.py:400-382`.
11. **El láser arranca APAGADO siempre** (reset del ESP32 → LOW en `setup()`;
    `HiloEsp32._laser_deseado` nace `False`) y **nada se reenciende solo**: la
    intención se BORRA al desconectar (una reconexión sola nunca re-enciende)
    y además **caduca** (`ESP32_DESEO_FRESCURA_S`): quien decide debe
    reafirmar `set_laser(True)` en cada tick. → ADR-017/018,
    `esp32_hub.py:140-155`.
12. **El watchdog de 1 s del ESP32 es la ÚLTIMA línea de defensa, no la
    primera**: el hub, ante error o silencio, deja de comandar (no "reintenta
    mantener encendido"). El heartbeat del host es el estado deseado a
    `ESP32_HEARTBEAT_HZ` (piso de 2 Hz en código). → ADR-018,
    `esp32_hub.py:254`.
13. **`/dev/ttyUSB*` (ESP32) ≠ `/dev/ttyACM*` (brazo)**: el hub jamás abre un
    `ttyACM` (ni forzado), y solo se queda con un puerto que responda `PONG`.
    Abrir el serie **resetea el ESP32**: siempre esperar
    `ESP32_ESPERA_POST_OPEN_S` antes del primer comando. →
    `esp32_hub.py:289-369`.
14. **La decisión del láser es del núcleo y se reafirma en CADA tick**:
    `bucle_control` llama `hub.set_laser(bool(cmd.laser) and not paro)`
    incondicionalmente (también durante fallos del bus), con el paro FINAL
    del tick. Llamarlo "solo al cambiar" rompe el TTL y apaga el láser en
    pleno uso; quitar el AND deja el láser encendido en paro. `cmd.salir`
    manda OFF explícito. → ADR-019, `nucleo.py:comandar_laser`.
15. **`_laser_pedido` se limpia en TODOS los puntos donde se limpia
    `_activos`, MÁS en `pedir_rearmar()`**: `pedir_paro()` (impide revivir
    al rearmar), `pedir_rearmar()` (cierra la carrera del ON en vuelo que
    cruza un paro ajeno: un espectador puede parar por OTRA conexión y el
    ON del controlador aterrizar después, re-latcheando la intención
    durante el paro), `controlador_desconectado()`,
    `controlador_conectado()`, `soltar_todo()` y el bloque no-vivo de
    `sondear()`. Tras un paro: solo enciende una orden POSTERIOR AL REARME
    (garantizado por el orden TCP de la conexión del controlador). →
    ADR-019, `fuente_ws.py`, `tests/test_ws.py` L09.
16. **El stream de poses del líder ES el heartbeat, y la pose sigue las
    reglas hombre-muerto de `_activos`** (Fase 2): fresca = dentro de la
    ventana del watchdog; rancia se borra en el propio sondeo;
    paro/desconexión/conexión/soltar_todo/no-vivo la borran. Con pose
    fresca los botones se IGNORAN (una sola modalidad — ADR-022).
    `POSE_TOPE_POR_TICK` acota cada delta: es el límite de velocidad del
    seguimiento; el núcleo aplica además TODAS sus capas (la fuente jamás
    manda posiciones al bus). →
    `fuente_ws.py:set_objetivo_pose/sondear`, `tests/test_ws.py` P01-P08.
17. **La normalización del cliente del líder es COPIA VERBATIM de lerobot
    v0.4.4** (fórmula, `bounded_val`, orden crudo→decode-bit-15→normalize;
    gripper RANGE_0_100, resto RANGE_M100_100) y **el homing_offset NO se
    re-aplica en software**: el STS3215 lo aplica él mismo (EEPROM). Al
    abrir, el cliente VERIFICA la EEPROM contra el JSON y ABORTA si no
    coinciden (frame equivocado = poses erróneas). El líder opera a **5V y
    SIN torque**; su COM se resuelve por **probe de protocolo** (el serial
    del WCH cambia al replug — jamás por serial fijo). → ADR-023/024/025,
    `cliente_lider/`, `tests/test_lider.py`.

---

## 4. "Si vas a tocar X, cuidado con Y"

| Si cambias… | Archivo | Cuidado con… |
|---|---|---|
| Velocidad del brazo | `config.py` `PASO_*`, `--hz` | Más paso × más Hz = más velocidad comandada; el tope se pensó para ≤90 u/s (`config.py:126`). No subas ambos a la vez sin probar con `--paso 0.25`. |
| Límites de una articulación | `config.py` `RANGOS_OBSERVADOS` / `LIMITES_MANUALES` | Deben salir de una medición real (corre V1). El margen del 5% existe para no golpear topes; no lo pongas en 0. El gripper lleva 1% a propósito (para no perder cierre). |
| La correa (`CORREA_MAX`) | `config.py:153` | Es la protección contra atascos: si el brazo no sigue, el objetivo no se le adelanta. Subirla mucho anula esa protección — y **subirla a ≥ `MAX_RELATIVE_TARGET` NO da velocidad**: LeRobot recorta cada envío a ±8 igual; solo ganas el WARNING por tick y más residuo al liberar un atasco (ADR-027; el test B00 lo bloquea). |
| El watchdog (`WATCHDOG_MS`) | `config_ws.py:19` | El heartbeat del cliente debe seguir siendo ≥5× más rápido; si subes el watchdog, revisa `HEARTBEAT_MS`. Rango válido 200–2000 (`servidor_ws.py:618`). |
| El protocolo WS (tipos de mensaje) | `servidor_ws.py:341` **y** `web/index.html` | Cliente y servidor deben cambiar **juntos**. La validación de tipos es estricta a propósito (`servidor_ws.py:377-386`): no la relajes. |
| La cámara (fps/calidad/streams) | `config_ws.py:60-69` | Es lo único que se ajusta para el túnel/datos móviles. Nunca metas lógica de cámara en el camino del control. |
| La fila de cámara de la página (selector/re-escaneo/toggle) | `web/index.html:378-520` | `videoOculto` es el guard ÚNICO contra relanzamientos del stream: cualquier camino nuevo que llame `intentarVideo()` debe respetarlo (el guard vive dentro de `intentarVideo`, no lo dupliques ni lo saltes). El repoblado del selector es programático (`poblandoSelector`): no dispares `change` desde código. |
| El envoltorio del brazo | `brazo.py` | Es el único punto que habla con LeRobot. Si actualizas LeRobot, aquí es donde se confirma/rompe la API (ver ADR-016). |
| El bucle (`bucle_control`) | `nucleo.py:206` | Es compartido por V2 **y** el servidor. Un cambio afecta a ambos. `mostrar_display=False` es el modo servidor (omite solo el bloque ANSI). |
| Añadir una fuente nueva (p. ej. leader) | nueva clase en su archivo | Implementa `FuenteDeComandos.sondear`; produce solo `Comando`, nunca toques el robot. Heredarás toda la seguridad. → ADR-001. |
| El firmware del ESP32 o el protocolo serie | `esp32/hub_salidas/hub_salidas.ino` **y** `esp32_hub.py` | Es un CONTRATO de dos lados (BRIEF_Fase1 §2 + hub v2): cambiarlo exige tocar ambos a la par y re-validar en hardware. El watchdog de 1 s y el "todo LOW en reset" del firmware son sagrados. v2: `LED PARO`/`LINEA`/`LIMPIAR` SIN ack, alimentan el watchdog pero NO limpian el latch — no los conviertas en mandos. |
| El hub del ESP32 (`esp32_hub.py`) | `esp32_hub.py`, `config_esp32.py` | Desde fuera SOLO `set_laser()/estado()/detener()` (no bloqueantes). Nada de I/O serie en `bucle_control` ni en el loop de red. `ESP32_HEARTBEAT_HZ` jamás ≤1 Hz (piso de 2 Hz en código). `set_laser(True)` CADUCA (`ESP32_DESEO_FRESCURA_S`): el decisor reafirma en cada tick, nunca "manda una vez y olvida". Ante error, el hub CALLA (no reintenta mantener encendido): callar = apagar, por diseño. |
| La decisión del láser y el paro hacia el hub (`comandar_hub`) | `nucleo.py` | Se llama en CADA tick con el paro FINAL del tick (tras `atender_paro` y rearme) y TAMBIÉN en la rama de fallo del bus: `set_laser(deseo AND no-paro)` + `set_paro(paro)` (LED del hub v2). No la muevas antes del `atender_paro` (mandaría ON en el tick del paro) ni la condiciones a "cambió el estado" (el TTL del láser la apagaría a los 2 s; el LED perdería la reafirmación). `Comando.laser` es intención SOSTENIDA. Con `hub=None`, cero efectos. |
| El mensaje `"laser"` del servidor | `servidor_ws.py:_procesar_mensaje` | DEBE quedar detrás del guard de autoridad (jamás en la sección temprana de `paro`/`ping`: un espectador no enciende el láser). Validación bool ESTRICTA como `control`. `estado.hub` y el `hub` del bucle son el MISMO objeto (se pasa a `crear_app` y a `bucle_control`). El apagado ordenado (`hub.detener()+join(1)`) vive en el `finally` de `main()`, después del join del hilo de control. |
| El guard de autoridad (`manda`) | `servidor_ws.py:_procesar_mensaje` | Es `rol == "controlador" **and** ws is estado.controlador`: la identidad, no el rol capturado al conectar (que no caduca). Si lo reduces al rol local, un frame en vuelo de un controlador ya relevado puede encender el láser / mover el brazo / mantenerle vivo el watchdog bajo el operador nuevo. El PARO se acepta de todos, pero con `es_controlador=manda` para no falsear el hombre-muerto. |
| El `finally` de `main()` | `servidor_ws.py` | Corre con el brazo YA conectado: nada ahí puede lanzar antes de `brazo.desconectar()`. `hilo.join()` sobre un hilo no arrancado lanza `RuntimeError` y abortaría la limpieza entera (brazo rígido) — por eso `hilo is not None and hilo.is_alive()`. Todo lo que se cree tras `brazo.conectar()` va DENTRO del try. |
| El botón del láser de la página | `web/index.html` (`presionarLaser`/`soltarLaser`/`pintarLaser`) | Es HOLD-TO-FIRE: si lo conviertes en toggle, cerrar la pestaña deja el láser encendido. `soltarTodoLocal()` DEBE seguir soltándolo (es lo que lo apaga al enterarse de un PARO, al perder foco, al ocultar la pestaña y con datos viejos). El indicador se pinta SOLO con la telemetría (`laser.encendido`), nunca con `laserPulsado`: pintar la intención sería mentir. → ADR-021. |
| El lanzador de la Jetson | `arrancar.sh`, `arranque_jetson.py` | REGLA ABSOLUTA: jamás SIGKILL/terminate al servidor — interrumpir su ceremonia deja el follower RÍGIDO. El apagado seguro se basa en la cadena de `exec` (local) y en el grupo de procesos (túnel), no en reenvíos: no agregues `kill` al .sh ni "mejoras" de supervisión sin repensar ADR-026. El token va SOLO por BRAZO_TOKEN (nunca argv: `ps` lo muestra). cloudflared escribe a `tunel.log` (archivo, no pipe): no lo cambies a PIPE sin drenarlo (deadlock). |
| El panel del operador (`panel.py`) | `cliente_lider/panel.py` + firmware del panel | Contrato serie FIJO de DOS lados (PING→PONG PANEL, BTN, ESTADO 250 ms, LINEA/LIMPIAR/LED): cambiar uno exige cambiar el otro. `ESTADO` es LA VERDAD y los flancos solo el camino rápido — no inviertas eso (un UP perdido dejaría el láser pegado). Toda salida del hilo (silencio >1 s, PANEL LISTO, detener, fallo) DEBE soltar el láser. OLED/LEDs muestran el estado REAL del servidor, jamás la intención. El panel es OPCIONAL: nada puede volverse dependencia dura. |
| Los .bat del instalador del cliente | `cliente_lider/*.bat`, `.gitattributes` | DEBEN ir con CRLF (regla en `.gitattributes`: con LF, cmd.exe parte los tokens y el script muere raro). Toda invocación de `%PY%` lleva `call` (pyenv-win hace de `python` un .bat: sin call no hay retorno). `config.txt` lleva el TOKEN y está en `.gitignore`: jamás lo saques de ahí. |
| La normalización del cliente del líder | `cliente_lider/normalizacion.py` | Es copia VERBATIM de lerobot v0.4.4 — NO la "mejores" ni la simplifiques: cualquier desviación desalinea el frame del líder con el del follower. Si actualizas lerobot en la Jetson, re-verifica la fórmula contra esa versión y corre el cross-check (`--solo-leer` vs lerobot). El homing offset JAMÁS se aplica en software (lo aplica el servo). |
| El probe del COM del líder | `cliente_lider/puerto_lider.py`, `bus_lider.py` | Identidad por protocolo (6/6 pings), NUNCA por serial (el WCH lo cambia al replug) ni por "el primer COM". Un `--puerto` forzado se valida igual. Si añades dispositivos serie a la máquina del operador, el filtro VID 0x1A86 evita abrirlos; no lo quites sin razón. |
| El modo pose (`set_objetivo_pose`/`sondear`) | `fuente_ws.py`, `config_ws.py:POSE_TOPE_POR_TICK` | La fuente emite DELTAS acotados, JAMÁS posiciones absolutas al núcleo ni al bus — quitar el tope convierte un salto del líder (o soltarlo) en un latigazo limitado solo por la correa y `max_relative_target`. La frescura de la pose usa la MISMA ventana del watchdog: si le das ventana propia, revisa que una pose rancia no bloquee los botones ni resucite. El mensaje `objetivo` va tras la guardia de identidad (`manda`), como todo lo que mueve. |
| La intención del láser en la fuente (`_laser_pedido`) | `fuente_ws.py` | Toda limpieza de `_activos` debe limpiar TAMBIÉN `_laser_pedido` (paro, watchdog, desconexión, conexión nueva, soltar_todo) MÁS `pedir_rearmar()` — invariante 15. La de `pedir_paro()` impide revivir al rearmar; la de `pedir_rearmar()` cierra la carrera del ON en vuelo que cruza un paro ajeno: NO las quites "porque el núcleo ya hace AND con paro" (el AND protege DURANTE el paro; los borrados protegen DESPUÉS del rearme). `set_laser_pedido` refresca `_ultimo_mensaje` como cualquier mando. Las pruebas L04/L08/L09 pinnean cada borrado SIN sondeos intermedios (un sondeo no-vivo limpia y enmascararía mutaciones); los 4 borrados están verificados por mutación. |

---

## 5. Cómo hacer cambios comunes, con seguridad

**Cambiar la velocidad:** prueba primero con `--paso 0.25` y sube gradualmente
con la tecla `2` (o el slider). Para un cambio permanente, ajusta `PASO_INICIAL`.

**Actualizar los límites tras un cambio mecánico:** corre `python v1_monitor.py`,
mueve cada articulación hasta sus topes (suave), sal con `Ctrl+C`, y usa el
`rangos_observados.json` resultante para actualizar `RANGOS_OBSERVADOS` en
`config.py`. Recuerda: `wrist_roll` es continuo, no busca topes.

**Probar la red sin arriesgar el brazo:** arranca el servidor con `--paso 0.25`,
usa `cliente_prueba.py` y ejecuta la secuencia del watchdog (`congelar`, `matar`)
con el brazo en posición baja. Solo después pruebas desde la web.

**Editar la página web:** cámbiala y vuelve a copiar el proyecto a la Jetson (ver
`README` §Copiar); recarga el navegador **con caché limpia** (Ctrl+Shift+R): el
HTML se cachea y una recarga normal puede seguir sirviendo la versión vieja. El
servidor la sirve tal cual desde `web/index.html`.

---

## 6. Guía para refactorizar con IA

Cuando le pidas a una IA (Claude Code u otra) que modifique este proyecto:

**Dale este contexto primero.** Pásale `ARCHITECTURE.md`, `DECISIONS.md` y este
`CONTEXT.md`. Sin ellos, no puede saber que "no cortar torque en el watchdog" es
intencional y no un descuido.

**Marca los invariantes de §3 como no negociables.** Pídele explícitamente que no
los rompa y que, si un cambio los afectara, te avise en vez de decidir solo.

**Un cambio a la vez, con criterio de aceptación.** Cada capa de este proyecto se
validó en hardware por separado (V1 → V2 → WS → web → cámara). Sigue esa
disciplina: pide un cambio acotado y define cómo se comprueba (los "Criterios de
aceptación" del `README` son un buen molde).

**Desconfía de la "simplificación" de la seguridad.** Buena parte del código que
parece redundante (reintentos, dobles chequeos del paro, degradación de la API)
responde a fallos **reales** ya vistos en hardware. Si la IA propone quitar algo
"que no hace falta", contrástalo con el ADR correspondiente.

**Verifica en hardware con el brazo en posición segura.** Ninguna revisión de
código sustituye a probar con el brazo plegado/sostenido y el PARO a mano.

**Qué NO dejar que la IA cambie sin revisión humana muy cuidadosa:**
las cinco capas de seguridad (`nucleo.py:388-424`), el watchdog
(`fuente_ws.py:167-229`), el preflight (`preflight.py`), la resolución de puerto
(`puerto.py`), la autenticación/roles (`servidor_ws.py`) y la secuencia de
apagado (`servidor_ws.py:770-809`).

---

## 7. Glosario del proyecto

- **Tick:** una vuelta del bucle de control (~66 ms a 15 Hz). En cada tick se
  lee, se sondea la fuente, se aplica y se envía.
- **Fuente (de comandos):** el objeto que dice qué mover (teclado, red, y a
  futuro el leader). Implementa `FuenteDeComandos`.
- **Correa (leash):** límite de cuánto puede adelantarse el objetivo a la
  posición real (±7.5 u, siempre bajo el `max_relative_target` de LeRobot —
  ADR-027). Si el brazo se atasca, el objetivo deja de avanzar.
- **Clamp:** recorte del objetivo a los límites físicos reales de la
  articulación.
- **Objetivo (`objetivo`) vs posición (`pos`):** el objetivo es a dónde quieres
  que vaya el servo; la posición es dónde está de verdad. La seguridad compara
  ambos constantemente.
- **PARO:** paro de emergencia. Corta el torque (el brazo cae). Prioridad
  absoluta; lo puede pedir cualquier cliente.
- **Rearme:** salir del paro. Reactiva el torque tomando la posición actual como
  objetivo (sin salto). Solo el controlador.
- **Watchdog / hombre-muerto:** si el controlador deja de dar señal, el brazo se
  congela (con torque), no cae.
- **Torque:** la fuerza con que el servo mantiene su posición. Con torque, el
  brazo se sostiene; sin torque, cae por gravedad.
- **Preflight:** chequeo de los servos (err/voltaje/temp) antes de abrir el brazo
  con LeRobot.
- **Vitales:** voltaje y temperatura leídos en caliente por el bus durante la
  operación.
- **Controlador / espectador:** el primer cliente autenticado manda
  (controlador); los demás solo miran (espectadores), pero pueden dar PARO.
- **Follower / leader:** el follower (12V) es el brazo que se controla; el leader
  (5V) es el brazo guía para la futura teleoperación líder-seguidor.
