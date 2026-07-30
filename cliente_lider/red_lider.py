"""Lado RED del cliente ligero: WebSocket síncrono (websocket-client).

El MISMO código sirve local y remoto (BRIEF Fase 2 §2.3): solo cambia la
URL (ws://IP-LAN:8765/ws en LAN/Tailscale, wss://...trycloudflare.com/ws
por el túnel). La auth va SIEMPRE por primer mensaje, nunca por query (la
URL atraviesa el edge del túnel y podría quedar en logs).

Un hilo LECTOR guarda el último "estado" del servidor (paro, posiciones) y
reporta los errores; los envíos van bajo lock (websocket-client no
garantiza send concurrente). La reconexión la decide el bucle principal
(lider_main): aquí una conexión muerta solo LANZA.
"""

import json
import ssl
import threading
import time


def _importar_websocket():
    """websocket-client, importado tarde (las pruebas pueden monkeypatchear)."""
    try:
        import websocket
        return websocket, ""
    except Exception as e:
        return None, f"{type(e).__name__}: {e}"


class RedLider:
    def __init__(self, url: str, token: str, timeout_s: float = 5.0):
        self.url = url
        self._token = token
        self._timeout_s = timeout_s
        self._ws = None
        self._lock_envio = threading.Lock()
        self._lock_estado = threading.Lock()
        self._estado = None          # último mensaje "estado" del servidor
        self._errores = []           # errores del servidor aún no reportados
        self.rol = None
        self.viva = False
        self._lector = None

    # ------------------------------------------------------------------

    def conectar(self) -> str:
        """Conecta + autentica + espera la bienvenida. Devuelve el rol.
        Lanza RuntimeError con diagnóstico si no se puede."""
        ws_mod, detalle = _importar_websocket()
        if ws_mod is None:
            raise RuntimeError(
                f"falta websocket-client ({detalle}). "
                "Instala dependencias: pip install -r requirements.txt")
        try:
            self._ws = ws_mod.create_connection(
                self.url, timeout=self._timeout_s,
                sslopt={"cert_reqs": ssl.CERT_REQUIRED})
        except Exception as e:
            raise RuntimeError(
                f"no se pudo conectar a {self.url} "
                f"({type(e).__name__}: {e}). ¿Servidor arrancado? ¿URL bien "
                "escrita (termina en /ws)?")
        try:
            self._ws.send(json.dumps({"type": "auth", "token": self._token}))
            bienvenida = json.loads(self._ws.recv())
        except Exception as e:
            self.cerrar()
            raise RuntimeError(
                f"la conexión murió durante la autenticación "
                f"({type(e).__name__}: {e})")
        if bienvenida.get("type") == "error":
            msg = bienvenida.get("msg", "")
            self.cerrar()
            raise RuntimeError(f"el servidor rechazó la conexión: {msg}")
        if bienvenida.get("type") != "bienvenida":
            self.cerrar()
            raise RuntimeError(f"respuesta inesperada del servidor: {bienvenida}")
        self.rol = bienvenida.get("rol")
        self.viva = True
        self._lector = threading.Thread(target=self._leer, daemon=True,
                                        name="lector-ws-lider")
        self._lector.start()
        return self.rol

    def _leer(self) -> None:
        while self.viva:
            try:
                crudo = self._ws.recv()
            except Exception:
                self.viva = False
                return
            try:
                datos = json.loads(crudo)
            except (ValueError, TypeError):
                continue
            tipo = datos.get("type")
            if tipo == "estado":
                with self._lock_estado:
                    self._estado = datos
            elif tipo == "error":
                with self._lock_estado:
                    self._errores.append(str(datos.get("msg", ""))[:200])

    # ------------------------------------------------------------------

    def _enviar(self, obj) -> bool:
        if not self.viva:
            return False
        try:
            with self._lock_envio:
                self._ws.send(json.dumps(obj))
            return True
        except Exception:
            self.viva = False
            return False

    def enviar_pose(self, pose: dict) -> bool:
        """El stream de poses ES el heartbeat: no hace falta ping aparte."""
        return self._enviar({"type": "objetivo", "pos": pose})

    def enviar_paro(self) -> bool:
        return self._enviar({"type": "paro"})

    def enviar_rearmar(self) -> bool:
        return self._enviar({"type": "rearmar"})

    def enviar_laser(self, encendido: bool) -> bool:
        """Nivel del laser (hold-to-fire del PANEL fisico, Fase 3): el
        mismo mensaje que el boton de la pagina web."""
        return self._enviar({"type": "laser", "active": bool(encendido)})

    def enviar_latido(self) -> bool:
        """Para los ratos SIN pose válida (fallo de lectura del líder): el
        control sigue vivo aunque congelado en la última pose."""
        return self._enviar({"type": "ping"})

    # ------------------------------------------------------------------

    def estado(self):
        with self._lock_estado:
            return dict(self._estado) if self._estado else None

    def errores_pendientes(self):
        with self._lock_estado:
            errs, self._errores = self._errores, []
            return errs

    def cerrar(self) -> None:
        """Cierre limpio: soltar todo (mejor esfuerzo) y cerrar el WS. Al
        cerrarse, el servidor borra pose/controles/láser él mismo
        (controlador_desconectado) y el watchdog congela el brazo."""
        self.viva = False
        if self._ws is not None:
            try:
                with self._lock_envio:
                    self._ws.send(json.dumps({"type": "soltar_todo"}))
            except Exception:
                pass
            try:
                self._ws.close()
            except Exception:
                pass
            self._ws = None
