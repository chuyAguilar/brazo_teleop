# ARCHITECTURE — `brazo_teleop`

> Mapa de arquitectura de **software**, **hardware** y **red** del stack de
> teleoperación del SO-ARM101. Cada afirmación está anclada al código real con
> referencias `archivo:línea`. Documento vivo: cuando cambie el código, cambia esto.

## Alcance y supuestos de este documento

- **Ambición del proyecto:** teleoperación. Hoy el control es por **teclado**,
  por **web** y por **brazo líder remoto** (Fase 2 — **gate local SUPERADO
  en hardware, 2026-07-29**): el operador mueve un leader físico a mano y
  el follower lo replica — `cliente_lider/` en la máquina del operador +
  modo pose del servidor. Falta el paso 6 (túnel). Posiblemente **varios
  brazos** a futuro. Ver §12 «Hacia dónde va».
- **Cámara:** fase (a) — video MJPEG — **validada en hardware (Jetson Orin
  Nano)**: webcam USB auto-detectada, video fluido y control simultáneo
  confirmados. Fase (b) — selector, re-escaneo y toggle «ocultar video» en la
  página — **en producción en la Jetson**.
- **Audiencia:** el autor del proyecto, para depurar y modificar con confianza.
  Por eso el nivel de detalle es alto y nada se da por sabido.

---

## 1. La idea que sostiene todo el proyecto

**El bucle de control no sabe de dónde vienen las órdenes.** Recibe una
*fuente de comandos* abstracta y, en cada «tick», hace siempre lo mismo:

```
leer posiciones → preguntar a la fuente qué mover → aplicar deltas acotados → enviar al brazo
```

El teclado y la red son solo dos implementaciones de esa fuente. Ambas
alimentan **el mismo bucle**, así que **toda la seguridad de movimiento se
escribió una sola vez** y cada capa nueva la hereda gratis.

La interfaz está en `nucleo.py:46-77`:

```python
@dataclass
class Comando:                 # nucleo.py:46
    deltas: dict = field(default_factory=dict)  # motor -> incremento
    paro: bool = False         # paro de emergencia (torque off, dejar de enviar)
    rearmar: bool = False      # salir del paro (torque on, objetivo = posición actual)
    salir: bool = False        # terminar el bucle limpiamente
    laser: bool = False        # la fuente QUIERE el láser encendido ESTE tick
    avisos: list = field(default_factory=list)

@dataclass
class EstadoBrazo:             # nucleo.py:61
    posiciones: dict
    objetivo: dict
    paro: bool

class FuenteDeComandos:        # nucleo.py:69
    def sondear(self, estado: EstadoBrazo) -> Comando:
        raise NotImplementedError
```

Hoy hay **dos** fuentes concretas: `FuenteTeclado` (`teclado.py:176`) y
`FuenteWebSocket` (`fuente_ws.py:36`). La teleoperación líder-seguidor
(Fase 2) NO añade una tercera: el líder vive en la máquina del operador
remoto y entra por el **modo pose** de la propia `FuenteWebSocket`
(mensaje `objetivo`, ADR-022) — ver §12.

---

## 2. Modelo de capas (cómo creció el proyecto)

Cada capa se validó en hardware **antes** de construir la siguiente, y cada una
reutiliza la anterior. Las fechas y estados vienen del `README.md`.

```mermaid
flowchart TB
    V1["V1 · Monitor solo-lectura<br/>v1_monitor.py<br/>VALIDADA 2026-07-15"]
    V2["V2 · Control por teclado<br/>v2_teleop_teclado.py<br/>VALIDADA 2026-07-15"]
    WS["Servidor WebSocket (fase a)<br/>servidor_ws.py<br/>VALIDADA 2026-07-17"]
    WEB["Página web (fase b)<br/>web/index.html<br/>VALIDADA · túnel Cloudflare"]
    CAM["Cámara MJPEG (paso 4, fase a)<br/>camara.py<br/>VALIDADA (Jetson)"]

    V1 -->|"descubrió los rangos reales<br/>→ config.py"| V2
    V2 -->|"su bucle se volvió<br/>nucleo.py"| WS
    WS -->|"sirve y habla con"| WEB
    WS -->|"integra (opcional, aislada)"| CAM
```

- **V1** no mueve nada: lee las 6 articulaciones y registra el mín/máx real
  mientras mueves el brazo a mano. De aquí salieron los rangos que hoy viven en
  `config.py:82-93` (`RANGOS_OBSERVADOS`).
- **V2** es la primera vez que el software mueve el brazo. Su bucle **es**
  `nucleo.bucle_control`.
