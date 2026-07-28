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

## Instalación (una vez)

Con Python 3.10+ instalado (el instalador automático llega en el paso 4):

```bat
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
```

## Uso

Conecta el líder (5V + USB) y ejecuta — mismo código local y remoto, solo
cambia la URL:

```bat
:: LAN / Tailscale (validación local)
.venv\Scripts\python lider_main.py --url ws://100.80.150.79:8765/ws --token EL_TOKEN

:: Túnel Cloudflare (remoto) — igual, con wss://
.venv\Scripts\python lider_main.py --url wss://xxxx.trycloudflare.com/ws --token EL_TOKEN
```

El token puede ir en la variable de entorno `BRAZO_TOKEN` en vez de
`--token`. El video se ve aparte, en el navegador (entra como espectador).

| Tecla | Acción |
|---|---|
| `ESPACIO` | ⛔ PARO de emergencia (corta el torque del follower y apaga el láser) |
| `X` | Rearmar tras un paro |
| `ESC` / `Ctrl+C` | Salir limpio (el follower queda congelado por el watchdog) |

Opciones útiles: `--hz 30` (frecuencia del stream), `--puerto COM7`
(saltarse la autodetección), `--solo-leer` (imprime la pose normalizada sin
conectarse — para comparar contra lerobot en la Jetson), `--calibracion
ruta.json`.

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
