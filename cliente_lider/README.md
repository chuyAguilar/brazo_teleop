# Cliente ligero del brazo LÍDER (Fase 2)

Corre en la **máquina del operador remoto** (Windows). Lee el brazo líder
por USB y transmite su pose al servidor de la Jetson, que mueve el follower
con toda la seguridad del núcleo. **Sin lerobot, sin torch**: tres
dependencias puras-Python.

## ⚠️ Seguridad antes de nada

- **El líder va a 5V** (placa "Servo Driver Board for LeRobot", SKU
  100011625). El de 12V es del follower. **NUNCA cruzar los eliminadores**
  (así se quemó una placa).
- El líder opera **sin torque**: se mueve con la mano y, si lo sueltas,
  **cae por gravedad** — bájalo con la mano, no lo dejes caer. El follower
  perseguirá cualquier caída de forma acotada (límite de velocidad del
  servidor), pero mejor no provocarla.
- **PARO**: tecla `ESPACIO` en esta consola; también sirve el botón del
  navegador (espectador de video) — cualquiera puede parar.

## Instalación y uso: TRES dobles clics

Requisito único: **Python 3.10+** de [python.org](https://www.python.org/downloads/)
(marca **"Add python.exe to PATH"** al instalarlo).

1. **`instalar.bat`** (una sola vez): verifica Python, crea el venv local
   `.venv` e instala las 3 dependencias — segundos, nada que compilar. Al
   final abre `config.txt` para que pongas la **URL** y el **token**.
2. Edita **`config.txt`** (se crea desde `config.ejemplo.txt`; vive solo en
   tu máquina, **fuera de git** — el token jamás va en el código):

   ```
   url=ws://100.80.150.79:8765/ws      ← LAN/Tailscale, o wss://...trycloudflare.com/ws
   token=EL_TOKEN_DEL_SERVIDOR
   hz=30
   ```

3. **`correr.bat`**: conecta el líder (5V + USB), doble clic, y a operar.
   Mismo código local y remoto — solo cambia la `url` del config.

Extra: **`diagnostico.bat`** = modo `--solo-leer` (detecta el COM y muestra
la pose normalizada SIN conectarse a ningún servidor) — es la herramienta
del cross-check del paso 5 ([VALIDACION_PASO5.md](VALIDACION_PASO5.md)).
Los `.bat` aceptan argumentos extra que van directo al cliente
(p. ej. `correr.bat --hz 20`); la línea de comandos manual de siempre
también funciona: `.venv\Scripts\python lider_main.py --url ... --token ...`.
El video se ve aparte, en el navegador (entra como espectador).

| Tecla | Acción |
|---|---|
| `ESPACIO` | ⛔ PARO de emergencia (corta el torque del follower y apaga el láser) |
| `X` | Rearmar tras un paro |
| `ESC` / `Ctrl+C` | Salir limpio (el follower queda congelado por el watchdog) |

Opciones útiles: `--hz 30` (frecuencia del stream), `--puerto COM7`
(saltarse la autodetección), `--solo-leer` (imprime la pose normalizada sin
conectarse — para comparar contra lerobot en la Jetson), `--calibracion
ruta.json`.

## Panel físico (opcional): botones LÁSER/PARO + OLED + LEDs

Si tienes el panel (ESP32), enchúfalo por USB y el cliente lo encuentra
solo (probe: responde `PONG PANEL`). En `config.txt`: `panel=COM9` fuerza
el puerto, `panel=no` lo desactiva. **Sin panel todo funciona igual**
(`ESPACIO` = PARO por teclado).

- **Botón PARO**: igual que `ESPACIO` y el botón web — corta el torque del
  follower y apaga el láser. Funciona aunque un flanco se pierda (el
  estado periódico del panel lo reconcilia).
- **Botón LÁSER**: mantener = encendido, soltar = apagado (como el botón
  web). Si el panel se desconecta o calla, el láser se suelta solo.
- **OLED**: L0 conexión (`CONECTADO`/`CONECTANDO...`/`SIN SERVIDOR`), L1
  láser/paro REALES del servidor, L2 salud del stream, L3 último mensaje.
  Si la OLED dice `SIN ENLACE` es que el CLIENTE murió (no el servidor).
- **LEDs**: LÁSER = encendido confirmado por el follower; PARO = paro
  latcheado (se apaga al rearmar).

## Cómo encuentra el puerto

La placa del líder (chip WCH) **cambia de número de serie en cada replug**,
así que no se identifica por serial: el cliente enumera los COM (acota por
VID 0x1A86), abre cada candidato a 1 Mbaud y hace **ping a los 6 servos** —
se queda con el puerto donde responden los 6. Si fuerzas `--puerto`, se
valida igual.

## La calibración viaja con el cliente

`teleoperators/so_leader/my_awesome_leader_arm.json` es la calibración del
líder hecha UNA vez con lerobot. El cliente reimplementa la normalización
de lerobot **exactamente** (fórmula copiada de la v0.4.4) y al arrancar
**verifica que la EEPROM de cada servo coincide con el JSON** — si el líder
se recalibra, hay que copiar aquí el JSON nuevo (el cliente aborta con un
mensaje claro si no coinciden).
