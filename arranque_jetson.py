#!/usr/bin/env python
"""Lanzador plug-and-play del servidor en la Jetson (espejo de correr.bat).

PLOMERÍA, no control: este módulo solo lee `servidor.config`, chequea
dependencias, arma la línea de comandos y gestiona procesos/señales. La
lógica de control (torque, watchdog, paro, láser) vive intacta en
servidor_ws.py y abajo.

DISEÑO DE SEÑALES (lo crítico — el apagado seguro del brazo):
- arrancar.sh hace `exec` a este script, y en modo LOCAL este script hace
  `os.execv` al servidor: la cadena de exec deja UN solo proceso en
  primer plano. Ctrl+C le llega DIRECTO a servidor_ws.py, que corre su
  ceremonia completa (join del control, STOP al ESP32, aviso, torque off).
  No hay reenvío de señales que pueda fallar: no hay a quién reenviar.
- En modo TÚNEL hay dos hijos (servidor + cloudflared) en el MISMO grupo
  de procesos: el Ctrl+C de la terminal les llega a los dos a la vez, por
  el kernel, sin intervención nuestra. Este lanzador entonces solo ESPERA:
  JAMÁS mata al servidor (ni con SIGKILL ni con terminate) — machacar
  Ctrl+C aquí no interrumpe la ceremonia, porque el que la corre es el
  servidor y este lanzador se traga los KeyboardInterrupt extra.
- kill -TERM al lanzador (systemd, kill a secas) se reenvía como TERM al
  servidor (aiohttp lo trata igual de graceful que SIGINT) y se sigue
  esperando. cloudflared sí se puede terminar/matar sin miedo: no tiene
  hardware detrás.

El parseo (config y URL del túnel) está en funciones puras: se prueban en
tests/test_arranque.py sin Jetson.
"""

import os
import re
import sys
import time

AQUI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, AQUI)

from config_ws import (
    PUERTO_POR_DEFECTO,
    TOKEN_MIN_CARACTERES,
    WATCHDOG_MS_MAX,
    WATCHDOG_MS_MIN,
)

RUTA_CONFIG_DEFECTO = os.path.join(AQUI, "servidor.config")
RUTA_LOG_TUNEL = os.path.join(AQUI, "tunel.log")
CLOUDFLARED_DEFECTO = os.path.expanduser("~/cloudflared")
ESPERA_URL_TUNEL_S = 30.0

_CLAVES = {"token", "modo", "host", "sin_esp32", "watchdog_ms"}
_SI = {"si", "sí", "s", "true", "1"}
_NO = {"no", "n", "false", "0"}


# ---------------------------------------------------------------------------
# Parseo (funciones PURAS: tests/test_arranque.py)
# ---------------------------------------------------------------------------

