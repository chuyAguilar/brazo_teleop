# Paso 5 — Validación en hardware del cliente del líder (GATE de la Fase 2)

> ## ✅ RESULTADO: GATE LOCAL SUPERADO (2026-07-29)
>
> - **(a) Probe del COM**: OK (detección con el líder enchufado a Windows).
> - **(b) Cross-check de normalización**: OK — las 6 articulaciones con
>   mapeo correcto y SIN inversiones; los topes físicos clavaron ±100.
> - **(c) API del SDK en servo real**: OK (`read2ByteTxRx` confirmado;
>   torque blando).
> - **(d) Seguimiento y seguridad**: OK — movimiento brusco → acotado,
>   soltar el líder → baja acotado, PARO por `ESPACIO` corta, cerrar la
>   ventana → congela con torque (hombre-muerto).
> - **Tuning**: `POSE_TOPE_POR_TICK = 8.0` (con 6.0 el seguimiento se
>   sentía "a pasitos"). Fijado en `config_ws.py` como resultado del gate.
>
> Pendiente: **paso 6** — repetir (d) por el túnel Cloudflare (`wss://`),
> mismo cliente, solo cambia la `url` del config.

Cuatro puntos, en orden. Si cualquiera falla, se pega la salida en el chat
y se corrige ANTES de seguir. Materiales: el líder enchufado a esta PC
Windows (**5V** + USB) y el servidor corriendo en la Jetson.

> Preparación: `instalar.bat` (una vez). Para (a)-(c) NO hace falta la
> Jetson: todo es local con `diagnostico.bat`.

## (a) Detección del puerto por probe

1. Con el líder enchufado: doble clic en **`diagnostico.bat`**.
2. Esperado: `[lider] líder encontrado en COMx (6/6 servos responden)` y
   la línea de pose en vivo. Anota el COMx.
3. Desenchufa el USB, re-enchufa (espera ~5 s), repite: debe encontrarlo
   igual **aunque Windows le cambie el COM o el serial** (la placa WCH lo
   hace). Si hay otros dispositivos serie conectados, mejor aún: no debe
   confundirse.
4. Caso negativo: SIN el líder, `diagnostico.bat` debe decir claramente
   qué puertos probó y cuántos servos respondieron en cada uno.

## (b) Cross-check de normalización contra lerobot (el punto CRÍTICO)

La misma pose física debe dar LOS MISMOS números aquí y en lerobot. Las
poses reproducibles son los **topes físicos** de cada articulación y el
**centro aproximado**.

1. **Lado Windows**: `diagnostico.bat` corriendo. Lleva cada articulación
   (despacio, con la mano) a su tope mínimo, tope máximo y centro, y anota
   los números.
2. **Lado Jetson** (líder enchufado a la Jetson, misma secuencia):

   ```bash
   conda activate lerobot
   python - <<'EOF'
   # OJO: nombres de la API de lerobot v0.4.4 — si algo no importa,
   # pegar el error en el chat y lo ajustamos (patrón ADR-016).
   import time
   from lerobot.teleoperators.so101_leader import SO101Leader, SO101LeaderConfig
   cfg = SO101LeaderConfig(port="/dev/ttyUSB_O_ACM_DEL_LIDER",
                           id="my_awesome_leader_arm")
   lider = SO101Leader(cfg)
   lider.connect(calibrate=False)
   try:
       while True:
           accion = lider.get_action()
           print("  ".join(f"{k}:{v:7.2f}" for k, v in accion.items()),
                 end="\r", flush=True)
           time.sleep(0.2)
   except KeyboardInterrupt:
       lider.disconnect()
   EOF
   ```

3. **Criterio de aceptación**: en topes, ambos lados deben clavar
   ±100.0 (0.0/100.0 en gripper) — el clamp lo garantiza si la calibración
   coincide. En el centro, diferencia ≤ ~1 unidad (el "centro a mano" no
   es exacto; lo que importa es que NO haya offsets sistemáticos ni signos
   invertidos).

| Articulación | tope mín (Win / Jetson) | tope máx (Win / Jetson) | centro (Win / Jetson) |
|---|---|---|---|
| shoulder_pan | | | |
| shoulder_lift | | | |
| elbow_flex | | | |
| wrist_flex | | | |
| wrist_roll | | | |
| gripper | | | |

> Nota: si el cliente aborta al arrancar con «Homing_Offset NO coincide»,
> ese ES el mecanismo anti-frame-equivocado funcionando: el JSON del
> cliente no es el de ESTE líder — copiar el JSON vigente y reintentar.

## (c) read2ByteTxRx en el servo real

Implícito en (a)/(b): si `diagnostico.bat` muestra pose en vivo, la API
inferida (`read2ByteTxRx`, `write1ByteTxRx`) quedó confirmada en hardware.
Verifica además que los 6 servos quedan BLANDOS (torque off) al arrancar
el cliente. Si algo lanza un traceback del SDK, pegarlo en el chat.

## (d) Mover el follower y tunear POSE_TOPE_POR_TICK

**Seguridad primero**: área del follower despejada, brazo en posición
baja, PARO a mano (ESPACIO aquí y el botón del navegador).

1. Jetson: `export BRAZO_TOKEN='...' && python servidor_ws.py --host 100.80.150.79`
2. Windows: edita `config.txt` (URL + token) y doble clic en **`correr.bat`**.
3. Navegador (otro dispositivo si quieres): entra como espectador para el
   video.
4. Secuencia de prueba:
   - mueve el líder DESPACIO → el follower sigue suave;
   - movimiento rápido/brusco → el follower lo persigue ACOTADO (sin
     latigazo) — esa es la red de seguridad;
   - suelta el líder de golpe (sobre algo blando) → el follower baja
     acotado, nunca de golpe;
   - `ESPACIO` (PARO) → corta YA; `X` rearma; el seguimiento NO revive
     hasta que el stream manda poses de nuevo (es inmediato: el stream
     sigue vivo);
   - cierra la ventana del cliente a media operación → el follower se
     CONGELA (watchdog) con torque puesto.
5. **Tuning** de `config_ws.py:POSE_TOPE_POR_TICK` (en la Jetson,
   reiniciando el servidor): 6.0 por defecto. Si el follower se siente
   lento/rezagado → probar 8.0; si se siente brusco → 4.0. Anotar la
   elección; ese valor queda commiteado como resultado del paso 5.

Con (a)-(d) en verde, la Fase 2 local queda ACEPTADA; el paso 6 repite (d)
por el túnel Cloudflare (`wss://`) — mismo cliente, solo cambia la URL.