- **Servidor WS** envuelve ese mismo bucle para operarlo por red, sin tocarlo.
- **Web** es el cliente que sirve el propio servidor.
- **Cámara** añade video en la misma página, diseñada para no afectar jamás al
  control.

---

## 3. Mapa de módulos y dependencias

```mermaid
flowchart TD
    subgraph APPS["Aplicaciones (entrypoints ejecutables)"]
        v1["v1_monitor.py"]
        v2["v2_teleop_teclado.py"]
        srv["servidor_ws.py"]
        cli["cliente_prueba.py"]
    end

    subgraph FUENTES["Fuentes de comandos (implementan FuenteDeComandos)"]
        tec["teclado.py<br/>FuenteTeclado"]
        fws["fuente_ws.py<br/>FuenteWebSocket"]
    end

    subgraph NUCLEO["Núcleo y hardware"]
        nuc["nucleo.py<br/>bucle_control + interfaz"]
        brz["brazo.py<br/>envoltorio LeRobot"]
        prf["preflight.py<br/>chequeo de servos"]
        prt["puerto.py<br/>resolver puerto USB"]
        cfg["config.py<br/>constantes hardware/seguridad"]
    end

    subgraph REDCAM["Red y cámara"]
        cfgws["config_ws.py<br/>constantes de red/video"]
        cam["camara.py<br/>captura aislada"]
        web["web/index.html<br/>panel del navegador"]
    end

    subgraph HUB["Hub ESP32 (láser) — cadena completa (pasos 1-5); falta validar en hardware (paso 6)"]
        hubmod["esp32_hub.py<br/>HiloEsp32 (serial aislado)"]
        cfge["config_esp32.py<br/>constantes del hub"]
        hubmod --> cfge
    end
    nuc -. "set_laser(deseo AND no-paro)<br/>+ set_paro(paro) cada tick" .-> hubmod
    srv -->|"crea el hub, telemetría<br/>y apagado ordenado"| hubmod

    v1 --> nuc
    v1 --> brz
    v1 --> prf
    v1 --> prt
    v2 --> tec
    v2 --> nuc
    v2 --> brz
    v2 --> prf
    v2 --> prt
    srv --> fws
    srv --> nuc
    srv --> brz
    srv --> prf
    srv --> prt
    srv --> cam
    srv --> web
    cli -.->|"WebSocket"| srv

    subgraph REMOTO["Máquina del OPERADOR remoto (Windows)"]
        lider["cliente_lider/<br/>líder físico 5V, sin torque"]
        nav["navegador<br/>(espectador de video)"]
    end
    lider -.->|"WS objetivo ~30 Hz<br/>(ES el heartbeat)"| srv
    nav -.->|"WS + MJPEG"| srv

    tec --> nuc
    fws --> nuc
    nuc --> brz
    brz --> cfg
    nuc --> cfg
    prf --> cfg
    prt --> cfg
    fws --> cfgws
    cam --> cfgws
    srv --> cfgws
```

Lectura rápida: **todo confluye en `nucleo.py`**, y `nucleo.py` solo habla con
`brazo.py` (que a su vez es el único que habla con LeRobot y el puerto serie).
Las constantes están segregadas: `config.py` es del hardware/núcleo,
`config_ws.py` es de la red/cámara — así la red puede cambiar sin tocar el
núcleo (`config_ws.py:1-5`).

---

## 4. Responsabilidad de cada módulo

### Núcleo y hardware

| Archivo | Responsabilidad | Puntos clave |
|---|---|---|
| `config.py` | Constantes de **este** hardware y de seguridad | `SERIAL_PLACA_FOLLOWER` (`:14`), `ID_CALIBRACION` (`:19`), `MOTORES` (`:22`), `RANGOS_OBSERVADOS` (`:82`), `LIMITES` (`:116`), `CORREA_MAX` (`:153`), `MAX_RELATIVE_TARGET` (`:39`) |
| `puerto.py` | Resuelve el puerto USB por número de serie | `resolver_puerto()` (`:17`); **no** cae a un `ttyACM` fijo por seguridad (`:4-7`) |
| `preflight.py` | Chequeo previo de los 6 servos (err/voltaje/temp) con `scservo_sdk` | `verificar_servos()` (`:48`); aborta si `err != 0` |
| `brazo.py` | Envoltorio del `SO101Follower` de LeRobot | `conectar()` (`:51`), `leer_posiciones()` (`:78`), `enviar()` (`:149`), `intentar_desactivar_torque()` (`:102`), `leer_vitales()` (`:167`) |
| `nucleo.py` | **El cerebro:** bucle de control genérico + interfaz de fuentes + ayudantes | `bucle_control()` (`:206`), interfaz (`:46-77`), ayudantes V1/V2 (`:84-167`) |

### Fuentes de comandos

