# BRIEF — Fase 1: Integración del láser (ESP32) con el stack `brazo_teleop`

**Para:** el agente del proyecto (Fable 5 / Claude Code en Windows).
**De:** revisión de arquitectura (Cowork).
**Fecha:** 2026-07-22.
**Estado previo:** Fase 0 del ESP32 **completa y validada en hardware**. El firmware `esp32/hub_salidas/hub_salidas.ino` ya está flasheado y probado (PING→PONG, `LASER 1 ON` enciende el LED, el watchdog lo apaga solo a ~1 s).

---

## 0. Regla de oro del trabajo (aplica a TODO este brief)

Por **cada** cambio de código:

1. **Un commit git** con mensaje claro.
2. **Actualizar los 3 docs** en `brazo_teleop/`: `ARCHITECTURE.md`, `DECISIONS.md` (nuevos ADRs), `CONTEXT.md` (nuevos invariantes + tabla "si tocas X cuidado con Y").
3. **Pruebas constantes**: correr SIEMPRE las suites de regresión existentes (`test_ws`, `test_camara`, V1, V2) + agregar pruebas NUEVAS de lo que se añade. No entregar sin verificar.

Además: **no hay hardware en Windows.** Codificas en Windows → se transfiere por git → se prueba en la Jetson → se itera con los resultados. La revisión de código (Cowork) ocurre antes de que el usuario lo corra en hardware.

**Alcance de esta fase:** el ESP32 sigue controlando un **LED** (todavía NO el láser real; eso es Fase 2). Todo lo que hagas aquí debe funcionar idéntico cuando el LED se cambie por el láser, sin tocar software.

---

## 1. Qué se quiere lograr

Que el operador remoto pueda **encender/apagar el láser (hoy LED) del follower desde el navegador**, con la **misma seguridad que el movimiento del brazo**:

- El láser **NUNCA** queda encendido si el operador deja de estar presente (hombre-muerto / watchdog).
- El láser se **apaga con el PARO de emergencia**.
- El láser se **apaga si el controlador se desconecta** (cierra pestaña, pierde red).
- Si el proceso de la Jetson muere o el cable se cae, el **ESP32 se apaga solo** (su propio watchdog de 1 s).
- Tras cualquier reset, el láser arranca **apagado**.

Principio arquitectónico (ya acordado): **la Jetson DECIDE, el ESP32 ejecuta y reporta.** El botón web (y a futuro el botón físico del líder) son *fuentes de intención*; el núcleo decide el estado final. Así el PARO y el hombre-muerto aplican también al láser, gratis.

---

## 2. El contrato serie (ya fijo — NO cambiarlo)

El firmware ya implementa esto. Es el contrato entre el ESP32 y tu módulo Python:

```
Transporte: USB serie, 115200 8N1, líneas terminadas en '\n' (tolera '\r' y espacios).
Comandos (host → ESP32):
  PING          → PONG
  STATUS        → STATUS LASER1=OFF WATCHDOG=OK        (o LASER1=ON / WATCHDOG=TRIPPED)
  LASER 1 ON    → OK           (enciende salida índice 1)
  LASER 1 OFF   → OK
  STOP          → OK           (apaga TODAS las salidas)
  (inválido)    → ERR <motivo>
Watchdog del ESP32:
  - Sin línea VÁLIDA en 1000 ms  → apaga TODO y latchea "TRIPPED".
  - NO se reenciende solo al reanudar: el host debe re-mandar LASER 1 ON.
  - El latch TRIPPED solo lo limpia un comando de MANDO (ON/OFF/STOP);
    PING y STATUS alimentan el watchdog pero NO limpian el latch.
Arranque/reset: todas las salidas en LOW (apagado) antes de abrir el serial.
Expansión futura: LASER 2, etc. (agregar fila en la tabla del firmware).
```

**Gotcha crítico:** abrir el puerto serie **resetea el ESP32** (pulso DTR). El firmware tarda ~1–2 s en arrancar tras abrir. Tu módulo debe **esperar ~2 s tras `open()` antes del primer comando** (o descartar la basura de arranque y confirmar con un PING→PONG antes de operar).

**Consecuencia del watchdog de 1 s:** para mantener el láser encendido, el host debe **mandar una línea válida a > 1 Hz** (recomendado ~5 Hz). Cada `LASER 1 ON` reenviado sirve de heartbeat. Si el estado deseado es "apagado", basta con mandar `LASER 1 OFF` (o STOP) periódicamente, o dejar que el watchdog del ESP32 lo mantenga apagado.

---

## 3. Dónde encaja en el código actual (con referencias)

El stack ya está diseñado para esto. Repaso de las piezas relevantes:

- **`nucleo.py`**
  - `bucle_control(brazo, fuente, hz, ...)` (línea ~202): único punto de decisión. Ya centraliza el PARO (latcheado en `paro`) y aplica los deltas solo `if not paro`. Ya tiene el precedente de **cambio aditivo** con `mostrar_display: bool = True`.
  - `@dataclass Comando` (línea ~46): `deltas / paro / rearmar / salir / avisos`.
  - `FuenteDeComandos` (línea ~65): interfaz `sondear(estado) -> Comando`.
- **`fuente_ws.py` — `FuenteWebSocket`**
  - Estado de mando bajo `self._lock`, escrito por el hilo de red, leído por el hilo de control a ~15 Hz.
  - Watchdog/hombre-muerto en `sondear()` (línea ~139): calcula `vivo` (hay controlador + heartbeat fresco ≤ `watchdog_s`). **Cuando NO está vivo, vacía `self._activos`** (línea ~168) para que un paquete tardío no reanude movimiento.
  - `pedir_paro()` (línea ~88): además de marcar paro, **vacía `_activos`**.
  - `controlador_desconectado()` (línea ~56): **vacía `_activos`** de inmediato.
  - `set_control()` / `soltar_todo()` / `latido()`: la red marca controles y late.
- **`servidor_ws.py`**
  - `_procesar_mensaje()` (línea ~341): despacho por `type` — `control`, `paro`, `ping`, `rearmar`, `soltar_todo`, `paso`, `camara`, `reescanear_camaras`. **Aquí se agrega el tipo `laser`.**
  - `main()` (línea ~647): arranca la cámara como **hilo daemon aislado** (`HiloCamara`), detecta puerto del brazo, corre `bucle_control` en un hilo `control` (línea ~742) con `mostrar_display=False`.
- **`camara.py` — `HiloCamara(threading.Thread, daemon=True)`** (línea ~128): **el patrón exacto a copiar** para el hilo del ESP32. I/O lenta y falible, totalmente aislada del bucle de control y del bucle de red, con setters/getters bajo lock y `Event` de terminación.

---

## 4. Diseño recomendado (respeta los invariantes existentes)

### 4.1 Un hilo aislado para el serial: `HiloEsp32` (nuevo, en `esp32_hub.py`)

Modelado sobre `HiloCamara`: `threading.Thread`, `daemon=True`, dueño exclusivo del puerto serie. **El I/O serie NUNCA debe correr dentro de `bucle_control`** (un `write` lento colgaría el lazo de 15 Hz y dispararía watchdogs).

Responsabilidades del hilo:

1. Resolver y abrir `/dev/ttyUSB*` (ver §5), **esperar ~2 s** (reset por DTR), confirmar con `PING→PONG`.
2. Bucle a ~5 Hz: leer el **estado deseado del láser** (un `bool` thread-safe que le fija el núcleo) y enviar `LASER 1 ON` u `OFF` (esto **es** el heartbeat). Leer respuestas (`OK`/`STATUS`/`ERR`/`PONG`) para telemetría.
3. Ante error de serie: cerrar, backoff, reintentar reconectar. **Mientras esté desconectado NO comanda nada → el watchdog del propio ESP32 apaga el láser.** Es fail-safe por diseño.
4. `detener()` (Event): al apagar, mandar `STOP`, cerrar puerto.

API sugerida (thread-safe, bajo lock, no bloqueante para quien llama):
```python
hub.set_laser(encendido: bool)      # lo llama bucle_control
hub.estado() -> (conectado, laser_confirmado, watchdog_esp32)  # telemetría → navegador
hub.detener()
```

### 4.2 Intención del láser en `FuenteWebSocket` (hereda seguridad de `_activos`)

Agregar `self._laser_pedido = False`. **Fijarlo y limpiarlo en EXACTAMENTE los mismos lugares que `_activos`:**

- Nuevo setter `set_laser_pedido(bool)` (desde el mensaje web), que además hace `self._ultimo_mensaje = time.monotonic()`.
- En `pedir_paro()`: `self._laser_pedido = False`.
- En `controlador_desconectado()`: `self._laser_pedido = False`.
- En `soltar_todo()`: `self._laser_pedido = False` (la página ya manda `soltar_todo` en blur/ocultar/cerrar).
- En `sondear()`, cuando **NO** está `vivo`: `self._laser_pedido = False` (mismo bloque donde se vacía `_activos`).

Así el láser **hereda hombre-muerto, desconexión y "soltar en blur"** sin lógica nueva. En `sondear()`, cuando SÍ está `vivo`, poner `cmd.laser = self._laser_pedido`.

### 4.3 El núcleo AND-ea con el PARO (único punto de decisión)

Cambio **aditivo** en `nucleo.py` (mismo estilo que `mostrar_display`):