def parsear_config(texto: str, origen: str = "servidor.config"):
    """Texto de servidor.config -> (cfg, avisos). Lanza ValueError con
    mensaje accionable si algo impide arrancar con seguridad.

    cfg: {token, modo: 'local'|'tunel', host: str|None,
          sin_esp32: bool, watchdog_ms: int|None}
    """
    crudo = {}
    avisos = []
    for n, linea in enumerate(texto.splitlines(), start=1):
        linea = linea.strip()
        if not linea or linea.startswith("#"):
            continue
        if "=" not in linea:
            raise ValueError(f"{origen}:{n}: se esperaba clave=valor: {linea!r}")
        clave, _, valor = linea.partition("=")
        clave = clave.strip().lower()
        valor = valor.strip()
        if clave not in _CLAVES:
            avisos.append(f"{origen}:{n}: clave desconocida {clave!r} — se ignora")
            continue
        if valor:
            crudo[clave] = valor

    token = crudo.get("token", "")
    if not token or token == "CAMBIA-ESTE-TOKEN":
        raise ValueError(
            f"{origen}: falta el token. Edita el archivo y pon "
            "token=<un-token-largo-y-unico> (es el BRAZO_TOKEN).")
    if len(token) < TOKEN_MIN_CARACTERES:
        raise ValueError(
            f"{origen}: el token es demasiado corto "
            f"(mínimo {TOKEN_MIN_CARACTERES} caracteres).")

    modo = crudo.get("modo", "local").lower()
    if modo not in ("local", "tunel"):
        raise ValueError(
            f"{origen}: modo={crudo.get('modo')!r} inválido — usa "
            "modo=local (IP Tailscale/LAN) o modo=tunel (Cloudflare).")

    host = crudo.get("host")
    if modo == "local" and not host:
        raise ValueError(
            f"{origen}: modo=local necesita host=<IP de la Jetson> "
            "(la IP Tailscale, p. ej. 100.80.150.79).")
    if modo == "tunel":
        if host:
            avisos.append(f"{origen}: host= se ignora en modo=tunel "
                          "(el servidor escucha en localhost)")
        host = None

    sin_crudo = crudo.get("sin_esp32", "no").lower()
    if sin_crudo in _SI:
        sin_esp32 = True
    elif sin_crudo in _NO:
        sin_esp32 = False
    else:
        raise ValueError(
            f"{origen}: sin_esp32={crudo.get('sin_esp32')!r} inválido — usa si o no.")

    watchdog_ms = None
    if "watchdog_ms" in crudo:
        try:
            watchdog_ms = int(crudo["watchdog_ms"])
        except ValueError:
            raise ValueError(
                f"{origen}: watchdog_ms={crudo['watchdog_ms']!r} no es un entero.")
        if not (WATCHDOG_MS_MIN <= watchdog_ms <= WATCHDOG_MS_MAX):
            raise ValueError(
                f"{origen}: watchdog_ms debe estar entre {WATCHDOG_MS_MIN} y "
                f"{WATCHDOG_MS_MAX} (recibido {watchdog_ms}).")

    return ({"token": token, "modo": modo, "host": host,
             "sin_esp32": sin_esp32, "watchdog_ms": watchdog_ms}, avisos)


def cargar_config(ruta: str):
    """Lee y parsea servidor.config (tolera el BOM de editores)."""
    if not os.path.exists(ruta):
        raise ValueError(
            f"no existe {ruta}. Créalo copiando el ejemplo:\n"
            f"    cp {ruta}.ejemplo {ruta}\n"
            "y edítalo (token y modo).")
    with open(ruta, encoding="utf-8-sig") as f:
        return parsear_config(f.read(), origen=os.path.basename(ruta))


def construir_argv_servidor(cfg: dict, python: str = None) -> list:
    """argv del servidor. El TOKEN JAMÁS viaja aquí (va por BRAZO_TOKEN en
    el entorno): un argv aparece en `ps` para cualquier usuario del sistema."""
    argv = [python or sys.executable, os.path.join(AQUI, "servidor_ws.py")]
    if cfg["modo"] == "local":
        argv += ["--host", cfg["host"]]
    # modo tunel: sin --host -> el default seguro del servidor (127.0.0.1)
    if cfg["sin_esp32"]:
        argv += ["--sin-esp32"]
    if cfg["watchdog_ms"] is not None:
        argv += ["--watchdog-ms", str(cfg["watchdog_ms"])]
    return argv


_RE_URL_TUNEL = re.compile(r"https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com")


def extraer_url_tunel(texto: str):
    """Primera URL pública en la salida de cloudflared (o None)."""
    m = _RE_URL_TUNEL.search(texto)
    return m.group(0) if m else None


def a_url_ws(url_https: str) -> str:
    """https://xxx.trycloudflare.com -> wss://xxx.trycloudflare.com/ws
    (lista para pegar en el config.txt del cliente del líder)."""
    return "wss://" + url_https.split("://", 1)[1].rstrip("/") + "/ws"


# ---------------------------------------------------------------------------
# Chequeos de dependencias (mensajes accionables; el token nunca se imprime)
# ---------------------------------------------------------------------------