| Archivo | Responsabilidad | Puntos clave |
|---|---|---|
| `teclado.py` | Lee stdin en crudo (funciona por SSH, sin librerías gráficas) | `FuenteTeclado` (`:176`), parseo puro `interpretar_bytes()` (`:80`) |
| `fuente_ws.py` | Buffer thread-safe alimentado por la red + **watchdog** + **modo pose** (Fase 2: deltas acotados hacia la pose del líder) | `FuenteWebSocket` (`:36`), `sondear()`, `set_laser_pedido()`, `set_objetivo_pose()` (validación estricta, heartbeat) |

### Aplicaciones (entrypoints)

| Archivo | Responsabilidad |
|---|---|
| `v1_monitor.py` | App V1: monitor de solo lectura; al salir escribe `rangos_observados.json` |
| `v2_teleop_teclado.py` | App V2: control por teclado |
| `servidor_ws.py` | Servidor HTTP+WS: orquesta hilos, tokens, roles, cierre limpio |
| `cliente_prueba.py` | Cliente de consola para probar el servidor (incluye pruebas del watchdog) |

### Red y cámara

| Archivo | Responsabilidad | Puntos clave |
|---|---|---|
| `config_ws.py` | Constantes **solo** de red/cámara | `WATCHDOG_MS` (`:19`), `HEARTBEAT_MS` (`:25`), `WS_HEARTBEAT_S` (`:32`), `CAMARA_*` (`:60-69`) |
| `camara.py` | Captura de webcam en hilo aislado (detección, buffer JPEG, reintentos) | `HiloCamara` (`:128`), `detectar_camaras()` (`:64`) |
| `web/index.html` | Panel de teleoperación autocontenido (HTML+CSS+JS, sin dependencias); incluye la fila de cámara de la fase (b) y el botón hold-to-fire del láser con su indicador de estado real | protocolo JSON (`:234-237`), fila de cámara (HTML `:192-199`, JS `:378-520`), láser (HTML `:204-213`, JS `:790-846`) |

### Cliente del líder (Fase 2 — corre en la máquina del operador, `cliente_lider/`)

| Archivo | Responsabilidad | Puntos clave |
|---|---|---|
| `cliente_lider/normalizacion.py` | Fórmula de lerobot v0.4.4 COPIADA VERBATIM + carga/validación del JSON | el homing lo aplica el SERVO (EEPROM); orden crudo→decode(bit 15)→normalize; gripper 0..100, resto ±100 |
| `cliente_lider/bus_lider.py` | Bus Feetech del líder: ping 6, torque OFF, verificación EEPROM≟JSON, lectura de pose | poses parciales JAMÁS (fallo de un motor = ciclo saltado); probe reutilizable (`probar_puerto`) |
| `cliente_lider/puerto_lider.py` | COM por PROBE (VID 0x1A86 acota; 6/6 pings deciden) | el serial del WCH cambia al replug: NUNCA identificar por serial |
| `cliente_lider/red_lider.py` | WS síncrono (websocket-client): auth por mensaje, stream `objetivo`, PARO/rearmar, cierre limpio | mismo código local (`ws://`) y remoto (`wss://` túnel); reconexión la decide el main |
| `cliente_lider/lider_main.py` | CLI + teclado + reconexión WS + replug del líder + proxy `DestinoRed` hacia el panel | `--solo-leer` = herramienta del cross-check de normalización contra lerobot |
| `cliente_lider/panel.py` | Panel físico del operador (Fase 3): botones LÁSER/PARO + OLED + LEDs por serie (contrato FIJO) | flancos = camino rápido, `ESTADO` = LA VERDAD; toda salida suelta el láser; opcional de punta a punta (ADR-028) |

### Hub ESP32 (láser — Fase 1; hoy la salida es un LED)

| Archivo | Responsabilidad | Puntos clave |
|---|---|---|
| `config_esp32.py` | Constantes del hub (baudios, heartbeat, TTL de la intención, timeouts, espera post-open) | heartbeat con piso de **2 Hz** en código (watchdog del firmware = 1 s); `ESP32_DESEO_FRESCURA_S` = caducidad de `set_laser(True)` |
| `esp32_hub.py` | `HiloEsp32`: dueño exclusivo del serie del ESP32, patrón `HiloCamara` | API no bloqueante `set_laser/set_paro/set_app/estado/detener`; detección por PING→PONG; heartbeat = estado deseado (láser + `LED PARO` en cada latido, hub v2); OLED con estado real (`formatear_lineas_hub`); silencio→desconexión |
| `esp32/hub_salidas/hub_salidas.ino` (fuera del repo, junto al proyecto) | Firmware Fase 0 (validado en hardware): watchdog 1 s, latch TRIPPED, todo LOW en reset | contrato serie FIJO (BRIEF_Fase1 §2) — de dos lados |