- `@dataclass Comando`: agregar `laser: bool = False`.
- `bucle_control(..., hub=None)`: parámetro nuevo opcional. Los llamadores existentes (V1, V2, teclado, tests) **no pasan `hub`** → comportamiento idéntico, el láser simplemente no existe para ellos (cambio no-rompedor).
- Dentro del tick, tras resolver el paro:
  ```python
  if hub is not None:
      laser_final = bool(cmd.laser) and not paro
      hub.set_laser(laser_final)
  ```
- Al **entrar en paro** y al **salir** (`cmd.salir`): forzar `hub.set_laser(False)` explícitamente.

Con esto, el estado final del láser = `intención_web AND controlador_vivo AND (not PARO)`, decidido en el mismo lugar y con las mismas garantías que el movimiento.

### 4.4 Cableado en `servidor_ws.py` y `main()`

- En `_procesar_mensaje()`: nuevo `elif tipo == "laser":` que valida `datos.get("encendido")` es **booleano JSON estricto** (como se valida `active` en `control`, línea ~382) y llama `fuente.set_laser_pedido(...)`. Solo el **controlador** (no espectadores) puede encender; el bloque `if rol != "controlador"` ya lo cubre.
- En `main()`: crear `hub = HiloEsp32(...)` con el patrón de la cámara (arranque tolerante a fallo: si el ESP32 no está, **el control sigue**, solo se deshabilita el láser). Pasar `hub` a `bucle_control(brazo, fuente, hz=args.hz, mostrar_display=False, hub=hub)` (línea ~744). Flag CLI `--sin-esp32` análogo a `--sin-camara`.
- Publicar la telemetría del hub (conectado / láser confirmado / watchdog) en el estado que ya se difunde al navegador (`publicar_estado`, línea ~526), para que la UI muestre si el láser está realmente encendido según el ESP32.

### 4.5 UI en `web/index.html`

- Botón **mantener-presionado** (hold-to-fire): `pointerdown` → `{type:"laser", encendido:true}`; `pointerup`/`pointerleave`/blur → `encendido:false`. Es lo consistente con los botones de movimiento y con la regla "soltar todo en blur". *(Alternativa: toggle con auto-apagado por hombre-muerto; recomiendo hold-to-fire por seguridad. Confírmalo con el usuario si prefiere toggle.)*
- Indicador visual del estado **real** del láser (según la telemetría del ESP32, no según el botón): verde=encendido-confirmado, gris=apagado, ámbar=ESP32 desconectado.
- El PARO rojo existente ya debe reflejar que el láser también se apagó.

---

## 5. Resolución del puerto del ESP32 (`/dev/ttyUSB*`)

En la Jetson el ESP32 aparece como **`/dev/ttyUSB*`**, distinto de los **`/dev/ttyACM*`** del brazo (no hay colisión de familia, pero sí puede haber varios `ttyUSB`).

- Preferir resolver por **`/dev/serial/by-id/`** (como el brazo resuelve por `SERIAL_PLACA_FOLLOWER`). El chip es un **CP2102 de Silicon Labs**; el by-id se verá tipo `usb-Silicon_Labs_CP2102_USB_to_UART_Bridge_Controller-if00-port0`.
- **Ojo:** muchos CP2102 traen el mismo serial de fábrica (`0001`) → el by-id puede no ser único si hubiera dos. Fallback robusto: **probar cada `ttyUSB` candidato con `PING` y quedarse con el que responda `PONG`** (identificación por protocolo). Esto además evita hablarle por error a otro dispositivo USB-serie.
- Config nueva (en `config.py` o un `config_esp32.py`): patrón by-id, baudios (115200), Hz de heartbeat (5), índice de salida del láser (1), timeouts y backoff de reconexión, espera post-open (2 s).

---

## 6. Plan de pruebas (obligatorio)

**Regresión (deben seguir pasando sin cambios):** `test_ws`, `test_camara`, suites V1/V2. Como el cambio es aditivo (`hub=None`, `Comando.laser` con default), no deberían romperse; verificarlo es parte del entregable.

**Nuevas — unitarias (sin hardware, corren en Windows/CI):**
- `FuenteWebSocket`: `set_laser_pedido(True)` + heartbeat fresco → `sondear().laser == True`; watchdog vencido → `laser == False` y `_laser_pedido` limpiado; `pedir_paro()` → limpiado; `controlador_desconectado()` → limpiado; `soltar_todo()` → limpiado.
- `bucle_control` con un **hub falso** (mock en memoria): con `cmd.laser=True` y sin paro → `hub.set_laser(True)`; en PARO → `hub.set_laser(False)`; en `salir` → `set_laser(False)`.
- `HiloEsp32` con un **serial simulado** (p. ej. `serial.serial_for_url("loop://")` o un doble de prueba): envía heartbeat a la frecuencia esperada; parsea `OK`/`STATUS`/`ERR`; reconecta tras error; manda `STOP` al detener; respeta la espera post-open.

