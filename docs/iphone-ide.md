# Panel iPhone en ISyCode IDE

Panel derecho → iPhone (`Ctrl+4`). El humano inicia el espejo (sesión 10 min, expira sola
y revoca grants); el agente nunca lo inicia.

## Ojos (fase 2 MJPEG)

- Forward usbmux **solo del puerto MJPEG de WDA (9100)** a
  `127.0.0.1:<puerto libre>` con `pymobiledevice3 usbmux forward`.
  Sin token, sin viewer y **sin puentear el 8100 de control**
  (`wda-bridge` no tiene auth: cualquier proceso local controlaría el
  teléfono; por eso no se usa).
- Medido 31 dic 2026 en el iPhone de Danny: 1170x2532, ~158 KB/frame,
  ~27 fps crudos, intervalo ~37 ms. La UI emite latest-frame a ≤15 fps
  (drops contados) y escala para pintar. Latencia cristal-a-ojo no es
  medible sin reloj en pantalla: se reportan FPS de stream, intervalo y
  edad del frame.
- Ningún frame del stream llega al agente. Su captura sigue por el gate
  (`iphone(captura)` con aprobación cada vez) y toda acción por ISyMCP
  hub + gate + recibos hash-chain. Takeover ciega al agente; el stream
  sigue solo para los ojos del humano. Detener/expirar mata el forwarder.
- Fallback fail-closed: sin `pymobiledevice3`, sin teléfono o stream
  caído → polling `iphone_screenshot` vía hub (~0.65 fps medido).
  Opt-out manual: `ISYCODE_IPHONE_MJPEG=0`.

## Manos (gate, fase 1)

Raíz `iphone(estado|elementos|captura|tap|tap_elemento|swipe|escribir|
boton|abrir_app)`: grant por conversación+dispositivo, aprobación por
acción (nunca auto), PLAN solo lectura con grant, denylist
Gmail/banca/ajustes/wallet, texto secreto denegado, pantalla como
contenido no confiable, bypass `isymcp(usar)` a iphone cerrado.
Recibos en `<workspace>/.isycode-ide/iphone-receipts.jsonl` sin imagen
ni texto (hash+dimensiones), incluida la fuente del espejo.