*Estado: paso 5 de la Fase 1 — la cadena está COMPLETA de la pantalla al
cable, verificada sin hardware: hub (`tests/test_esp32.py` E01-22), decisión
en `bucle_control` (ADR-019, `tests/test_v2.py` D01-06), intención en
`FuenteWebSocket` (`tests/test_ws.py` L01-09), servidor (ADR-020,
`tests/test_ws.py` S01-09) y página (botón hold-to-fire + indicador del
estado real — ADR-021, E2E de navegador contra el firmware emulado). Falta
la validación en hardware con el ESP32 y el LED reales (paso 6, §6 del
BRIEF).*

---

## 5. El núcleo: `bucle_control` y las capas de seguridad

`bucle_control` (`nucleo.py:206`) es el único bucle que toca el brazo. Su firma
revela lo genérico que es — recibe la fuente, no sabe cuál es:

```python
def bucle_control(brazo, fuente: FuenteDeComandos, hz: float,
                  limites: dict | None = None, correa: float = CORREA_MAX,
                  mostrar_display: bool = True, hub=None) -> None:  # nucleo.py:206
```

En cada tick (`nucleo.py:285` en adelante): (1) lee posiciones tolerando
transitorios del bus, (2) cada N muestras lee voltaje/temperatura, (3) sondea la
fuente, (4) atiende el PARO/rearme, (5) si hay `hub`, reafirma el láser con el
paro ya resuelto — `set_laser(bool(cmd.laser) and not paro)`, CADA tick,
también durante fallos del bus (ADR-019) —, (6) aplica los deltas y envía.

### Las cinco capas de seguridad de movimiento

Todas viven en el bloque de aplicación de deltas (`nucleo.py:388-424`). Cada una
responde a un fallo real detectado en hardware:

```python
for motor, delta in cmd.deltas.items():                       # nucleo.py:390
    ...
    obj = objetivo[motor]
    correa_motor = CORREA_POR_MOTOR.get(motor, correa)
    candidato = obj + delta
    # (3) CORREA dura contra la posición REAL:
    candidato = min(max(candidato, pos[motor] - correa_motor),
                    pos[motor] + correa_motor)
    # (1) CLAMP a los límites observados:
    candidato = recortar(candidato, limites.get(motor))
    paso_real = candidato - obj
    # (2) GUARDIA DE DIRECCIÓN: solo se mueve en el sentido del delta:
    if paso_real * delta <= 0:
        continue
    if abs(paso_real) > abs(delta):
        paso_real = math.copysign(abs(delta), paso_real)
    objetivo[motor] = obj + paso_real
brazo.enviar(objetivo)   # (4) max_relative_target recorta DENTRO de LeRobot
```

| # | Capa | Qué garantiza | Dónde |
|---|---|---|---|
| 1 | **Clamp** a límites | El objetivo nunca sale del rango físico real (con margen del 5%; 1% en gripper) | `config.py:LIMITES` (`:116`), aplicado en `nucleo.py:402` |
| 2 | **Guardia de dirección** | El objetivo solo avanza en el sentido de la orden; si arranca fuera, *reentra* sin saltar | `nucleo.py:408-411` |
| 3 | **Correa (leash)** | El objetivo nunca se adelanta ±7.5 u a la posición real (SIEMPRE bajo la capa 4, ADR-027): si el brazo se atasca, deja de forzar | `config.py:CORREA_MAX` (`:153`), aplicado en `nucleo.py:400` |
| 4 | **`max_relative_target`** | LeRobot recorta cada envío a ≤8 u (capa extra, dentro de `send_action`) | `config.py:39`, `brazo.py:149` |
| 5 | **PARO de emergencia** | Corta el torque al instante, prioridad absoluta, se reintenta si el bus falla | `atender_paro()` `nucleo.py:268-283` |

El **rearme** refresca `Goal_Position` *antes* de reactivar el torque, para que
el brazo no dé un tirón hacia el objetivo previo al paro (`nucleo.py:400-382`).

---

## 6. El servidor: modelo de cuatro hilos

En modo servidor conviven cuatro hilos que casi no se hablan. Esa separación es
la clave de que la red, la cámara o el láser nunca puedan colgar el brazo a
media orden.

