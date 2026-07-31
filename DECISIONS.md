# DECISIONS — Registro de decisiones de diseño (ADRs)

> Un **ADR** (*Architecture Decision Record*) captura **una** decisión de diseño:
> el **contexto** que la forzó, la **decisión** tomada y sus **consecuencias**
> (lo bueno y lo que hay que aceptar a cambio). Sirve para que, dentro de seis
> meses, recuerdes *por qué* algo está hecho así antes de cambiarlo.
>
> Estos ADRs están **reconstruidos a partir del código actual** y de la
> bitácora del `README.md`. Cada uno apunta a su código con `archivo:línea`.
> Estado de todos: **Aceptada · vigente** salvo que se indique otra cosa.

## Índice

| # | Decisión |
|---|---|
| [ADR-001](#adr-001) | El bucle de control es agnóstico de la fuente de comandos |
| [ADR-002](#adr-002) | Toda la seguridad de movimiento vive en el bucle, no en las fuentes |
| [ADR-003](#adr-003) | El watchdog CONGELA con torque activo; nunca corta el torque |
| [ADR-004](#adr-004) | El puerto se resuelve por serial, sin fallback a un `ttyACM` fijo |
| [ADR-005](#adr-005) | Preflight con `scservo_sdk` antes de abrir con LeRobot |
| [ADR-006](#adr-006) | Servidor de dos hilos; la red nunca toca el robot |
| [ADR-007](#adr-007) | La cámara está totalmente aislada del control |
| [ADR-008](#adr-008) | Token obligatorio, un solo controlador, PARO de cualquiera |
| [ADR-009](#adr-009) | Token de sesión efímero para el video; el token real nunca va en una URL |
| [ADR-010](#adr-010) | Bind a `127.0.0.1` por defecto; exponer requiere `--host` explícito |
| [ADR-011](#adr-011) | Reintentos ante transitorios del bus half-duplex |
| [ADR-012](#adr-012) | Unidades normalizadas; `wrist_roll` con clamp manual por ser giro continuo |
| [ADR-013](#adr-013) | No recalibrar: `connect(calibrate=False)` |
| [ADR-014](#adr-014) | Página web autocontenida, sin dependencias externas |
| [ADR-015](#adr-015) | Limpieza a prueba de Ctrl+C, con salida forzada si el serie se atasca |
| [ADR-016](#adr-016) | API de LeRobot protegida y con diagnóstico cuando no está confirmada |
| [ADR-017](#adr-017) | El láser lo gobierna un ESP32 fail-safe con watchdog propio, no un GPIO de la Jetson |
| [ADR-018](#adr-018) | Serial del ESP32 en hilo daemon aislado; el estado deseado ES el heartbeat |
| [ADR-019](#adr-019) | La DECISIÓN del láser vive en `bucle_control` (AND con el paro), reafirmada en cada tick |
| [ADR-020](#adr-020) | Láser en el servidor: mensaje solo-controlador, hub tolerante al arranque, telemetría del estado REAL |
| [ADR-021](#adr-021) | El botón del láser es hold-to-fire y el indicador muestra el estado REAL, no la intención |
| [ADR-022](#adr-022) | Modo pose (líder remoto): pose→deltas acotados reusando el núcleo, con precedencia sobre los botones |
| [ADR-023](#adr-023) | Cliente del líder LIGERO (sin lerobot/torch) y con el MISMO código local y remoto |
| [ADR-024](#adr-024) | Calibrar una vez y enviar el JSON; normalización COPIADA VERBATIM de lerobot y EEPROM verificada |
| [ADR-025](#adr-025) | El COM del líder se resuelve por PROBE de protocolo, no por serial (el WCH lo cambia al replug) |
| [ADR-026](#adr-026) | Arranque del servidor por cadena de `exec`: el lanzador jamás mata al servidor |
| [ADR-027](#adr-027) | La correa vive POR DEBAJO de `max_relative_target`: por encima era peso muerto (spam + residuo) |
| [ADR-028](#adr-028) | Panel del operador: flancos como camino rápido, `ESTADO` como LA VERDAD, y opcional de punta a punta |
| [ADR-029](#adr-029) | Hub v2: el LED de paro viaja en el heartbeat del láser y la OLED muestra estado real |

---

## ADR-001
### El bucle de control es agnóstico de la fuente de comandos

**Contexto.** El proyecto empezó con control por teclado, pero desde el principio
se sabía que vendrían más formas de mandar órdenes (red, y a futuro un brazo
*leader*). Reescribir la lógica de movimiento y de seguridad en cada una habría
multiplicado los errores.

**Decisión.** Definir una interfaz `FuenteDeComandos` con un único método
`sondear(estado) -> Comando`, y que `bucle_control` dependa solo de esa interfaz,
nunca de una fuente concreta (`nucleo.py:46-77`, `nucleo.py:206`).

**Consecuencias.**
- ✅ Teclado (`teclado.py:176`) y red (`fuente_ws.py:36`) comparten el mismo
  bucle sin duplicar nada.
- ✅ El **control por líder** llegó sin tocar el bucle — aunque no como una
  clase nueva sino como el modo pose de `FuenteWebSocket` (el líder vive en
  la máquina remota y habla por WS; ver ADR-022/023). La predicción de que
  el bucle no cambiaría se cumplió.
- ⚠️ Toda fuente debe producir `Comando` bien formados; el bucle se defiende de
  basura (NaN/tipos raros) porque las fuentes futuras podrían fallar
  (`nucleo.py:393-395`).

---

## ADR-002
### Toda la seguridad de movimiento vive en el bucle, no en las fuentes

**Contexto.** Si cada fuente aplicara sus propios límites, un fallo o un olvido
en una fuente nueva (p. ej. el futuro leader) podría mover el brazo fuera de
rango o a tirones.

**Decisión.** Las cinco capas (clamp, correa, guardia de dirección,
`max_relative_target`, paro) se aplican **solo** en `bucle_control`
(`nucleo.py:388-424`). Las fuentes únicamente proponen *deltas*; el bucle decide
qué es seguro ejecutar.

**Consecuencias.**
- ✅ Una fuente nueva hereda toda la seguridad automáticamente.
- ✅ La revisión de seguridad se concentra en un solo archivo.
- ⚠️ Los deltas que manda una fuente son *intenciones*, no órdenes finales: al
  depurar, recuerda que el movimiento real puede ser menor (recortado por
  correa/clamp) de lo que la fuente pidió.

---

## ADR-003
### El watchdog CONGELA con torque activo; nunca corta el torque

**Contexto.** En operación remota **nadie sostiene el brazo**. Si se cae la red
del controlador, hay que hacer algo seguro. Cortar el torque dejaría el brazo
**suelto y cayendo por gravedad** — inaceptable sin nadie al lado.

**Decisión.** Si no llega mensaje del controlador en `WATCHDOG_MS` (500 ms,
`config_ws.py:19`), o su conexión se cierra, `sondear()` devuelve deltas cero y
vacía los controles: el brazo se **congela en su sitio con el torque puesto**.
Cortar torque es **exclusivo del PARO explícito** (`fuente_ws.py:8-14`,
`fuente_ws.py:184-215`).

**Consecuencias.**
- ✅ Una caída de red no tira el brazo; se queda quieto sujetándose solo.
- ✅ El PARO sigue siendo el único que suelta, y es intencional.
- ⚠️ Tras un congelado, los controles quedan **sueltos**: hay que re-emitir la
  orden de movimiento (documentado en `cliente_prueba.py:154-160`). No es un bug.
- ⚠️ Se necesitan **dos** heartbeats: el de mando (ping JSON, `HEARTBEAT_MS=100`)
  y el de protocolo WS (`WS_HEARTBEAT_S=5`) para detectar redes muertas en
  silencio (`config_ws.py:25-32`).

---

## ADR-004
### El puerto se resuelve por serial, sin fallback a un `ttyACM` fijo

**Contexto.** En Linux los `/dev/ttyACM*` se reordenan entre arranques. Peor aún:
en este setup hay dos placas parecidas — la del follower (**12V**) y la del
leader (**5V**). Hablarle a la placa equivocada como si fuera el follower sería
peligroso.

**Decisión.** Resolver el puerto **siempre** por el número de serie de la placa
en `/dev/serial/by-id/` (`puerto.py:17`, serial en `config.py:14`). Si no aparece
exactamente esa placa, **abortar con diagnóstico** — nunca caer a un `ttyACM`
arbitrario (`puerto.py:1-7`).

**Consecuencias.**
- ✅ Imposible controlar por error la placa equivocada.
- ✅ El error dice qué revisar (cable USB, alimentación).
- ✅ **Portabilidad entre hosts:** como el puerto se identifica por el serial de
  la placa (`5AAF219006`), no por una ruta fija, la migración del laptop viejo a
  la **Jetson Orin Nano** (2026-07-21) no requirió tocar el código.
- ⚠️ Si cambias de placa driver, hay que actualizar `SERIAL_PLACA_FOLLOWER`.

---

## ADR-005
### Preflight con `scservo_sdk` antes de abrir con LeRobot

**Contexto.** Un servo en estado de error (sobrevoltaje, sobretemperatura,
sobrecarga) no debe moverse. LeRobot no expone ese chequeo de bajo nivel de forma
conveniente al abrir.

**Decisión.** Antes de que LeRobot abra el puerto, un módulo aparte
(`preflight.py:48`) abre el puerto con el SDK Feetech de bajo nivel, hace ping a
los 6 servos, lee su byte `err`/voltaje/temperatura, y **cierra el puerto**. Si
algún servo tiene `err != 0` o no responde, el programa **aborta sin tocar el
brazo**. Hay una pausa tras el preflight para que el puerto quede liberado antes
de que LeRobot lo abra (`config.py:70-72`).

**Consecuencias.**
- ✅ No se energiza un brazo con servos en falla.
- ✅ El diagnóstico apunta a causas concretas (12V, cables, otro proceso usando
  el puerto).
- ⚠️ Preflight y LeRobot **nunca** conviven sobre el puerto (uno cierra antes de
  que el otro abra). Existe `--sin-preflight` solo por si el chequeo en sí falla.

---

## ADR-006
### Servidor de dos hilos; la red nunca toca el robot

**Contexto.** El control del brazo debe correr a ritmo constante (~15 Hz) y no
puede quedar bloqueado esperando la red. asyncio es ideal para la red pero no
para I/O serie bloqueante.

**Decisión.** Un **hilo de control** corre `bucle_control` y es el único que toca
el robot/puerto; un **hilo principal** (asyncio+aiohttp) atiende HTTP+WS y solo
escribe/lee el buffer thread-safe de `FuenteWebSocket`
(`servidor_ws.py:5-9`, `servidor_ws.py:742-763`).

**Consecuencias.**
- ✅ Un cliente lento o un socket medio muerto no afecta al ritmo del control.
- ✅ El control puede seguir aunque la red tenga problemas (y el watchdog decide
  qué hacer).
- ⚠️ Toda comunicación entre hilos pasa por un lock; el estado de mando y el del
  brazo se copian bajo ese lock (`fuente_ws.py:121-193`).

---

## ADR-007
### La cámara está totalmente aislada del control

**Contexto.** El video es útil pero **secundario**: jamás debe degradar ni
bloquear el control del brazo. Los drivers V4L2 pueden colgarse.

**Decisión.** `camara.py` corre en un **hilo daemon** que no importa nada del
control ni comparte estado con él; toda excepción muere dentro del hilo
(`camara.py:1-15`, `camara.py:220-226`). La detección tiene tope de tiempo
(`camara.py:104`), los streams caídos no tocan al resto (`servidor_ws.py:227`), y
al perder señal el buffer se **limpia** para no mostrar un frame congelado que
parezca video en vivo (`camara.py:172-183`).

**Consecuencias.**
- ✅ Sin webcam, con webcam desconectada en caliente, o con OpenCV ausente: el
  control funciona igual y la página muestra un placeholder.
- ✅ Seguridad visual: nunca un fotograma viejo disfrazado de vivo.
- ⚠️ El estado de la cámara se comunica por el broadcast de estado (canal
  fiable), porque los navegadores no siempre disparan `error` al cortarse un
  MJPEG (`servidor_ws.py:534-540`, `web/index.html:827-841`).
- ✅ La UI de cámara de la fase (b) — selector, re-escaneo y toggle «ocultar
  video» (`web/index.html:378-520`) — se montó **sin tocar el servidor**: usa
  los mensajes `camara`/`reescanear_camaras` y las difusiones `camaras` ya
  existentes; el toggle es 100 % local (guard `videoOculto` en
  `intentarVideo()`), disponible también para espectadores.

---

## ADR-008
### Token obligatorio, un solo controlador, PARO de cualquiera

**Contexto.** El servidor mueve un brazo real y puede exponerse a la red. Hace
falta control de acceso, pero también que cualquiera que esté *viendo* el brazo
pueda **detenerlo** en una emergencia.

**Decisión.** `BRAZO_TOKEN` es obligatorio (sin él el servidor no arranca,
`servidor_ws.py:634-644`). El primer cliente autenticado es el **controlador**;
el resto, **espectadores** de solo lectura (`servidor_ws.py:290-304`). Excepción
deliberada: el **PARO se acepta de cualquier cliente autenticado**; el rearme,
solo del controlador (`servidor_ws.py:355-360`).

**Consecuencias.**
- ✅ Un solo operador manda; no hay órdenes en conflicto.
- ✅ Un paro de emergencia nunca depende de "tener el control".
- ⚠️ Si el controlador se cae, los espectadores **no** se promueven solos: hay
  que **reconectar** para tomar el control (`servidor_ws.py:366-368`).

---

## ADR-009
### Token de sesión efímero para el video; el token real nunca va en una URL

**Contexto.** El video se sirve por HTTP (`GET /camara`), y una URL con el
`BRAZO_TOKEN` real atravesaría el edge de Cloudflare y podría quedar registrada
en logs o en el DOM.

**Decisión.** Al autenticar el WebSocket, el servidor emite un **token de sesión**
aleatorio y efímero (`secrets.token_urlsafe`, `servidor_ws.py:117-123`). El video
se pide con `?s=<token_sesión>`; el `BRAZO_TOKEN` real jamás viaja en una URL. La
sesión muere con la conexión WS y su stream se corta solo.

**Consecuencias.**
- ✅ El secreto maestro nunca se expone en una URL.
- ✅ Cerrar la pestaña invalida su acceso al video automáticamente.
- ⚠️ El respaldo de auth por `?token=` en el WS es **solo** para pruebas contra
  `127.0.0.1`; jamás por el túnel (`README` §servidor, `servidor_ws.py:242-249`).

---

## ADR-010
### Bind a `127.0.0.1` por defecto; exponer requiere `--host` explícito

**Contexto.** Exponer accidentalmente el control de un brazo a toda la red es
peligroso.

**Decisión.** Por defecto el servidor escucha solo en `127.0.0.1`
(`config_ws.py:11`). Exponer al tailnet exige pasar `--host` con una IP concreta,
y bindear a **todas** las interfaces (`0.0.0.0`, `::`, y sus alias) está
**bloqueado** en el parser (`servidor_ws.py:620-630`).

**Consecuencias.**
- ✅ "Seguro por defecto": hay que decidir explícitamente exponerlo.
- ✅ El acceso público es deliberadamente vía túnel Cloudflare, no `0.0.0.0`.
- ⚠️ Para probar desde Windows por el tailnet hay que recordar
  `--host 100.80.150.79` (IP de la Jetson en el tailnet).

---

## ADR-011
### Reintentos ante transitorios del bus half-duplex

**Contexto.** El bus Feetech es half-duplex a 1 Mbaud y produce fallos
ocasionales ("no status packet"), sobre todo al flexionar los cables moviendo el
brazo a mano (confirmado en hardware, 2026-07-15).

**Decisión.** Tolerar transitorios con reintentos: en la conexión
(`brazo.py:51-76`, `CONEXION_INTENTOS=3`), en la lectura de posiciones
(`nucleo.py:153-167`, `FALLOS_LECTURA_MAX=3`) y en los vitales. Solo se aborta
tras varios fallos **consecutivos**.

**Consecuencias.**
- ✅ Una sesión no muere por un paquete perdido aislado.
- ✅ El PARO y la salida se atienden **también** durante los fallos de lectura,
  que es cuando más pueden hacer falta (`nucleo.py:299-320`).
- ⚠️ Un problema real y persistente del bus sí termina abortando (correcto), pero
  puede tardar unos ticks en manifestarse.

---

## ADR-012
### Unidades normalizadas; `wrist_roll` con clamp manual por ser giro continuo

**Contexto.** LeRobot puede trabajar en grados o en unidades normalizadas.
Además, `wrist_roll` es **rotación continua** (sin topes mecánicos) y quedó
excluido de la calibración, así que su rango observado no refleja un tope real.

**Decisión.** Usar unidades normalizadas (`use_degrees=False`, `brazo.py:36`):
articulaciones −100..100, gripper 0..100. Los límites de las demás salen del
rango observado en V1 con margen (`config.py:82-116`); `wrist_roll` se fija **a
mano** a (−95, 95) — casi una vuelta completa segura — en `LIMITES_MANUALES`
(`config.py:95-100`), en la misma escala confirmada `RANGE_M100_100`.

**Consecuencias.**
- ✅ Todas las articulaciones se manejan con la misma escala y el mismo paso.
- ✅ `wrist_roll` gira a la misma velocidad que el resto y se detiene en su clamp.
- ⚠️ El rango V1 observado de `wrist_roll` (−0.27..0.17) **no** se usa: era solo
  el giro de prueba, no un tope (`config.py:87-91`).

---

## ADR-013
### No recalibrar: `connect(calibrate=False)`

**Contexto.** Existe una calibración validada del brazo (id
`my_awesome_follower_arm`). Recalibrar en cada arranque introduciría variación y
riesgo innecesarios.

**Decisión.** Conectar siempre con la calibración guardada,
`connect(calibrate=False)` (`brazo.py:61`, `config.py:16-19`).

**Consecuencias.**
- ✅ Comportamiento reproducible entre sesiones.
- ⚠️ Si se cambia físicamente el montaje o los topes, hay que recalibrar aparte
  y (si cambian los rangos) volver a correr la V1 para actualizar `config.py`.

---

## ADR-014
### Página web autocontenida, sin dependencias externas

**Contexto.** El panel debe funcionar en el tailnet **sin salida a internet**, y
ser servido por el propio servidor del brazo sin infraestructura extra.

**Decisión.** Un solo `web/index.html` con HTML+CSS+JS inline, sin fuentes ni
librerías externas (`web/index.html:7-9`), servido por
`servidor_ws.py:139-146`. Usa Pointer Events para cubrir mouse y toque con una
sola API.

**Consecuencias.**
- ✅ Funciona sin internet, en móvil y escritorio, sin build ni dependencias.
- ✅ Fácil de auditar: todo el cliente está en un archivo.
- ⚠️ Optimizaciones como WebRTC para el video quedan como trabajo futuro; hoy es
  MJPEG (suficiente para un brazo lento, `README` §Próximo).

---

## ADR-015
### Limpieza a prueba de Ctrl+C, con salida forzada si el serie se atasca

**Contexto.** Un Ctrl+C a mitad de la desconexión podría dejar el torque en
estado desconocido (parte de los motores rígidos, parte sueltos). Y un hilo de
control atascado en I/O serie podría dejar un proceso imposible de matar.

**Decisión.** Durante la limpieza se **ignora `SIGINT`** (`servidor_ws.py:770-775`,
`v2_teleop_teclado.py:167-171`). Antes de soltar el torque en remoto, hay un
aviso con espera fija (`PAUSA_APAGADO_S=3`). Si el hilo de control sigue atascado
tras el `join`, se fuerza la salida con `os._exit` en vez de quedar colgado
(`servidor_ws.py:806-809`).

**Consecuencias.**
- ✅ La secuencia de apagado no se interrumpe a medias.
- ✅ No quedan procesos zombis por un driver serie colgado.
- ⚠️ En remoto **hay que dejar el brazo en posición segura antes de apagar**: al
  desconectar, el torque se corta y el brazo cae (avisado en consola).

---

## ADR-016
### API de LeRobot protegida y con diagnóstico cuando no está confirmada

**Contexto.** Algunas llamadas de esta instalación concreta (LeRobot 0.4.4, fork
Seeed) están confirmadas en hardware y otras no (p. ej. `enable_torque`,
`sync_read` de vitales). Asumir que existen podría romper en tiempo de ejecución
en un momento delicado.

**Decisión.** Envolver las llamadas no confirmadas en `try/except` que devuelven
`(ok, detalle)` con diagnóstico útil en vez de lanzar (`brazo.py:102-207`). Los
vitales se degradan en **dos niveles**: un error de *forma* de la API la desactiva
para siempre; un error de *comunicación* solo se cuenta y se reintenta
(`brazo.py:167-207`).

**Consecuencias.**
- ✅ El programa sigue funcionando (a veces degradado) en vez de caerse.
- ✅ Los mensajes de diagnóstico facilitan iterar si la API cambia.
- ⚠️ Si `enable_torque` falla a medias, el estado del torque se asume
  **incierto** (lo peor) para que la salida pida sostener el brazo
  (`brazo.py:137-147`).

---

## ADR-017
### El láser lo gobierna un ESP32 fail-safe con watchdog propio, no un GPIO de la Jetson

**Contexto.** La Fase 1 añade una salida de potencia (láser; hoy un LED). Un
GPIO directo de la Jetson mantendría su último estado si el proceso Python (o
el sistema entero) muere — un láser encendido sin nadie al mando. Se necesita
un apagado garantizado **por hardware ajeno al host**.

**Decisión.** Un **ESP32 dedicado** actúa como hub de salidas esclavo
(`esp32/hub_salidas/hub_salidas.ino`, Fase 0 validada en hardware) con un
contrato serie **fijo** (BRIEF_Fase1 §2): `PING/STATUS/LASER n ON|OFF/STOP`,
líneas `\n`. Su regla central: **sin línea válida en 1 s → apaga todo y
latchea TRIPPED**; nada se reenciende solo; tras reset todo arranca en LOW.
La Jetson DECIDE, el ESP32 ejecuta y reporta.

**Consecuencias.**
- ✅ Si el proceso muere, el cable se cae o la Jetson se cuelga, el láser se
  apaga solo en ≤1 s — sin depender de ningún software del host.
- ✅ **Doble watchdog**: el del host (hombre-muerto del operador, fase 1
  pasos 2-4) decide la intención; el del ESP32 es la última línea de defensa.
- ⚠️ El contrato serie es de **dos lados**: cambiarlo exige tocar firmware y
  `esp32_hub.py` a la par (y re-validar en hardware).
- ⚠️ Abrir el puerto serie **resetea el ESP32** (DTR): el host debe esperar
  ~2 s tras `open()` (`config_esp32.py:ESP32_ESPERA_POST_OPEN_S`) — y ese
  reset es deseable: deja el hub en estado conocido, todo apagado.

---

## ADR-018
### Serial del ESP32 en hilo daemon aislado; el estado deseado ES el heartbeat

**Contexto.** El I/O serie es lento y falible; dentro de `bucle_control`
colgaría el lazo de 15 Hz (disparando watchdogs) y dentro del loop de red
bloquearía a los clientes. Mismo problema ya resuelto para la cámara.

**Decisión.** `esp32_hub.HiloEsp32` (patrón `HiloCamara`): hilo `daemon`,
dueño exclusivo del puerto (`Serial(..., exclusive=True)` — dos procesos
jamás comparten el ESP32), API no bloqueante bajo lock
(`set_laser()/estado()/detener()`, `esp32_hub.py:140-155`), toda excepción
muere dentro. El bucle reenvía el **estado deseado** (`LASER 1 ON|OFF`) a
`ESP32_HEARTBEAT_HZ` (5 Hz, con piso de 2 Hz en código): **ese comando es el
heartbeat** del watchdog del ESP32 — no hay un canal de "keepalive" aparte
que pudiera mantener vivo un estado no deseado. La intención `set_laser(True)`
**caduca** (`ESP32_DESEO_FRESCURA_S` = 2 s): quien decide debe reafirmarla en
cada tick, así un decisor muerto nunca deja el láser encendido; y se **borra
al desconectar** — una reconexión sola jamás re-enciende. La telemetría
(`laser_confirmado`, watchdog) sale del `STATUS` **real** del firmware
(1 Hz), no del deseo; tras conectar se manda un `STATUS` **antes** del primer
mando (el TRIPPED visto ahí es el auto-disparo esperado del reset por DTR, no
se alarma; la alarma "se DISPARÓ EN SESIÓN" queda para disparos posteriores).
El puerto se identifica **por protocolo** (PING→PONG probando candidatos,
`esp32_hub.py:369`): el by-id CP2102 solo ordena candidatos (los clones
comparten serial de fábrica) y jamás se toca un `ttyACM` (familia del brazo).
Ante error de I/O **o silencio total** (>2 s sin respuestas,
`esp32_hub.py:260`), el hub cierra y **no comanda nada** durante el backoff:
el watchdog del ESP32 apaga.

**Consecuencias.**
- ✅ Un ESP32 desconectado/colgado jamás afecta al control del brazo.
- ✅ La reacción a cualquier duda es *callar* — que es exactamente lo que el
  firmware interpreta como "apágalo todo". Fail-safe compuesto.
- ✅ Tras una reconexión el láser queda APAGADO hasta que el decisor reafirme
  la intención (el latch TRIPPED se limpia con el primer mando, por
  contrato, pero ese primer mando siempre es OFF).
- ⚠️ El disparo del watchdog del ESP32 es transitorio en telemetría (el
  propio mando lo limpia): la evidencia estable es el aviso en consola
  (`esp32_hub.py:_procesar_linea`).
- ⚠️ El decisor debe llamar `set_laser(True)` en CADA tick mientras quiera el
  láser encendido; "mandar una vez y olvidarse" produce apagado a los 2 s.

---

## ADR-019
### La DECISIÓN del láser vive en `bucle_control` (AND con el paro), reafirmada en cada tick

**Contexto.** El láser debe apagarse con el PARO, con el hombre-muerto y con
cualquier desconexión — las mismas garantías que el movimiento. Si la
decisión viviera en la fuente o en el servidor, cada fuente nueva tendría que
reimplementar la regla del paro (y podría olvidarla).

**Decisión.** `Comando.laser` es una **intención sostenida por tick** (no un
evento on/off): la fuente lo pone en `True` en cada `sondear()` mientras el
operador mantenga la orden — mismo modelo hombre-muerto que los deltas. La
decisión final es del núcleo: `bucle_control(hub=...)` llama
`hub.set_laser(bool(cmd.laser) and not paro)` en **CADA tick,
incondicionalmente** (`nucleo.py:comandar_laser`) — no "al cambiar de
estado", porque la intención caduca en el hub (`ESP32_DESEO_FRESCURA_S`) y a
los 2 s el láser se apagaría solo en pleno uso. El `paro` usado es el estado
FINAL del tick (después de `atender_paro` y del rearme). La reafirmación
ocurre **también en la rama de fallos de lectura del bus**: el láser es un
dispositivo aparte — un bus caído no lo apaga, pero un PARO llegado durante
el fallo sí, en ese mismo tick. En `cmd.salir` se manda `set_laser(False)`
explícito antes de retornar (el apagado ordenado del hilo —
`detener()+join()` — es de quien creó el hub, paso 4). Con `hub=None`
(default) el comportamiento es idéntico al previo: V1/V2/teclado intactos.

**Consecuencias.**
- ✅ Paro ⇒ láser OFF en el mismo tick, pida lo que pida la fuente.
- ✅ Fuente muerta/colgada ⇒ deja de reafirmar ⇒ OFF a los 2 s (TTL del hub)
  aunque el núcleo siga corriendo y reafirmando el último deseo `False`.
- ✅ Núcleo muerto/colgado ⇒ nadie reafirma ⇒ OFF a los 2 s (TTL) o ~1 s
  (watchdog del ESP32 si el hub también murió). Defensa en profundidad.
- ⚠️ Toda fuente futura con láser debe mandarlo SOSTENIDO (True cada tick);
  un "toggle" de un solo tick produce un parpadeo, no un encendido.
- ⚠️ Tras un rearme, el núcleo obedece `cmd.laser` de inmediato: es la
  FUENTE quien debe limpiar su intención con el paro/watchdog, para que el
  láser no reviva con el rearme sin orden fresca del operador.
  **Implementado en el paso 3**: `FuenteWebSocket._laser_pedido` se limpia
  en `pedir_paro()` (el borrado crítico), `pedir_rearmar()`,
  `controlador_desconectado()`, `controlador_conectado()`, `soltar_todo()`
  y el bloque no-vivo de `sondear()` — los mismos puntos que vacían
  `_activos`, más el rearme. `set_laser_pedido()` refresca
  `_ultimo_mensaje` (es actividad del controlador, como `set_control`).
  Doble candado tras un paro: el AND del núcleo apaga DURANTE el paro; los
  borrados de la fuente evitan el revivir DESPUÉS del rearme. El de
  `pedir_rearmar()` salió de la revisión adversarial del paso 3: un
  láser-ON del controlador EN VUELO puede aterrizar justo después del paro
  de un espectador (conexiones distintas, sin orden entre sí) y
  re-latchear la intención durante todo el paro; con el borrado en el
  rearme, solo puede encender una orden posterior al rearme — y el orden
  TCP de la conexión del controlador garantiza que un ON pre-paro nunca
  llega después de su propio "rearmar" (`tests/test_ws.py` L09; los 4
  borrados verificados por mutación).

---

## ADR-020
### Láser en el servidor: mensaje solo-controlador, hub tolerante al arranque, telemetría del estado REAL

**Contexto.** Con la intención (fuente), la decisión (núcleo) y el I/O
(hub) ya construidos, faltaba el cableado del servidor: quién puede pedir
el láser, cómo arranca el hub sin volverse una dependencia dura, y qué ve
la página.

**Decisión.**
- **Mensaje `{"type":"laser","active":bool}` SOLO del controlador**: el
  handler vive detrás del guard de rol (`servidor_ws.py:_procesar_mensaje`),
  nunca en la sección temprana de `paro`/`ping`. Validación bool ESTRICTA
  calcada de `control` (un `"true"` string encendería un láser que el
  cliente quiso apagar). El espectador tiene el PARO para emergencias — que
  además borra la intención en la fuente.
- **Arranque tolerante (patrón cámara)**: `HiloEsp32` se crea en `main()`
  antes del brazo (solapa el reset por DTR de ~2 s con el preflight),
  conecta en segundo plano con su backoff; sin ESP32, el control sigue y la
  telemetría dice por qué. `--sin-esp32` no abre serie alguno (hub=None ⇒
  comportamiento idéntico al previo a la Fase 1); `--puerto-esp32` fuerza
  puerto (un ttyACM se rechaza sin abrirlo, regla del hub).
- **Telemetría = estado REAL**: el broadcast lleva
  `laser: {conectado, encendido, watchdog, detalle}` desde `hub.estado()`
  (lo que confirmó el `STATUS` del firmware), jamás la intención — la
  página del paso 5 muestra lo que ES, no lo que se pidió. `None` = láser
  deshabilitado; `bienvenida.laser_disponible` para pintar el botón desde
  el arranque.
- **Apagado ordenado en el `finally` de `main()`**: `pedir_salir()` →
  `hilo.join(5)` (el bucle manda su OFF al salir) → `hub.detener()` →
  `hub.join(1)` (el STOP sale por el cable antes de morir el proceso) →
  ceremonia del brazo. Si el join vence o el proceso muere feo
  (`os._exit`), el watchdog de 1 s del firmware apaga igual: última línea
  de defensa, no la primera.

- **Autoridad por IDENTIDAD, no por rol capturado**: todo mensaje que manda
  (control, laser, rearmar, soltar_todo, paso, cámara) y el `ping` que
  alimenta el hombre-muerto exigen `ws is estado.controlador`, no la
  variable local `rol` (que se capturó al conectar y no caduca). Así, un
  frame en vuelo de un controlador que ya perdió el rol no puede encender
  el láser, mover el brazo ni mantener vivo el watchdog bajo el operador
  nuevo. El PARO sigue aceptándose de cualquiera — pero el de un espectador
  **no** refresca el reloj del controlador (`pedir_paro(es_controlador=)`):
  si el operador murió en silencio, el paro de un tercero no debe fingir
  que "volvió a latir".

**Consecuencias.**
- ✅ Cadena completa verificable sin hardware: `tests/test_ws.py` S06
  demuestra clic WS → `LASER 1 ON` en el serial simulado → telemetría de
  vuelta; S05 el paro de espectador por otra conexión y el rearme que no
  re-enciende, por sockets reales; S07 el hombre-muerto E2E (callar o
  cerrar la pestaña con el láser encendido); S08 la guardia de identidad.
- ✅ El ESP32 es 100% opcional: ausente, roto o deshabilitado, el control
  del brazo es byte-a-byte el de antes.
- ⚠️ El hub arranca aunque no haya ESP32 y reintenta cada 2 s para
  siempre: es ruido de consola esperado (un candidato fallando), no un
  error — `--sin-esp32` lo silencia del todo.
- ⚠️ La página vieja (sin fase 1) ignora `laser`/`laser_disponible`: no
  hay ruptura de protocolo, pero tampoco botón — el paso 5 la actualiza.

---

## ADR-021
### El botón del láser es hold-to-fire y el indicador muestra el estado REAL, no la intención

**Contexto.** Un botón de encendido/apagado por conmutación (toggle) deja el
láser encendido si el operador cierra la pestaña, pierde la red o
simplemente se distrae — y en remoto nadie está al lado del brazo. Además,
pintar "encendido" porque *pedimos* encenderlo es mentir: entre la página y
el LED hay una red, un servidor, un puerto serie y un firmware.

**Decisión.** El botón es **hold-to-fire**, exactamente el patrón de los
controles de movimiento: `pointerdown` manda `{laser,active:true}` y
`pointerup`/`pointercancel`/`pointerleave` mandan `active:false`
(`web/index.html:presionarLaser/soltarLaser`). El láser viaja **en el mismo
saco** que los controles: `soltarTodoLocal()` lo suelta también, así que
todo lo que ya soltaba los controles — perder el foco, ocultar la pestaña,
`pagehide`, datos viejos (>1,5 s), rearmar, y **enterarse de un PARO por el
broadcast** — apaga el láser sin esperar a que el operador suelte el botón.
El indicador se pinta **solo** con la telemetría del hub
(`laser_confirmado` del `STATUS` del firmware): verde = encendido
confirmado, gris = apagado, ámbar = ESP32 desconectado (con el motivo real
en la línea de detalle). `laser_disponible` de la bienvenida decide si la
tarjeta existe: con `--sin-esp32` no se pinta nada.

**Consecuencias.**
- ✅ Soltar el botón, cambiar de ventana, cerrar la pestaña o perder la red
  apagan el láser. Sumado al hombre-muerto del servidor y al watchdog del
  ESP32, hay tres capas que convergen en "apagado".
- ✅ El operador nunca ve "encendido" si el LED no lo está: si el ESP32 se
  cae con el botón pulsado, el indicador pasa a ámbar en <1 s.
- ✅ Los espectadores ven el estado real (tarjeta visible, botón
  deshabilitado): útil para vigilar sin poder disparar.
- ⚠️ Con el ESP32 caído el botón sigue habilitado a propósito (el hub
  reconecta solo en ~2 s y la intención debe poder llegar); es el
  indicador, no el botón, quien dice la verdad.
- ⚠️ Mantener pulsado NO sobrevive a un congelado del watchdog: al
  recuperarse hay que soltar y volver a pulsar (orden fresca). Es la misma
  regla que ya rige para los controles de movimiento.

---

## ADR-022
### Modo pose (líder remoto): pose→deltas acotados reusando el núcleo, con precedencia sobre los botones

**Contexto (Fase 2).** Un brazo líder físico en la máquina del operador
remoto manda su pose por WebSocket y el follower debe seguirla. Reescribir
la seguridad para esta modalidad (o mandar posiciones "directas" al bus)
habría duplicado — o esquivado — las cinco capas del núcleo.

**Decisión.**
- El cliente manda POSES ABSOLUTAS (`{"type":"objetivo","pos":{motor:v}}`,
  solo el controlador con identidad vigente, a ~30 Hz) y la conversión vive
  en `FuenteWebSocket`: `deltas[m] = pose[m] − estado.objetivo[m]`,
  **acotados a `POSE_TOPE_POR_TICK`** (config_ws) — ese tope ES el límite
  de velocidad del seguimiento (tope × hz; 8.0 a 15 Hz ≈ 120 u/s). El núcleo
  aplica después, sin cambios, correa, clamp, guardia de dirección,
  `max_relative_target` y PARO: si el líder salta (o el operador lo suelta
  y cae por gravedad), el follower lo persigue gradual y acotado, jamás de
  golpe.
- **El stream de poses ES el heartbeat**: cada pose válida refresca el
  hombre-muerto (como `set_control`). Sin poses ni otros mensajes en
  `watchdog_ms` → congelado normal (torque activo).
- **Pose "fresca" = recibida dentro de la ventana del watchdog.** Con pose
  fresca los botones se IGNORAN (una sola modalidad de control a la vez);
  una pose rancia se BORRA en el propio sondeo — no puede resucitar más
  tarde ni dejar los botones bloqueados para siempre. Los `_activos` no se
  tocan al entrar la pose: si el stream muere, un botón aún mantenido
  vuelve a actuar (determinista y documentado).
- **Limpieza como `_activos`**: paro, desconexión, conexión nueva,
  soltar_todo y el bloque no-vivo borran la pose. En el paro, si el líder
  sigue vivo su PRÓXIMA pose (~33 ms) la repone — eso es control activo
  con el núcleo ignorando deltas durante el paro, no un residuo. NO se
  borra en `pedir_rearmar()` (a diferencia del láser): una pose en vuelo
  que cruce un paro caduca sola por la ventana de frescura (≤500 ms),
  mientras que un rearme real llega segundos o minutos después; el láser
  necesitó ese borrado porque su intención NO caduca por tiempo de mensaje
  sino por reafirmación.
- **Validación estricta con rechazo TOTAL** en la fuente (patrón
  `set_control`): un motor desconocido o un valor no-finito descarta la
  pose entera y responde error — un bug de calibración debe gritar al
  primer mensaje, no mover 5 de 6 articulaciones. Un mensaje inválido no
  toca la pose previa.

**Consecuencias.**
- ✅ Cero cambios en `nucleo.py`: la modalidad nueva hereda las cinco capas
  (ADR-001/002 pagan de nuevo).
- ✅ El navegador (espectador) no puede mandar poses: guardia de identidad
  + rol de la Fase 1 tal cual.
- ✅ Botones y pose no se pisan: la precedencia es determinista y por
  frescura, sin flags de modo que puedan quedarse pegados.
- ⚠️ `POSE_TOPE_POR_TICK` es EL parámetro de sensación (lag vs latigazo).
  **Ajustado en hardware (paso 5, 2026-07-29): 8.0** — el 6.0 inicial se
  sentía "a pasitos"; con 8.0 el seguimiento quedó suave y la red de
  seguridad (brusco→acotado, soltar→baja acotado) siguió intacta.
- ⚠️ Si el cliente del líder manda poses a menos de ~2 Hz (ventana del
  watchdog de 500 ms), el seguimiento parpadea entre pose y congelado: el
  stream debe correr a ≥10 Hz (30 Hz recomendado).

---

## ADR-023
### Cliente del líder LIGERO (sin lerobot/torch) y con el MISMO código local y remoto

**Contexto (Fase 2).** El operador remoto instala el cliente en SU Windows.
Instalar lerobot+torch en Windows es lo que rompe la instalación (compilar,
GPU, gigas) y NO hace falta para LEER 6 servos.

**Decisión.** `cliente_lider/` usa solo TRES dependencias puras-Python
(`pyserial`, `feetech-servo-sdk`, `websocket-client`): venv en segundos,
sin compilar. Lee `Present_Position` con `scservo_sdk` a ~30 Hz, torque
APAGADO (el líder se mueve con la mano, a 5V), y manda
`{"type":"objetivo"}` — el stream ES el heartbeat. El MISMO código sirve
local y remoto: solo cambia la URL (`ws://IP-LAN` ↔ `wss://túnel`); la
auth va SIEMPRE por primer mensaje, nunca por query. PARO con `ESPACIO`,
rearme con `X`, cierre limpio con `ESC`/Ctrl+C (manda `soltar_todo` y el
servidor congela por watchdog). Reconexión sola al WS; replug del líder
reabre el bus sin tirar el WS (manteniendo `ping` para no disparar el
watchdog mientras tanto).

**Consecuencias.**
- ✅ Plug-and-play HECHO (paso 4): `instalar.bat` (verifica Python 3.10+,
  venv, 3 deps en segundos) + `correr.bat` (lee `config.txt` local — el
  token JAMÁS en el código ni en git) + `diagnostico.bat` (--solo-leer).
  Verificado de punta a punta en un Windows real. Lecciones grabadas en
  los .bat: van con CRLF (`.gitattributes`; con LF cmd.exe parte los
  tokens), TODA invocación de `%PY%` lleva `call` (con pyenv-win `python`
  es un .bat: sin call, el control se transfiere y el instalador muere
  en silencio), `notepad` se lanza con `start` (no bloquear), `chcp
  65001` + `sys.stdout.reconfigure(errors="replace")` (un "⛔" no debe
  tumbar el cliente en consolas cp850).
- ✅ Validación local y remota con el mismo binario (BRIEF §5).
- ⚠️ `write1ByteTxRx`/`read2ByteTxRx` del SDK son API inferida (el
  preflight solo verificó ping/read1Byte): todo protegido y con
  diagnóstico; se confirma en hardware en el paso 5.

---

## ADR-024
### Calibrar una vez y enviar el JSON; normalización COPIADA VERBATIM de lerobot y EEPROM verificada

**Contexto.** El operador remoto no debe instalar lerobot ni calibrar. La
calibración del líder se hizo UNA vez (lerobot en la Jetson) y el JSON
viaja con el cliente. El riesgo mortal: si el cliente normalizara
DISTINTO que lerobot, el líder y el follower vivirían en frames diferentes
y el follower iría a poses equivocadas.

**Decisión.** `normalizacion.py` COPIA VERBATIM de lerobot v0.4.4 (leída
del tag real): `SerialMotorsBus._normalize` (RANGE_M100_100 y RANGE_0_100,
con el `bounded_val` y la inversión por `drive_mode` exactos),
`encode/decode_sign_magnitude`, y el orden del `read()` (crudo →
decode bit 15 → normalize). Modos del SO101: `gripper` = RANGE_0_100, el
resto (incluido `wrist_roll`) = RANGE_M100_100. DATO CLAVE verificado en
ese código: el STS3215 aplica ÉL MISMO el homing offset (vive en su
EEPROM, escrito al calibrar) — `Present_Position` llega YA ajustada, así
que el cliente NO re-aplica el offset del JSON; en su lugar, al abrir
VERIFICA que la EEPROM de cada servo coincide con el JSON y ABORTA si no
(un desajuste = calibración de otro líder o recalibración posterior).
`--solo-leer` imprime la pose normalizada para el cross-check de
aceptación contra lerobot en la Jetson (paso 5).

**Consecuencias.**
- ✅ El operador no calibra nunca; el JSON es un archivo que se copia.
- ✅ Un JSON desactualizado se detecta al ARRANCAR, no moviendo mal.
- ⚠️ Si se recalibra el líder, hay que copiar el JSON nuevo al cliente
  (el mensaje de error lo dice).
- ⚠️ La igualdad numérica exacta con lerobot queda pendiente del
  cross-check en hardware (paso 5) — en software está probada contra
  valores calculados a mano del JSON real y con mutación (escala 199,
  sin clamp, sin signo, modo equivocado: los 4 detectados).

---

## ADR-025
### El COM del líder se resuelve por PROBE de protocolo, no por serial (el WCH lo cambia al replug)

**Contexto.** El follower se identifica por número de serie (ADR-004). Se
intentó lo mismo con el líder y NO sirve: confirmado en hardware que la
placa del líder (chip WCH, VID 0x1A86) cambia de serial en cada replug
(vistos 5B90041154 / 5B90040973 / 5B7B015218).

**Decisión.** `puerto_lider.py` enumera los COM con pyserial, ACOTA por
VID 0x1A86 (si ninguno lo reporta, prueba todos) y hace PROBE: abre cada
candidato a 1 Mbaud y pingea los ids 1-6 — el puerto del líder es el que
responde con LOS 6 (un dispositivo Feetech parcial o ajeno no pasa).
`--puerto` fuerza el candidato pero se VALIDA con el mismo probe: forzar
un puerto sin líder falla claro, jamás se opera a ciegas.

**Consecuencias.**
- ✅ Sobrevive a replugs y a varios dispositivos serie conectados.
- ✅ Mismo espíritu que el hub del ESP32 (identificación por protocolo,
  ADR-018): la identidad la da QUIÉN RESPONDE, no un nombre de puerto.
- ⚠️ El probe abre puertos ajenos un instante (solo lectura/ping a
  1 Mbaud); en la máquina del operador no hay otros dispositivos Feetech,
  y el filtro por VID reduce el barrido al mínimo.

---

## ADR-026
### Arranque del servidor por cadena de `exec`: el lanzador jamás mata al servidor

**Contexto.** Arrancar el servidor en la Jetson a mano exige activar conda,
exportar el token y, para remoto, correr cloudflared aparte y copiar la URL
a ojo. Un lanzador resuelve eso — pero un lanzador que gestione procesos
MAL puede hacer algo peor que la incomodidad: si al apagar interrumpe la
ceremonia del servidor (join del control, STOP al ESP32, aviso de 3 s,
torque off), el follower queda RÍGIDO con torque hasta cortar el 12V.

**Decisión.** `arrancar.sh` + `arranque_jetson.py` con una regla absoluta:
**el lanzador jamás envía SIGKILL ni terminate al servidor**.
- **Modo local — cadena de `exec`**: bash hace `exec python
  arranque_jetson.py`, y este hace `os.execv` al servidor. Queda UN solo
  proceso: el Ctrl+C de la terminal le llega DIRECTO a `servidor_ws.py` y
  no existe reenvío de señales que pueda fallar.
- **Modo túnel — mismo grupo de procesos**: servidor y cloudflared son
  hijos en el grupo del lanzador; el Ctrl+C de la terminal se los entrega
  el KERNEL a los dos a la vez. El lanzador solo ESPERA: se traga los
  KeyboardInterrupt repetidos (machacar Ctrl+C no interrumpe nada — el
  servidor además ignora SIGINT durante su limpieza) y, cuando el servidor
  termina su ceremonia, recién entonces detiene cloudflared (terminate y
  kill si hace falta: cloudflared no tiene hardware detrás). Un `kill -INT`
  directo al lanzador (que los hijos no ven) se detecta esperando 2 s y
  reenviando SIGINT UNA vez; `kill -TERM` se reenvía como TERM (aiohttp lo
  trata igual de graceful).
- **La lógica parseable vive en Python** (lección del cliente Windows):
  `servidor.config` (token/modo/host/sin_esp32/watchdog_ms; en .gitignore
  — el token solo vive en la Jetson y JAMÁS en el argv, que `ps` muestra a
  todo el sistema), la URL de cloudflared (regex sobre `tunel.log` —
  archivo, no pipe: cero deadlock por buffer lleno) convertida a
  `wss://…/ws` lista para el config del cliente, y los chequeos de
  dependencias con receta (aiohttp fatal; pyserial fatal solo si
  sin_esp32=no; cloudflared con el wget de aarch64 solo en modo túnel).
  Todo eso probado en `tests/test_arranque.py` (J01-J07) — lo ÚNICO no
  testeable sin la Jetson es la entrega de señales, y por eso su diseño es
  "no hacer nada" (exec / mismo grupo), no código.

**Consecuencias.**
- ✅ Un comando (`./arrancar.sh`) para ambos modos; en túnel imprime la
  URL `wss://` lista para pegar.
- ✅ El apagado seguro no depende de código nuevo: en local es EXACTAMENTE
  el Ctrl+C manual de siempre (mismo proceso).
- ⚠️ El lanzador no supervisa ni reinicia (no es systemd): si el servidor
  muere, el lanzador termina y lo dice. Deliberado: un restart automático
  con un brazo físico necesita decidirse aparte.
- ⚠️ En modo túnel la URL de trycloudflare CAMBIA en cada arranque: hay
  que actualizar el config.txt del cliente cada vez (limitación de los
  quick tunnels, ya conocida de la fase del túnel).

---

## ADR-027
### La correa vive POR DEBAJO de `max_relative_target`: por encima era peso muerto (spam + residuo)

**Contexto (hallazgo de hardware, 2026-07-30).** En operación
líder-seguidor la consola del servidor se inundaba, casi cada tick, con el
WARNING de LeRobot «Relative goal position magnitude had to be clamped to
be safe». Causa verificada en el código real de LeRobot v0.4.4
(`ensure_safe_goal_position`, `src/lerobot/robots/utils.py`): recorta cada
envío a ±`max_relative_target` (8) respecto a una lectura FRESCA que hace
dentro de `send_action`, y avisa ante cualquier recorte > 1e-4, sin
rate-limit. Con la correa en 12, el modo pose (deltas de hasta 8/tick)
montaba el objetivo en pos±12 en 2-3 ticks de movimiento sostenido y cada
envío pedía 12 → recorte a 8 → warning por tick. Con botones (paso ~1) el
adelanto rara vez superaba 8, por eso no se había notado.

**Análisis.** Como LeRobot recortaba TODO envío a ±8, el bus jamás vio una
ventaja mayor: los 4 puntos de correa por encima del `max_relative_target`
no aportaban NINGUNA autoridad de movimiento. Sí costaban: (1) el spam que
podía tapar un aviso real, y (2) un residuo de atasco MAYOR (al liberar
una articulación atascada, hasta 12 unidades de recorrido de alcance en
vez de 8). El 12 histórico venía de la V2 como default razonable; ningún
ADR lo fijaba por una razón medida.

**Decisión.** `CORREA_MAX = 7.5` — la correa SIEMPRE por debajo de
`MAX_RELATIVE_TARGET` (8.0), con margen. El margen de 0.5 existe porque
LeRobot compara contra SU lectura (milisegundos posterior a la nuestra):
en el borde exacto, una articulación moviéndose CONTRA el goal (gravedad,
oscilación bajo carga) aún dispararía el aviso. Propiedad ganada: tras la
reconciliación, la capa 4 de LeRobot casi nunca debe sonar — si suena, es
SEÑAL REAL, no ruido. Un test-constitución (`tests/test_v2.py` B00) exige
`CORREA_MAX < MAX_RELATIVE_TARGET` (y todo `CORREA_POR_MOTOR`): la
reconciliación no puede romperse en silencio. Fallback acordado si en
hardware quedaran avisos residuales bajo carga: 7.0.

**Alternativas rechazadas.**
- *Pre-acotar el envío al MRT en nuestro código*: duplica la regla de la
  capa 4 en dos implementaciones (deriva si LeRobot cambia semántica),
  agrega código al camino caliente y silencia por construcción la
  observabilidad de LeRobot. Alinear constantes logra el mismo cable con
  menos mecanismo.
- *Rate-limit/log-once del warning*: maquillaje — deja viva la
  incoherencia entre capas, filtra por string (frágil entre versiones) y
  amordaza la voz de una capa de seguridad.

**Consecuencias.**
- ✅ Consola limpia en líder-seguidor Y en botones (misma constante).
- ✅ Comportamiento en el cable prácticamente idéntico (hoy ya se enviaba
  pos±8 recortado; ahora se pide pos±7.5 directo): la sensación validada
  en el gate del paso 5 no cambia.
- ✅ MÁS seguro: residuo de atasco 12 → 7.5; repliegue del watchdog más
  corto.
- ⚠️ `MAX_RELATIVE_TARGET` queda intacto (8.0): es la última línea, con
  lectura propia, y su valor es del spec original validado en hardware.
- ⚠️ Pendiente el re-chequeo de 2 min en hardware: mover el líder rápido
  → consola limpia y sensación igual.

---

## ADR-028
### Panel del operador: flancos como camino rápido, `ESTADO` como LA VERDAD, y opcional de punta a punta

**Contexto (Fase 3).** Un segundo ESP32 en la máquina del operador con
botón LÁSER (hold-to-fire), botón PARO, OLED y 2 LEDs. Contrato serie
FIJO validado en hardware (115200, líneas): flancos `BTN ... DOWN|UP`,
`ESTADO LASER=<UP|DOWN> PARO=<UP|DOWN>` cada ~250 ms, `PONG PANEL` al
PING, `PANEL LISTO` al (re)arrancar; host→panel `LINEA <0-3> <≤21>`,
`LIMPIAR`, `LED LASER|PARO ON|OFF`, `PING`. El panel muestra "SIN ENLACE"
si el host calla ~3 s.

**Decisión** (`cliente_lider/panel.py`, hilo `HiloPanel` — patrón
HiloEsp32, cuarta vez):
- **Flancos = camino rápido; `ESTADO` = autoridad.** El láser es un nivel
  local que solo habla al servidor al CAMBIAR; cada `ESTADO` lo
  reconcilia: un `BTN LASER UP` perdido se corrige en ≤250 ms — jamás se
  queda pegado en ON. El PARO dispara en el flanco DOWN y también por
  transición UP→DOWN vista en `ESTADO` (flanco perdido); una vez por
  pulsación, sin repetir cada 250 ms. El rearme NO existe en el panel
  (deliberado: rearmar es un acto pensado).
- **Toda salida suelta el láser**: silencio del panel (>1 s = 4 ESTADO
  perdidos), `PANEL LISTO` a media sesión (reset ⇒ botones físicamente
  UP), fallo interno del hilo y `detener()` ordenado — el deseo del botón
  muere con quien lo lee, sin delegar en el cierre del WS (defensa en
  profundidad sobre el hombre-muerto del servidor y el TTL del hub).
- **OLED y LEDs muestran el estado REAL del servidor** (broadcast: láser
  confirmado por el firmware del follower, paro latcheado del núcleo),
  nunca la intención local — ADR-021 otra vez. Refresco periódico (1.2 s)
  + `PING` de keepalive: el watchdog de ENLACE del panel (~3 s) solo cae
  si el CLIENTE murió; si lo que murió es el servidor, la OLED dice
  `SIN SERVIDOR` con el refresco vivo — las dos pantallas significan
  cosas distintas a propósito.
- **Probe por protocolo** (`PING`→`PONG PANEL`): distingue al panel del
  brazo líder (Feetech binario a 1 Mbaud) y de cualquier otro serie;
  excluye el puerto del líder; `panel=` en config.txt fuerza (validado) o
  desactiva (`no`). **El panel es OPCIONAL**: sin él, el cliente opera
  igual (PARO por teclado), y su desconexión a media sesión degrada
  (reintento con backoff), no rompe.
- **Los botones llegan al servidor por el proxy `DestinoRed`** (en
  lider_main): el hilo del panel llama `.paro()/.laser()` directo
  (latencia mínima; envíos con lock de RedLider) sin conocer el ciclo de
  vida del WS, que se recrea en cada reconexión. Tras reconectar, si el
  operador venía SOSTENIENDO el láser, su nivel se re-aplica (orden
  activa, no residuo).

**Consecuencias.**
- ✅ PARO físico con latencia de flanco y a prueba de flancos perdidos;
  láser imposible de dejar pegado por un UP perdido.
- ✅ Cadena completa probada sin hardware: botón del panel simulado →
  DestinoRed → WS real → servidor real → núcleo en paro
  (`tests/test_lider.py` LR05) + 9 unitarias (`tests/test_panel.py`) con
  mutación de las 3 reconciliaciones.
- ⚠️ El contrato es de DOS lados (como el del hub): cambiarlo exige tocar
  el firmware del panel y `panel.py` a la par.
- ⚠️ El PARO del panel sin servidor conectado no puede parar nada (se
  avisa en consola y la OLED ya decía SIN SERVIDOR): el watchdog del
  servidor ya congeló el brazo al perderse la conexión.

---

## ADR-029
### Hub v2: el LED de paro viaja en el heartbeat del láser y la OLED muestra estado real

**Contexto.** El firmware v2 del hub del follower añade un LED de paro que
el hub NO conoce (lo manda el servidor) y una OLED. Extensión del contrato
(FIJA, dos lados): host→hub `LED PARO ON|OFF` y `LINEA <0-3> <≤21>` /
`LIMPIAR`, sin ack; alimentan el watchdog del hub pero NO limpian el latch
TRIPPED (solo `LASER 1 ...`/`STOP` lo limpian). El control del láser
(Fase 1) no cambia; el follower quedó en UN láser (no hay LASER 2).

**Decisión.**
- **`HiloEsp32.set_paro(bool)`**: nivel del LED = paro LATCHEADO del
  núcleo, que `bucle_control` reafirma en CADA tick junto al láser
  (`comandar_laser` pasó a ser `comandar_hub`: `set_laser(deseo AND
  no-paro)` + `set_paro(paro)` con el paro YA resuelto del tick). En el
  hub, `LED PARO ON|OFF` sale en CADA latido junto al `LASER 1 ...` —
  mismo heartbeat, así una línea perdida se corrige en ≤200 ms. Sin TTL:
  es display de un estado latcheado que el núcleo reafirma, no una
  intención que dispara. Se borra al desconectar (el núcleo lo repone en
  ≤1 tick). Resultado: PARO ⇒ láser off (ya existía) + LED PARO ON;
  rearme ⇒ LED PARO OFF en el mismo tick.
- **OLED del hub**: `formatear_lineas_hub()` (pura, ≤21, ASCII — espejo de
  la del panel del operador) con SOLO estado real: L0 conexión del
  operador (`CONECTADO`/`SIN CONTROLADOR`; la alimenta `publicar_estado`
  vía `set_app(controlador=...)` — lo único que el hub no sabe por sí
  mismo), L1 `LASER:on|off PARO:ACTIVO|ok` (láser CONFIRMADO por el propio
  firmware, no el deseo), L2 watchdog del hub. Pintado: `LIMPIAR` +
  repintado completo al (re)conectar, diffs on-change, y reescritura
  COMPLETA cada ~1.2 s (auto-reparadora y alimenta el watchdog de enlace
  de ~3 s de la OLED — aunque el heartbeat del láser ya lo alimenta, el
  refresco cura líneas perdidas).

**Consecuencias.**
- ✅ El operador junto al follower ve el paro y el láser REALES sin mirar
  una pantalla de PC.
- ✅ Robustez por reafirmación (como todo en este proyecto): nada depende
  de que una línea individual llegue.
- ⚠️ `LED PARO`/`LINEA` no tienen ack: su verificación es visual (paso de
  hardware); un `ERR` del hub ante un comando malformado sí se reporta.
- ⚠️ Contrato de dos lados: cambiarlo exige firmware + `esp32_hub.py` a
  la par (igual que ADR-018/028).

---

## Cómo mantener este archivo

Cuando tomes una decisión de diseño no obvia (o cambies una de estas), **añade o
edita un ADR** en lugar de solo cambiar el código: escribe el contexto, la
decisión y qué aceptas a cambio. Un ADR "reemplazado" no se borra; se marca como
**Sustituida por ADR-NNN** para conservar el historial del *porqué*.
