"""Resolución del puerto COM del líder en Windows: por PROBE, no por serial.

CONFIRMADO EN HARDWARE (el usuario, 2026-07): la placa del líder (chip WCH,
VID 0x1A86) CAMBIA de número de serie en cada replug (vistos 5B90041154 /
5B90040973 / 5B7B015218) — identificar por serial fijo, como hace el
servidor con el follower, aquí NO sirve. El plan:

  1. enumerar los puertos con pyserial list_ports;
  2. acotar candidatos por VID 0x1A86 (si ninguno lo trae, se prueban
     todos: hay drivers que no reportan VID);
  3. PROBE: abrir cada candidato a 1 Mbaud y hacer ping a los ids 1-6;
     el puerto del líder es el que responde con LOS 6 (un dispositivo
     Feetech parcial o ajeno no debe confundirse con el líder).

Las pruebas monkeypatchean `_listar_comports`.
"""

from bus_lider import probar_puerto
from normalizacion import MOTORES

VID_WCH = 0x1A86


def _listar_comports():
    """pyserial list_ports (las pruebas monkeypatchean ESTA función)."""
    from serial.tools import list_ports
    return list(list_ports.comports())


def resolver_puerto_lider(forzado: str | None = None) -> str:
    """Devuelve la ruta del puerto del líder o lanza RuntimeError con
    diagnóstico. `forzado` (--puerto) se RESPETA pero se VALIDA con el
    mismo probe: forzar un puerto sin líder debe fallar claro, no operar
    a ciegas."""
    if forzado:
        n = probar_puerto(forzado)
        if n == len(MOTORES):
            return forzado
        raise RuntimeError(
            f"en el puerto forzado {forzado} respondieron {n}/{len(MOTORES)} "
            "servos del líder. Revisa el 5V y el cable USB, o quita --puerto "
            "para autodetectar.")

    puertos = _listar_comports()
    if not puertos:
        raise RuntimeError(
            "no hay puertos serie en el sistema. ¿Está enchufado el USB "
            "del líder?")

    con_vid = [p for p in puertos if getattr(p, "vid", None) == VID_WCH]
    candidatos = con_vid if con_vid else puertos
    if not con_vid:
        print("[lider] AVISO: ningún puerto reporta VID 0x1A86 (WCH); "
              "se prueban TODOS los puertos por protocolo.")

    resultados = []
    for p in candidatos:
        ruta = p.device
        n = probar_puerto(ruta)
        resultados.append((ruta, n))
        if n == len(MOTORES):
            print(f"[lider] líder encontrado en {ruta} "
                  f"({len(MOTORES)}/{len(MOTORES)} servos responden)")
            return ruta

    detalle = ", ".join(f"{r}: {n}/{len(MOTORES)}" for r, n in resultados)
    raise RuntimeError(
        f"ningún puerto tiene al líder completo ({detalle}). Revisa: 5V del "
        "líder puesto (NUNCA el de 12V del follower), cables de 3 pines "
        "firmes, y que ningún otro programa tenga el puerto abierto.")