```mermaid
flowchart LR
    subgraph PROC["Proceso servidor_ws.py"]
        direction TB
        subgraph NET["Hilo principal · asyncio + aiohttp"]
            wsh["/ws (WebSocket)"]
            httph["/ , /camara , /camaras (HTTP)"]
        end
        subgraph CTRL["Hilo de CONTROL (worker)"]
            loop["bucle_control(...) a ~15 Hz<br/>ÚNICO que toca el robot/serie"]
        end
        subgraph CAMT["Hilo de CÁMARA (daemon)"]
            capt["read() → JPEG"]
        end
        subgraph HUBT["Hilo del HUB ESP32 (daemon)"]
            hubt["HiloEsp32: heartbeat 5 Hz<br/>ÚNICO que toca el serie del ESP32"]
        end
        buf[("FuenteWebSocket<br/>buffer con lock")]
        fbuf[("buffer último JPEG<br/>con lock")]
    end

    wsh -->|"set_control / paro / ping /<br/>set_laser_pedido (solo controlador)"| buf
    buf -->|"sondear()"| loop
    loop -->|"enviar()"| serie[("bus serie Feetech")]
    loop -->|"set_laser(deseo AND no-paro)<br/>cada tick"| hubt
    hubt -->|"LASER 1 ON/OFF + STATUS"| esp[("serie del ESP32<br/>(ttyUSB, CP2102)")]
    loop -->|"guarda estado"| buf
    buf -->|"instantanea()"| wsh
    hubt -->|"estado() (telemetría)"| wsh
    capt --> fbuf
    httph -->|"lee frame"| fbuf
```

El arranque de los dos hilos principales está en `main()`
(`servidor_ws.py:802-824`):

```python
def correr_control():                                  # servidor_ws.py:802
    try:
        bucle_control(brazo, fuente, hz=args.hz, mostrar_display=False,
                      hub=hub)
    ...
hilo = threading.Thread(target=correr_control, name="control")
...
hilo.start()                                           # hilo de CONTROL
web.run_app(app, host=args.host, port=args.puerto, ...)  # hilo de RED (main)
```

Reglas de oro visibles en el código:

- El hilo de red **nunca** toca el robot: solo escribe/lee el buffer de
  `FuenteWebSocket` (`servidor_ws.py:8-9`).
- La cámara es **daemon** y aislada: «un stream caído JAMÁS toca al resto del
  servidor» (`servidor_ws.py:227`); las operaciones de cámara se difunden desde
  tareas propias para no bloquear la recepción del controlador y disparar el
  watchdog (`servidor_ws.py:410-422`).
- El **cierre limpio** ignora Ctrl+C durante la limpieza para no dejar el torque
  a medias, y fuerza la salida si el hilo de control queda atascado en I/O serie
  (`servidor_ws.py:770-809`).

### Roles y autenticación

- **Token obligatorio** por variable de entorno `BRAZO_TOKEN`; sin él el
  servidor no arranca (`servidor_ws.py:634-644`).
- El **primer** cliente autenticado es el **controlador**; los demás son
  **espectadores** de solo lectura (`servidor_ws.py:290-304`).
- Excepción de seguridad deliberada: el **PARO se acepta de cualquiera**
  (quien ve el brazo debe poder detenerlo); el rearme, solo del controlador
  (`servidor_ws.py:355-360`).
- El `BRAZO_TOKEN` real nunca viaja en una URL: para el video se emite un
  **token de sesión** efímero (`servidor_ws.py:117-123`).

---

## 7. La fuente de red y el watchdog (hombre-muerto)

`FuenteWebSocket` (`fuente_ws.py:36`) es el puente thread-safe: la red escribe
«qué está pulsado» bajo lock, y el hilo de control lo lee en `sondear()`. Ahí
vive el **watchdog** (`fuente_ws.py:184-215`):

```python
vivo = (self._hay_controlador
        and self._ultimo_mensaje is not None
        and (time.monotonic() - self._ultimo_mensaje) <= self._watchdog_s)
if vivo:
    pose_fresca = (self._pose is not None
                   and (time.monotonic() - self._pose_ts) <= self._watchdog_s)
    if self._pose is not None and not pose_fresca:
        self._pose = None            # una pose rancia no resucita ni bloquea
    if pose_fresca:                  # MODO POSE (Fase 2): ignora los botones
        for motor, valor in self._pose.items():
            delta = valor - estado.objetivo[motor]      # hacia la pose...
            delta = clamp(delta, ±POSE_TOPE_POR_TICK)   # ...a velocidad acotada
            cmd.deltas[motor] = delta
    else:                            # MODO BOTONES (fase b)
        for motor, direccion in self._activos:
            cmd.deltas[motor] = cmd.deltas.get(motor, 0.0) + direccion * self._paso
    cmd.laser = self._laser_pedido   # el láser solo se pide con controlador VIVO
else:
    if self._activos:
        self._activos.clear()   # un paquete tardío NO reanuda el movimiento
    self._laser_pedido = False  # la intención del láser NO sobrevive al congelado
    self._pose = None           # la pose tampoco
    # ... marca watchdog disparado y camina el objetivo hacia la posición real
```

