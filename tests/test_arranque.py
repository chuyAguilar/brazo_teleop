"""Pruebas del lanzador de la Jetson (arranque_jetson.py) — solo las
funciones PURAS (parseo de config, argv, URL del túnel). La parte de
procesos/señales no se puede probar sin la Jetson: su diseño está
documentado en el propio módulo y en ADR-026, y la valida el usuario.
"""

import os
import sys
import traceback

SCRATCH = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(SCRATCH, "stubs"))
sys.path.insert(0, os.path.dirname(SCRATCH))

import arranque_jetson as aj
from config_ws import PUERTO_POR_DEFECTO, WATCHDOG_MS_MAX

FALLAS = []
PASADAS = []


def caso(nombre):
    def decorador(fn):
        try:
            fn()
        except AssertionError as e:
            FALLAS.append(f"{nombre}: {e}")
            print(f"FAIL {nombre}\n   - {e}")
        except Exception as e:
            FALLAS.append(f"{nombre}: excepción {type(e).__name__}: {e}")
            print(f"FAIL {nombre}")
            traceback.print_exc()
        else:
            PASADAS.append(nombre)
            print(f"PASS {nombre}")
        return fn
    return decorador


BASE = "token=un-token-largo-y-unico\n"


@caso("J01 config feliz: local completo, tunel mínimo y defaults")
def _():
    cfg, avisos = aj.parsear_config(
        BASE + "modo=local\nhost=100.80.150.79\nsin_esp32=no\nwatchdog_ms=800\n")
    assert cfg == {"token": "un-token-largo-y-unico", "modo": "local",
                   "host": "100.80.150.79", "sin_esp32": False,
                   "watchdog_ms": 800}, cfg
    assert avisos == [], avisos
    # túnel mínimo: host no hace falta; defaults modo=local/sin_esp32=no
    cfg, _ = aj.parsear_config(BASE + "modo=tunel\n")
    assert cfg["modo"] == "tunel" and cfg["host"] is None
    cfg, _ = aj.parsear_config(BASE + "host=1.2.3.4\n")
    assert cfg["modo"] == "local" and cfg["sin_esp32"] is False \
        and cfg["watchdog_ms"] is None
    # sin_esp32 acepta variantes si/sí
    cfg, _ = aj.parsear_config(BASE + "modo=tunel\nsin_esp32=sí\n")
    assert cfg["sin_esp32"] is True
    # comentarios, líneas vacías y espacios alrededor del '='
    cfg, _ = aj.parsear_config(
        "# comentario\n\n token = un-token-largo-y-unico \n modo = tunel \n")
    assert cfg["token"] == "un-token-largo-y-unico" and cfg["modo"] == "tunel"


@caso("J02 errores accionables: token, modo, host, watchdog, sin_esp32, sintaxis")
def _():
    casos = [
        ("modo=local\nhost=1.2.3.4\n", "falta el token"),
        ("token=CAMBIA-ESTE-TOKEN\nmodo=tunel\n", "falta el token"),
        ("token=corto\nmodo=tunel\n", "demasiado corto"),
        (BASE + "modo=remoto\n", "inválido"),
        (BASE + "modo=local\n", "host="),
        (BASE + "modo=tunel\nsin_esp32=quizas\n", "sin_esp32"),
        (BASE + "modo=tunel\nwatchdog_ms=abc\n", "entero"),
        (BASE + f"modo=tunel\nwatchdog_ms={WATCHDOG_MS_MAX + 1}\n", "entre"),
        (BASE + "esto no tiene igual\n", "clave=valor"),
    ]
    for texto, espera in casos:
        try:
            aj.parsear_config(texto)
            assert False, f"debía fallar ({espera!r}): {texto!r}"
        except ValueError as e:
            assert espera in str(e), (texto, str(e))
    # clave desconocida: AVISO, no error
    cfg, avisos = aj.parsear_config(BASE + "modo=tunel\npuerto=9999\n")
    assert cfg["modo"] == "tunel"
    assert avisos and "desconocida" in avisos[0], avisos
    # host en modo tunel: aviso de que se ignora
    _, avisos = aj.parsear_config(BASE + "modo=tunel\nhost=1.2.3.4\n")
    assert avisos and "ignora" in avisos[0], avisos


@caso("J03 argv exacto por modo — y el TOKEN jamás viaja en el argv")
def _():
    py = "/env/bin/python"
    srv = os.path.join(aj.AQUI, "servidor_ws.py")
    cfg, _ = aj.parsear_config(BASE + "modo=local\nhost=100.80.150.79\n")
    assert aj.construir_argv_servidor(cfg, py) == \
        [py, srv, "--host", "100.80.150.79"]
    cfg, _ = aj.parsear_config(
        BASE + "modo=local\nhost=1.2.3.4\nsin_esp32=si\nwatchdog_ms=800\n")
    assert aj.construir_argv_servidor(cfg, py) == \
        [py, srv, "--host", "1.2.3.4", "--sin-esp32", "--watchdog-ms", "800"]
    cfg, _ = aj.parsear_config(BASE + "modo=tunel\n")
    assert aj.construir_argv_servidor(cfg, py) == [py, srv]  # 127.0.0.1 default
    # el token NUNCA en argv (aparecería en `ps` para todo el sistema)
    for texto in (BASE + "modo=tunel\n",
                  BASE + "modo=local\nhost=1.2.3.4\nwatchdog_ms=300\n"):
        cfg, _ = aj.parsear_config(texto)
        argv = aj.construir_argv_servidor(cfg, py)
        assert "un-token-largo-y-unico" not in " ".join(argv), argv


