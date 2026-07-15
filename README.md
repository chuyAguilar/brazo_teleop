# brazo_teleop — Control del brazo SO-ARM101 (follower) con LeRobot

Control local del brazo follower, en dos versiones incrementales:

- **V1 (esta entrega): monitor de solo lectura.** Imprime las 6 posiciones y descubre el rango real de cada articulación. No mueve nada.
- **V2 (tras validar V1): control por teclado**, con límites, paro de emergencia y el bucle de control desacoplado de la fuente de órdenes (preparado para crecer a WebSocket/navegador).

## ⚠️ SEGURIDAD — leer antes de conectar nada

1. **Voltaje: follower → 12V, leader → 5V. NUNCA cruzarlos.** 12V en un servo de 7.4V dispara la alarma de sobrevoltaje (err bit0, LED parpadeando). Etiqueta los eliminadores.
2. **NUNCA conectes o desconectes un servo o la placa con la corriente puesta** (hot-plug): puede quemar la placa controladora (ya ocurrió, incidente 2026-06-22).
3. El `err` de los servos se verifica **al arrancar** (preflight): si algún servo reporta `err != 0`, el programa avisa y **no continúa**. Durante el monitoreo se vigilan **voltaje y temperatura** por el bus (si la instalación lo permite; el programa avisa si no) — no es un re-chequeo completo de `err`.
4. En V1 el programa intenta **apagar el torque** para que muevas el brazo a mano. Antes de cortarlo (y antes de desconectar si el torque sigue activo) **se detiene y pide Enter**: sostén el brazo en ese momento, porque sin torque cae por gravedad.

## Requisitos

- Laptop Linux con el entorno ya instalado (ver `Guia_Instalacion_LeRobot_SO-ARM.md`): conda env `lerobot` (LeRobot 0.4.4, fork Seeed), usuario en grupo `dialout`.
- Brazo follower conectado por USB (placa con serial `5AAF219006`) y alimentado a **12V**.
- La calibración existente con id `my_awesome_follower_arm` (no se recalibra: `connect(calibrate=False)`).

## Copiar a la laptop (desde la PC Windows)

Desde PowerShell, en la carpeta que contiene `brazo_teleop`:

```powershell
cd "C:\Users\aguil\Claude\Projects\Brazos robot"
scp -r brazo_teleop chuy@100.72.226.69:~/
```

Para actualizar tras cada iteración basta repetir el mismo comando (sobrescribe los archivos; también copia la carpeta `.git`, inofensiva). **Ojo:** `scp` no borra en el Linux archivos que se hayan eliminado o renombrado en Windows — si una iteración elimina/renombra archivos se avisará, y bastará borrar `~/brazo_teleop` en el Linux y volver a copiar.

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

## V2 — Control por teclado (pendiente de validar V1)

Esquema aprobado (fila superior = `+`, fila del medio = `−`):

| Articulación | + | − |
|---|---|---|
| 1 shoulder_pan (base) | `Q` | `A` |
| 2 shoulder_lift (hombro) | `W` | `S` |
| 3 elbow_flex (codo) | `E` | `D` |
| 4 wrist_flex (muñeca) | `R` | `F` |
| 5 wrist_roll (giro) | `T` | `G` |
| 6 gripper (garra) | `Y` abre | `H` cierra |

`ESPACIO` = **paro de emergencia** (torque off, deja de enviar) · `X` = rearmar · `ESC`/`Ctrl+C` = salir limpio · `1`/`2` = bajar/subir tamaño de paso.

## Estructura

| Archivo | Rol |
|---|---|
| `config.py` | Constantes del hardware y de seguridad (serial, id de calibración, límites) |
| `puerto.py` | Resuelve el puerto por serial en `/dev/serial/by-id/` |
| `preflight.py` | Chequeo previo de servos (err/voltaje/temp) con `scservo_sdk` |
| `brazo.py` | Envoltorio del `SO101Follower` (conectar, leer, torque off, desconectar) |
| `v1_monitor.py` | V1: monitor de solo lectura |
| `rangos_observados.json` | Generado por V1 al salir: mín/máx real por articulación |