La intención del láser (`_laser_pedido`, Fase 1 paso 3) sigue las mismas
reglas hombre-muerto que `_activos`: se limpia en `pedir_paro()` (crítico —
sin ese borrado el láser reviviría solo al rearmar, porque el núcleo obedece
`cmd.laser` al instante), en `pedir_rearmar()` (cierra la carrera del ON en
vuelo que cruza el paro de un espectador por otra conexión: tras un paro solo
enciende una orden POSTERIOR al rearme), en
`controlador_desconectado()`/`_conectado()`, en `soltar_todo()` y en el
bloque no-vivo de arriba (ADR-019, invariante 15 de CONTEXT,
`tests/test_ws.py` L01-L09).

Semántica crítica: si el controlador deja de latir por más de `WATCHDOG_MS`
(500 ms por defecto, `config_ws.py:19`), o su conexión se cierra, el brazo se
**congela con torque puesto** — **nunca** cae. Cortar torque es exclusivo del
PARO explícito (`fuente_ws.py:8-14`). Dos temporizadores independientes lo
protegen: el **heartbeat de mando** (ping JSON, `HEARTBEAT_MS=100`) y el
**heartbeat de protocolo** WebSocket (`WS_HEARTBEAT_S=5`, `config_ws.py:26-32`)
que libera peers cuya red murió en silencio.

---

## 8. Flujo de datos completo

### Camino local (teclado)

```
tecla mantenida
  → teclado.py: lee stdin crudo (termios) → interpretar_bytes() → Comando(deltas)   [teclado.py:80,223]
  → nucleo.bucle_control: clamp + correa + dirección                                 [nucleo.py:388]
  → brazo.enviar() → LeRobot send_action() → bus serie Feetech → servos              [brazo.py:149]
```

### Camino remoto (web / celular) — ida y vuelta

```mermaid
sequenceDiagram
    participant N as "Navegador (celular)"
    participant CF as "Túnel Cloudflare"
    participant S as "servidor_ws · hilo red"
    participant F as "FuenteWebSocket (buffer)"
    participant C as "bucle_control · hilo control"
    participant B as "brazo.py / LeRobot"
    participant SV as "Servos"

    N->>CF: WS {type:control, motor, dir, active:true}
    CF->>S: reenvía
    S->>F: set_control(motor, dir, true)
    Note over C: cada ~66 ms (15 Hz)
    C->>F: sondear(estado)
    F-->>C: Comando(deltas)
    C->>C: clamp + correa + guardia de dirección
    C->>B: enviar(objetivo)
    B->>SV: send_action (bus serie)
    C->>F: guarda EstadoBrazo
    Note over S: cada ~100 ms
    S->>F: instantanea()
    S-->>N: WS {type:estado, posiciones, objetivo, paro}
    N->>N: mueve barras y números en vivo
```

Detalles anclados al código:
- Recepción y validación estricta del mensaje: `_procesar_mensaje()`
  (`servidor_ws.py:341`), con validación de tipos para que `{"dir":true}` o
  `{"active":"false"}` no muevan el brazo al revés (`servidor_ws.py:377-386`).
- Publicación de estado ~10 Hz: `publicar_estado()` (`servidor_ws.py:526`).
- Lado navegador: envío de control en `presionar()` (`web/index.html:773`) y
  recepción de estado en `alRecibirEstado()` (`web/index.html:908`).

### Camino del video (carril aparte, nunca cruza el control)

```
webcam USB → HiloCamara.read() → cv2.imencode(JPEG) → buffer con lock            [camara.py:228]
  → GET /camara?s=<token_sesión> → stream MJPEG (multipart/x-mixed-replace)       [servidor_ws.py:163]
  → <img id="video"> en la página                                                 [web/index.html:189]
```

Seguridad visual: si la cámara pierde señal, el hilo **limpia el buffer**
(`camara.py:172-183`) y el endpoint corta el stream — nunca se muestra un frame
congelado que parezca video en vivo mientras mueves un brazo real.

---

## 9. Topología de hardware y red

```mermaid
flowchart LR
    cel["Celular / navegador<br/>(datos móviles)"] -->|"HTTPS / WSS"| cf["Túnel Cloudflare"]
    cf --> server
    win["PC Windows<br/>(desarrollo)"] -->|"WS por tailnet<br/>100.80.150.79:8765"| server

    subgraph jetson["Jetson Orin Nano (Yahboom) · host 'yahboom'"]
        server["servidor_ws.py :8765<br/>(conda env lerobot)"]
        webcam["Webcam USB"] -->|"OpenCV / V4L2"| server
    end

    server -->|"USB · /dev/serial/by-id<br/>serial 5AAF219006"| board["Placa driver Seeed<br/>(chip WCH CH343)"]
    board -->|"bus Feetech 1 Mbaud"| servos["6× STS3215<br/>FOLLOWER @ 12V"]
    leader["Brazo LEADER @ 5V<br/>(hardware presente,<br/>aún sin módulo)"] -.->|"futuro"| server
```