def verificar_dependencias(cfg: dict, cloudflared: str) -> list:
    """Devuelve la lista de errores FATALES (vacía = todo bien).
    pyserial faltante solo es fatal si se quiere el láser (sin_esp32=no):
    el servidor sabe degradarse, pero arrancar 'con láser' sin pyserial es
    casi seguro un error de instalación que hay que decir YA."""
    import importlib.util
    errores = []
    if importlib.util.find_spec("aiohttp") is None:
        errores.append("falta aiohttp en el env lerobot:  pip install aiohttp")
    if importlib.util.find_spec("serial") is None and not cfg["sin_esp32"]:
        errores.append(
            "falta pyserial y sin_esp32=no (láser pedido):  pip install pyserial"
            "  — o pon sin_esp32=si en servidor.config para arrancar sin láser")
    if cfg["modo"] == "tunel":
        if not (os.path.isfile(cloudflared) and os.access(cloudflared, os.X_OK)):
            errores.append(
                f"no está {cloudflared} (o no es ejecutable). Descárgalo:\n"
                "    wget -O ~/cloudflared https://github.com/cloudflare/"
                "cloudflared/releases/latest/download/cloudflared-linux-arm64\n"
                "    chmod +x ~/cloudflared")
    return errores


def _banner(cfg: dict) -> None:
    print("=" * 70)
    print("Servidor del brazo SO-ARM101 — arranque plug-and-play (Jetson)")
    print("SEGURIDAD: follower a 12V | líder a 5V | NUNCA cruzar eliminadores.")
    print("Despeja el área del brazo. El PARO (página o cliente) corta torque")
    print("y el brazo CAE: opera con el brazo en posición baja si es posible.")
    print("=" * 70)
    laser = "sin láser (sin_esp32=si)" if cfg["sin_esp32"] else "con láser (ESP32)"
    wd = f" | watchdog {cfg['watchdog_ms']} ms" if cfg["watchdog_ms"] else ""
    print(f"Modo: {cfg['modo'].upper()} | {laser}{wd} | token: (configurado, "
          "no se imprime)")


# ---------------------------------------------------------------------------
# Arranque
# ---------------------------------------------------------------------------

def _modo_local(cfg: dict) -> None:
    print(f"Página web:  http://{cfg['host']}:{PUERTO_POR_DEFECTO}/")
    print(f"Cliente del líder (config.txt):  "
          f"url=ws://{cfg['host']}:{PUERTO_POR_DEFECTO}/ws")
    print("Ctrl+C apaga con la ceremonia completa (torque off avisado).")
    print("-" * 70, flush=True)
    argv = construir_argv_servidor(cfg)
    # exec: este proceso SE CONVIERTE en el servidor. Ctrl+C directo, sin
    # intermediarios. (Por eso no hay más código después de esta línea.)
    os.execv(argv[0], argv)


def _esperar_url_tunel(proc_srv, proc_cf) -> None:
    """Vigila tunel.log hasta ver la URL pública (o agotar la espera),
    sin dejar de vigilar que ninguno de los dos procesos muriera."""
    fin = time.monotonic() + ESPERA_URL_TUNEL_S
    avisado = False
    while time.monotonic() < fin:
        if proc_srv.poll() is not None:
            return  # el servidor murió al arrancar: main lo reporta
        if proc_cf.poll() is not None:
            print("\n⚠ cloudflared TERMINÓ antes de dar la URL — revisa "
                  f"{RUTA_LOG_TUNEL}. El servidor sigue vivo en localhost; "
                  "Ctrl+C para apagar.")
            return
        try:
            with open(RUTA_LOG_TUNEL, encoding="utf-8", errors="replace") as f:
                url = extraer_url_tunel(f.read())
        except OSError:
            url = None
        if url:
            print()
            print("=" * 70)
            print("TÚNEL LISTO — pega esto en el config.txt del cliente del líder:")
            print(f"    url={a_url_ws(url)}")
            print(f"Página web (espectador de video):  {url}/")
            print("=" * 70, flush=True)
            return
        if not avisado:
            avisado = True
            print("[tunel] esperando la URL pública de cloudflared...",
                  flush=True)
        time.sleep(0.5)
    print(f"⚠ cloudflared no dio la URL en {ESPERA_URL_TUNEL_S:.0f} s — "
          f"míralo en {RUTA_LOG_TUNEL} (el servidor sigue corriendo).")