@caso("J04 URL del túnel: banner real de cloudflared, conversión a wss, sin URL")
def _():
    banner = (
        "2026-07-29T18:00:01Z INF Thank you for trying Cloudflare Tunnel...\n"
        "2026-07-29T18:00:02Z INF +--------------------------------------------+\n"
        "2026-07-29T18:00:02Z INF |  Your quick Tunnel has been created! Visit "
        "it at (it may take some time to be reachable):  |\n"
        "2026-07-29T18:00:02Z INF |  https://random-words-here.trycloudflare.com  |\n"
        "2026-07-29T18:00:02Z INF +--------------------------------------------+\n")
    url = aj.extraer_url_tunel(banner)
    assert url == "https://random-words-here.trycloudflare.com", url
    assert aj.a_url_ws(url) == "wss://random-words-here.trycloudflare.com/ws"
    assert aj.a_url_ws(url + "/") == \
        "wss://random-words-here.trycloudflare.com/ws"
    # sin URL todavía (arranque temprano) -> None, sin explotar
    assert aj.extraer_url_tunel("INF Requesting new quick Tunnel on "
                                "trycloudflare.com...\n") is None
    assert aj.extraer_url_tunel("") is None
    # dos URLs -> la primera (cloudflared solo imprime una, defensivo)
    dos = ("https://a-b.trycloudflare.com y https://c-d.trycloudflare.com")
    assert aj.extraer_url_tunel(dos) == "https://a-b.trycloudflare.com"


@caso("J05 verificar_dependencias: cloudflared solo cuenta en modo tunel")
def _():
    cfg, _ = aj.parsear_config(BASE + "modo=tunel\nsin_esp32=si\n")
    # aiohttp y pyserial están instalados en este entorno de pruebas: el
    # único error debe ser el cloudflared inexistente
    errores = aj.verificar_dependencias(cfg, "/ruta/que/no/existe/cloudflared")
    assert len(errores) == 1 and "cloudflared" in errores[0], errores
    assert "arm64" in errores[0], "el error debe traer la descarga aarch64"
    # en modo local, esa misma ruta no importa
    cfg, _ = aj.parsear_config(BASE + "modo=local\nhost=1.2.3.4\n")
    assert aj.verificar_dependencias(cfg, "/ruta/que/no/existe") == []


@caso("J06 cargar_config: archivo con BOM y archivo faltante con receta")
def _():
    import tempfile
    f = tempfile.NamedTemporaryFile("w", suffix=".config", dir=SCRATCH,
                                    delete=False, encoding="utf-8-sig")
    f.write(BASE + "modo=tunel\n")
    f.close()
    try:
        cfg, _ = aj.cargar_config(f.name)
        assert cfg["modo"] == "tunel"
    finally:
        os.unlink(f.name)
    try:
        aj.cargar_config(os.path.join(SCRATCH, "no-existe.config"))
        assert False, "debía fallar"
    except ValueError as e:
        assert "cp " in str(e), e   # la receta de copia del ejemplo


class ProcFalso:
    """poll() controlable, para probar la espera de la URL sin procesos."""

    def __init__(self):
        self.codigo = None

    def poll(self):
        return self.codigo


@caso("J07 espera de la URL del túnel: aparece tarde, servidor muerto, cf muerto")
def _():
    import contextlib
    import io
    import threading
    import time as t

    log = os.path.join(SCRATCH, "tunel_prueba.log")
    original_log, original_espera = aj.RUTA_LOG_TUNEL, aj.ESPERA_URL_TUNEL_S
    aj.RUTA_LOG_TUNEL, aj.ESPERA_URL_TUNEL_S = log, 5.0
    try:
        # (1) la URL aparece en el log DESPUÉS de empezar el sondeo
        open(log, "w").close()
        srv, cf = ProcFalso(), ProcFalso()

        def escribir_tarde():
            t.sleep(0.6)
            with open(log, "a", encoding="utf-8") as f:
                f.write("INF |  https://palabras-al-azar.trycloudflare.com  |\n")

        hilo = threading.Thread(target=escribir_tarde)
        hilo.start()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            aj._esperar_url_tunel(srv, cf)
        hilo.join()
        salida = buf.getvalue()
        assert "wss://palabras-al-azar.trycloudflare.com/ws" in salida, salida
        assert "url=" in salida, "debe salir lista para pegar en config.txt"

        # (2) el servidor murió al arrancar: la espera cede sin ruido
        open(log, "w").close()
        srv, cf = ProcFalso(), ProcFalso()
        srv.codigo = 1
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            aj._esperar_url_tunel(srv, cf)
        assert "trycloudflare" not in buf.getvalue()

        # (3) cloudflared murió antes de dar la URL: aviso con el log
        open(log, "w").close()
        srv, cf = ProcFalso(), ProcFalso()
        cf.codigo = 1
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            aj._esperar_url_tunel(srv, cf)
        assert "cloudflared TERMIN" in buf.getvalue(), buf.getvalue()
    finally:
        aj.RUTA_LOG_TUNEL, aj.ESPERA_URL_TUNEL_S = original_log, original_espera
        if os.path.exists(log):
            os.unlink(log)


# ---------------------------------------------------------------------------
print()
print(f"{len(PASADAS)}/{len(PASADAS) + len(FALLAS)} casos PASS")
if FALLAS:
    print("FALLIDOS:")
    for f in FALLAS:
        print("  -", f)
    sys.exit(1)