### Inventario

- **Brazo follower:** SO-ARM101, 6× servos Feetech STS3215 (`config.py:31-33`),
  alimentado a **12V**.
- **Brazo leader:** presente físicamente, alimentado a **5V**. Regla de oro:
  **NUNCA cruzar los eliminadores** — 12V en un servo de 7.4V dispara la alarma
  de sobrevoltaje (README §Seguridad).
- **Placa driver:** Seeed (SKU 100011625, chip WCH CH343), serial USB
  `5AAF219006` (`config.py:11-14`).
- **Hub ESP32 (láser):** ESP32 DevKit V1 (chip serie CP2102) por
  `/dev/ttyUSB*` — familia distinta de los `ttyACM` del brazo. Firmware
  `hub_salidas.ino` (Fase 0, validado): watchdog de 1 s, todo apagado en
  reset. Hoy gobierna un LED; el láser real es la Fase 2.
- **Cómputo (host):** **Jetson Orin Nano (Yahboom)**, JetPack 6.2 (L4T
  R36.4.3), Ubuntu 22.04 **aarch64**, host `yahboom`, usuario `jetson`,
  entorno conda `lerobot` (LeRobot 0.4.4, fork Seeed) con **torch en CPU**,
  usuario en grupo `dialout`.
- **Red:** Tailscale (tailnet, IP `100.80.150.79`) para desarrollo desde
  Windows; **túnel Cloudflare** para acceso público desde el celular.
- **Calibración:** id `my_awesome_follower_arm`, no se recalibra
  (`connect(calibrate=False)`, `brazo.py:61`).
- **Puerto:** resuelto siempre por serial en `/dev/serial/by-id/` porque los
  `/dev/ttyACM*` se reordenan entre arranques (`puerto.py:1-7`).

> **Migración laptop → Jetson (2026-07-21).** El proyecto se movió del laptop
> Linux Mint viejo (host `chuy`, tailnet `100.72.226.69`) a la Jetson Orin
> Nano. El código es **portable y no cambió**: el mismo serial de placa
> `5AAF219006` identifica el puerto en la Jetson, y la calibración se copió
> del laptop (mismos JSON, id `my_awesome_follower_arm`). **Nada de la
> arquitectura, las decisiones (DECISIONS.md) ni las garantías de seguridad
> cambia con la migración** — solo el host, la IP del tailnet y la arquitectura
> del CPU (aarch64).

---

## 10. Seguridad en profundidad (resumen transversal)

| Nivel | Mecanismo | Dónde |
|---|---|---|
| Físico | 12V follower / 5V leader, nunca cruzar; nunca hot-plug | README §Seguridad |
| Arranque | Preflight: ping + `err`/voltaje/temp; aborta si `err != 0` | `preflight.py:48` |
| Puerto | Resolución por serial; sin fallback a puerto fijo | `puerto.py:17` |
| Movimiento | Clamp · correa · guardia de dirección · `max_relative_target` | `nucleo.py:388-424` |
| Emergencia | PARO (torque off), prioridad absoluta, reintentable | `nucleo.py:268-283` |
| Red | Watchdog (congela, no cae) · heartbeat mando + protocolo | `fuente_ws.py:156`, `config_ws.py:14-32` |
| Acceso | Token obligatorio · roles · token de sesión para video | `servidor_ws.py:634,290,117` |
| Cierre | Ctrl+C ignorado en limpieza · aviso antes de soltar torque · salida forzada si el serie se atasca | `servidor_ws.py:770-809` |
| Bus | Reintentos ante transitorios half-duplex («no status packet») | `brazo.py:51-76`, `nucleo.py:153-167` |

---

## 11. Cómo se ejecuta cada capa (referencia rápida)

```bash
conda activate lerobot
cd ~/brazo_teleop

python v1_monitor.py                    # V1: monitor (mueve el brazo a mano)
python v2_teleop_teclado.py             # V2: control por teclado
export BRAZO_TOKEN='un-token-largo'     # obligatorio para el servidor
python servidor_ws.py                   # servidor, solo 127.0.0.1
python servidor_ws.py --host 100.80.150.79   # expone al tailnet (Jetson)
python cliente_prueba.py --token '...'  # cliente de consola de prueba
```

La página web se abre en `http://<IP>:8765/` (la sirve el propio servidor,
`servidor_ws.py:139-146`).

