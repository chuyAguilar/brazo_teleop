#!/usr/bin/env python
"""Cliente de prueba mínimo para el servidor WS del brazo (fase a).

Se conecta, se autentica, manda heartbeat automático y acepta comandos por
consola. Incluye los DOS comandos que validan el watchdog:
  - `congelar`: deja de mandar heartbeat SIN cerrar el socket -> el servidor
    debe congelar el brazo al vencer el watchdog (~500 ms).
  - `matar`: mata el proceso de golpe (sin cierre limpio del WS) -> el
    servidor debe soltar los controles al detectar el cierre.

Uso (desde el propio laptop u otra máquina del tailnet):
    python cliente_prueba.py --token 'el-token'
    python cliente_prueba.py --url ws://100.72.226.69:8765/ws --token 'el-token'
    (o export BRAZO_TOKEN=... y omitir --token)

Comandos:
  m <motor|1-6> <+|->   mantener un control activo (p. ej. `m 3 +`, `m gripper -`)
  s                     soltar todos los controles
  mover <motor|1-6> <+|-> <segundos>   mantener N segundos y soltar
  paro | rearmar        paro de emergencia / rearme
  paso <valor>          fijar el paso (0.25 a 2.0)
  congelar | latir      pausar/reanudar el heartbeat (prueba del watchdog)
  matar                 salir de golpe sin cerrar el WS (prueba del watchdog)
  salir                 cerrar limpio
"""

import argparse
import asyncio
import json
import os
import sys
import threading

try:
    import aiohttp
except ImportError:
    print("ERROR: falta aiohttp:  pip install aiohttp")
    sys.exit(1)

from config import MOTORES
from config_ws import ENV_TOKEN, HEARTBEAT_MS, PUERTO_POR_DEFECTO

# Etiquetas ÚNICAS por motor para la línea [estado] (truncar los nombres
# produciría dos "shoul" y dos "wrist", inservible para validar).
ETIQUETAS = {
    "shoulder_pan": "1:pan",
    "shoulder_lift": "2:lift",
    "elbow_flex": "3:codo",
    "wrist_flex": "4:m.flex",
    "wrist_roll": "5:m.roll",
    "gripper": "6:garra",
}


def a_float(texto: str) -> float | None:
    """float() tolerante a coma decimal; None si no es número (un typo NO
    debe tumbar la sesión de control)."""
    try:
        return float(texto.replace(",", "."))
    except ValueError:
        return None


def resolver_motor(texto: str) -> str | None:
    if texto in MOTORES:
        return texto
    if texto.isdigit() and 1 <= int(texto) <= len(MOTORES):
        return MOTORES[int(texto) - 1]
    return None


def hilo_stdin(loop: asyncio.AbstractEventLoop, cola: asyncio.Queue):
    """Lee comandos de consola en un hilo y los pasa al loop asyncio."""
    while True:
        try:
            linea = input()
        except (EOFError, KeyboardInterrupt):
            linea = "salir"
        loop.call_soon_threadsafe(cola.put_nowait, linea.strip())
        if linea.strip() == "salir":
            return


async def latido(ws, estado):
    while True:
        await asyncio.sleep(HEARTBEAT_MS / 1000.0)
        if estado["latiendo"] and not ws.closed:
            try:
                await ws.send_json({"type": "ping"})
            except Exception:
                return


async def recibir(ws):
    ultimo_estado = 0.0
    async for msg in ws:
        if msg.type != aiohttp.WSMsgType.TEXT:
            break
        try:
            datos = json.loads(msg.data)
        except ValueError:
            continue
        tipo = datos.get("type")
        if tipo == "estado":
            # No inundar la consola: una línea por segundo
            ahora = asyncio.get_event_loop().time()
            if ahora - ultimo_estado >= 1.0:
                ultimo_estado = ahora
                pos = datos.get("posiciones", {})
                linea = "  ".join(f"{ETIQUETAS.get(m, m)}={v:7.2f}"
                                  for m, v in pos.items())
                extra = " ⛔PARO" if datos.get("paro") else ""
                print(f"[estado] {linea}{extra}")
        elif tipo == "bienvenida":
            print(f"[servidor] rol: {datos.get('rol')} | watchdog: "
                  f"{datos.get('watchdog_ms')} ms | motores: {datos.get('motores')}")
            if datos.get("rol") != "controlador":
                print("[servidor] OJO: eres ESPECTADOR (otro cliente controla).")
        else:
            print(f"[servidor] {datos}")
    print("[conexión cerrada por el servidor]")


async def soltar_tras(ws, motor, direccion, segundos):
    """Liberación diferida de `mover`, como tarea aparte: el bucle de
    comandos sigue leyendo y un `paro` tecleado sale DE INMEDIATO."""
    await asyncio.sleep(segundos)
    if not ws.closed:
        try:
            await ws.send_json({"type": "control", "motor": motor,
                                "dir": direccion, "active": False})
            print(f"[control] {motor} soltado")
        except Exception:
            pass