**Nuevas — integración en hardware (Jetson + ESP32 + LED):**
1. Botón web ON → LED enciende; soltar → LED apaga.
2. Mantener ON y **cerrar la pestaña** → LED apaga (desconexión).
3. Mantener ON y **cortar la red del operador** → LED apaga en ≤ watchdog (hombre-muerto).
4. Con LED ON, pulsar **PARO** → LED apaga en el mismo tick; el brazo también frena.
5. Con LED ON, **desconectar el USB del ESP32** → LED apaga por el watchdog propio del ESP32 (~1 s).
6. Con LED ON, **matar el proceso de la Jetson** → LED apaga (ESP32 sin heartbeat).
7. Arrancar el servidor con el ESP32 desconectado → el **control del brazo funciona igual**, láser deshabilitado; conectar en caliente → reconecta.

---

## 7. Docs a actualizar (los 3, en el mismo commit)

- **`ARCHITECTURE.md`**: nueva capa "Hub de salidas ESP32" con diagrama (el `HiloEsp32` aislado, el flujo intención→núcleo→hub→serie→ESP32), refs archivo:línea.
- **`DECISIONS.md`**: nuevos ADRs — (a) por qué un ESP32 como hub y no un GPIO directo de la Jetson; (b) por qué el láser viaja por `bucle_control` con `hub` inyectado (único punto de decisión) y no por un camino paralelo; (c) por qué serial en hilo aislado; (d) por qué la intención del láser se limpia en los mismos lugares que `_activos`; (e) hold-to-fire vs toggle; (f) doble watchdog (host + ESP32).
- **`CONTEXT.md`**: nuevos invariantes — láser APAGADO por defecto/reset; láser OFF en paro/hombre-muerto/desconexión; el ESP32 tiene su propio watchdog de 1 s (última línea de defensa); `/dev/ttyUSB*` (ESP32) ≠ `/dev/ttyACM*` (brazo); abrir el serial resetea el ESP32 → esperar; heartbeat > 1 Hz para mantener encendido. Agregar filas a la tabla "si tocas X cuidado con Y" (p. ej. "si cambias el bucle de control → recuerda forzar láser off en paro/salir"; "si tocas el firmware/protocolo → es el contrato, cámbialo en ambos lados").

---

## 8. Resumen de archivos que tocarás

| Archivo | Cambio |
|---|---|
| `esp32_hub.py` (**nuevo**) | `HiloEsp32` (daemon), resolución de puerto, protocolo, heartbeat, reconexión |
| `config.py` / `config_esp32.py` | parámetros del ESP32 (puerto by-id, baudios, Hz heartbeat, índice láser, timeouts) |
| `nucleo.py` | `Comando.laser`; `bucle_control(..., hub=None)`; AND con paro; off en paro/salir |
| `fuente_ws.py` | `_laser_pedido`; `set_laser_pedido()`; limpiar en paro/desconexión/soltar_todo/no-vivo; `cmd.laser` en `sondear` |
| `servidor_ws.py` | `elif tipo == "laser"`; crear/pasar `hub` en `main()`; `--sin-esp32`; telemetría en `publicar_estado` |
| `web/index.html` | botón láser hold-to-fire + indicador de estado real |
| `test_*` (nuevos) | unitarias fuente/núcleo/hub + guion de integración en hardware |
| `ARCHITECTURE.md` / `DECISIONS.md` / `CONTEXT.md` | según §7 |

---

## 9. Orden sugerido de trabajo (un commit por paso, con pruebas)

1. `esp32_hub.py` + config + tests con serial simulado (sin tocar el resto). Commit.
2. `Comando.laser` + `bucle_control(hub=...)` + tests con hub falso. Commit.
3. `FuenteWebSocket` intención de láser + tests. Commit.
4. `servidor_ws.py`: tipo `laser`, wiring de `hub`, `--sin-esp32`, telemetría. Commit.
5. `web/index.html`: botón + indicador. Commit.
6. Integración en hardware (Jetson + ESP32 + LED): correr los 7 casos de §6. Commit con los resultados anotados.
7. Actualizar los 3 docs (o hacerlo en cada commit; al final verificar que quedaron fieles). Commit.

**Recordatorio de despliegue Windows→Jetson:** `scp -r brazo_teleop jetson@100.80.150.79:~/` **desde PowerShell** (no desde la sesión SSH); en la Jetson `rm -rf ~/brazo_teleop` antes por los archivos read-only de `.git`. O mejor: `git pull` en la Jetson si ya tiene el remoto.