---

## 12. Hacia dónde va (puntos de extensión en el código)

La ambición es **teleoperación líder-seguidor** y **varios brazos**. El diseño
actual ya deja preparados los puntos de entrada:

- **Control por líder (Fase 2)** → pasos 2-5 HECHOS: modo pose del
  servidor (ADR-022), cliente ligero `cliente_lider/` (ADR-023/024/025),
  instalador doble-clic, y **GATE LOCAL SUPERADO en hardware**
  (2026-07-29: mapeo de las 6 articulaciones sin inversiones, ±100 en
  topes, PARO/hombre-muerto OK, `POSE_TOPE_POR_TICK` afinado a 8.0 —
  `cliente_lider/VALIDACION_PASO5.md`). Falta el paso 6: repetir la
  operación por el túnel Cloudflare (`wss://`), mismo cliente.
- **Varios brazos** → hoy `BrazoFollower` (`brazo.py:29`) y el bucle asumen un
  solo brazo (un `ID_CALIBRACION`, un serial). Escalar implicaría parametrizar
  `config.py` por brazo (varios seriales/ids) e instanciar un `bucle_control`
  por brazo, o extender el bucle a múltiples brazos. La segregación actual de
  constantes ayuda: el hardware ya está aislado en `config.py`.
- **Cámara** → la fase (b) está ENTREGADA (pendiente de primera prueba en la
  Jetson): selector, re-escaneo y toggle «ocultar video» en la página
  (`web/index.html:378-520`), sobre los mensajes WS
  `camara`/`reescanear_camaras` de la fase (a) — el servidor no cambió.
  Queda WebRTC como optimización futura de latencia (README §Próximo).

---

## Índice de archivos

```
brazo_teleop/
├── config.py            constantes de hardware y seguridad
├── config_ws.py         constantes de red y cámara
├── puerto.py            resuelve el puerto USB por serial
├── preflight.py         chequeo previo de servos (scservo_sdk)
├── brazo.py             envoltorio del SO101Follower (LeRobot)
├── nucleo.py            bucle de control + interfaz FuenteDeComandos  ← el cerebro
├── teclado.py           FuenteTeclado (stdin crudo, por SSH)
├── fuente_ws.py         FuenteWebSocket (buffer thread-safe + watchdog)
├── camara.py            captura de webcam en hilo aislado
├── config_esp32.py      constantes del hub ESP32 (láser)
├── esp32_hub.py         HiloEsp32: serial del ESP32 aislado (láser)
├── v1_monitor.py        app V1: monitor de solo lectura
├── v2_teleop_teclado.py app V2: control por teclado
├── servidor_ws.py       servidor HTTP+WS (control + red + cámara)
├── cliente_prueba.py    cliente de consola de prueba
├── web/index.html       panel de teleoperación (navegador)
├── arrancar.sh          lanzador Jetson: conda + exec (ADR-026)
├── arranque_jetson.py   config/procesos del lanzador (parsers probados)
├── servidor.config.ejemplo   plantilla (servidor.config NO se versiona)
├── cliente_lider/       cliente ligero del LÍDER (Windows del operador; Fase 2)
│   ├── lider_main.py    CLI: líder→WS a 30 Hz, PARO/rearmar, reconexión
│   ├── normalizacion.py fórmula de lerobot v0.4.4 VERBATIM + JSON
│   ├── bus_lider.py     scservo_sdk: torque OFF, EEPROM≟JSON, lectura
│   ├── puerto_lider.py  COM por probe (VID 1a86 + 6/6 pings)
│   ├── red_lider.py     websocket-client: auth, stream objetivo, cierre
│   ├── panel.py         panel del operador: botones+OLED+LEDs (Fase 3)
│   ├── instalar.bat / correr.bat / diagnostico.bat   flujo doble-clic
│   ├── config.ejemplo.txt  plantilla (config.txt local NO se versiona)
│   ├── VALIDACION_PASO5.md  gate de aceptación en hardware de la Fase 2
│   └── teleoperators/so_leader/my_awesome_leader_arm.json  calibración
├── tests/               suites de regresión (sin hardware; ver README)
│   ├── stubs/           dobles: lerobot, cv2, scservo_sdk, stub_serial (ESP32)
│   ├── test_v1.py       19 escenarios · monitor V1
│   ├── test_v2.py       34 casos · núcleo + teclado
│   ├── test_ws.py       16 casos · servidor WS (sockets reales)
│   ├── test_camara.py   15 casos · cámara + MJPEG
│   └── test_esp32.py    22 casos · hub ESP32 (serial simulado)
└── rangos_observados.json   generado por V1 (mín/máx real por articulación)
```