async def procesar_comandos(ws, cola, estado):
    print("Comandos: m <motor> <+|->, s, mover <motor> <+|-> <seg>, paro, rearmar,")
    print("          paso <v>, congelar, latir, matar, salir")
    print("(Ctrl+C también detiene el brazo: al cerrarse el WS el servidor congela)")
    while True:
        linea = await cola.get()
        if not linea:
            continue
        partes = linea.split()
        orden = partes[0].lower()
        try:
            if orden == "salir":
                await ws.close()
                return
            elif orden == "matar":
                print("[matar] saliendo SIN cerrar el WS (el servidor debe congelar)")
                os._exit(1)
            elif orden == "congelar":
                estado["latiendo"] = False
                print("[watchdog] heartbeat PAUSADO con el socket abierto: el brazo")
                print("           debe congelarse en <1 s. OJO: al saltar el watchdog")
                print("           los controles quedan SUELTOS por seguridad; `latir`")
                print("           reanuda el heartbeat y luego re-emite `m ...` para")
                print("           volver a mover.")
            elif orden == "latir":
                estado["latiendo"] = True
                print("[watchdog] heartbeat reanudado (re-emite `m ...` para mover).")
            elif orden == "paro":
                await ws.send_json({"type": "paro"})
            elif orden == "rearmar":
                await ws.send_json({"type": "rearmar"})
            elif orden == "paso" and len(partes) == 2:
                valor = a_float(partes[1])
                if valor is None:
                    print("uso: paso <número>  (p. ej. paso 0.5)")
                    continue
                await ws.send_json({"type": "paso", "valor": valor})
            elif orden == "s":
                await ws.send_json({"type": "soltar_todo"})
            elif orden == "m" and len(partes) == 3:
                motor = resolver_motor(partes[1])
                direccion = {"+": 1, "-": -1}.get(partes[2])
                if motor is None or direccion is None:
                    print(f"uso: m <motor|1-6> <+|->  (motores: {MOTORES})")
                    continue
                await ws.send_json({"type": "control", "motor": motor,
                                    "dir": direccion, "active": True})
                print(f"[control] {motor} {partes[2]} ACTIVO (usa `s` para soltar)")
            elif orden == "mover" and len(partes) == 4:
                motor = resolver_motor(partes[1])
                direccion = {"+": 1, "-": -1}.get(partes[2])
                segundos = a_float(partes[3])
                if (motor is None or direccion is None or segundos is None
                        or not 0 < segundos <= 10):
                    print("uso: mover <motor|1-6> <+|-> <segundos 0-10>")
                    continue
                await ws.send_json({"type": "control", "motor": motor,
                                    "dir": direccion, "active": True})
                print(f"[control] {motor} durante {segundos}s "
                      "(`paro` sigue disponible y es inmediato)")
                asyncio.create_task(soltar_tras(ws, motor, direccion, segundos))
            else:
                print("comando no reconocido (ver lista arriba)")
        except Exception as e:
            print(f"error enviando: {type(e).__name__}: {e}")
            return


async def principal(url: str, token: str) -> int:
    async with aiohttp.ClientSession() as sesion:
        try:
            ws = await sesion.ws_connect(url, heartbeat=None)
        except Exception as e:
            print(f"No se pudo conectar a {url}: {type(e).__name__}: {e}")
            return 1
        await ws.send_json({"type": "auth", "token": token})

        estado = {"latiendo": True}
        cola: asyncio.Queue = asyncio.Queue()
        loop = asyncio.get_event_loop()
        threading.Thread(target=hilo_stdin, args=(loop, cola), daemon=True).start()

        tareas = [
            asyncio.create_task(latido(ws, estado)),
            asyncio.create_task(recibir(ws)),
            asyncio.create_task(procesar_comandos(ws, cola, estado)),
        ]
        try:
            await asyncio.wait(tareas, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for t in tareas:
                t.cancel()
            if not ws.closed:
                await ws.close()
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Cliente de prueba del servidor WS.")
    p.add_argument("--url", default=f"ws://127.0.0.1:{PUERTO_POR_DEFECTO}/ws")
    p.add_argument("--token", default=os.environ.get(ENV_TOKEN, ""))
    args = p.parse_args()
    if not args.token:
        print(f"Falta el token: --token '...' o export {ENV_TOKEN}=...")
        return 1
    try:
        return asyncio.run(principal(args.url, args.token))
    except KeyboardInterrupt:
        print("\n[cliente] Ctrl+C: cerrando")
        return 0


if __name__ == "__main__":
    sys.exit(main())