def _modo_tunel(cfg: dict, cloudflared: str) -> int:
    import signal
    import subprocess

    print(f"[tunel] servidor en 127.0.0.1:{PUERTO_POR_DEFECTO} + cloudflared "
          f"(log: {os.path.basename(RUTA_LOG_TUNEL)})")
    print("Ctrl+C apaga los dos; el servidor hace su ceremonia completa.")
    print("-" * 70, flush=True)

    log = open(RUTA_LOG_TUNEL, "wb")   # archivo, no pipe: cero riesgo de
    #                                    deadlock por buffer lleno
    proc_cf = subprocess.Popen(
        [cloudflared, "tunnel", "--url",
         f"http://localhost:{PUERTO_POR_DEFECTO}"],
        stdout=log, stderr=log)
    proc_srv = subprocess.Popen(construir_argv_servidor(cfg))

    # TERM al lanzador (systemd/kill) -> TERM al servidor (graceful en
    # aiohttp) y seguimos esperando su ceremonia.
    signal.signal(signal.SIGTERM,
                  lambda *_: proc_srv.poll() is None and
                  os.kill(proc_srv.pid, signal.SIGTERM))

    try:
        _esperar_url_tunel(proc_srv, proc_cf)
        # Espera principal: el servidor manda. JAMÁS lo matamos.
        primer_ctrl_c = True
        while True:
            try:
                proc_srv.wait()
                break
            except KeyboardInterrupt:
                # Con Ctrl+C de terminal, el servidor YA recibió SIGINT (mismo
                # grupo de procesos): solo hay que esperar su ceremonia. Si a
                # este lanzador le mandaron SIGINT directo (kill -INT), el
                # servidor no se enteró: dale 2 s y reenvía UNA vez.
                print("\n(apagando: esperando la ceremonia de torque-off del "
                      "servidor — no lo interrumpas)")
                if primer_ctrl_c:
                    primer_ctrl_c = False
                    time.sleep(2.0)
                    if proc_srv.poll() is None:
                        try:
                            os.kill(proc_srv.pid, signal.SIGINT)
                        except OSError:
                            pass
        return proc_srv.returncode or 0
    finally:
        # cloudflared no tiene hardware detrás: terminar sin miedo.
        if proc_cf.poll() is None:
            proc_cf.terminate()
            try:
                proc_cf.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc_cf.kill()
        log.close()
        print(f"[tunel] cloudflared detenido (log en {RUTA_LOG_TUNEL}).")


def main() -> int:
    import argparse
    p = argparse.ArgumentParser(
        description="Lanzador del servidor en la Jetson (usar vía arrancar.sh).")
    p.add_argument("--config", default=RUTA_CONFIG_DEFECTO,
                   help="ruta de servidor.config")
    p.add_argument("--cloudflared", default=CLOUDFLARED_DEFECTO,
                   help="ruta del binario cloudflared (modo tunel)")
    args = p.parse_args()

    try:
        cfg, avisos = cargar_config(args.config)
    except ValueError as e:
        print(f"ERROR de configuración: {e}")
        return 1
    for a in avisos:
        print(f"[config] AVISO: {a}")

    errores = verificar_dependencias(cfg, args.cloudflared)
    if errores:
        print("ERROR de dependencias:")
        for e in errores:
            print(f"  - {e}")
        return 1

    # El token SOLO viaja por el entorno (jamás en argv: `ps` lo mostraría).
    os.environ["BRAZO_TOKEN"] = cfg["token"]

    _banner(cfg)
    if cfg["modo"] == "local":
        _modo_local(cfg)          # no vuelve (exec)
        return 0                  # inalcanzable; por claridad
    return _modo_tunel(cfg, args.cloudflared)


if __name__ == "__main__":
    sys.exit(main())
