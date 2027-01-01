# Navegador embebido en ISyCode IDE

Panel derecho **Navegador** (`Ctrl+3`), junto al chat: pestañas QtWebEngine (máx. 12) compartidas
entre Danny y el agente, con sesión **efímera off-the-record** (sin cookies
persistentes ni caché en disco; nunca el perfil personal). Requiere el extra
opcional `isycode-ide[browser]` (`PySide6-WebEngine>=6.7`); sin él, el panel
muestra la instrucción de instalación y la raíz `navegador` no se ofrece al
agente (fail-closed, tampoco en TUI).

Cada pestaña muestra en su título `tN · título · HUMANO/AGENTE/ESPERANDO/
DETENIDO` (y `(takeover)` si aplica), con tooltip de URL segura, control y
grants. Botón **+ Pestaña**, cerrar con la × de la pestaña, navegación manual
por pestaña. Popups y `target=_blank` abren pestaña nueva **sin grant**: el
agente no la lee hasta abrir con aprobación en esa pestaña.

## Superficie del modelo

Novena raíz mincmd `navegador(accion, args)`. Sin `pestana` usa la activa
(o crea una al abrir si no hay ninguna):

- `abrir(url, pestana?, nueva?)` — solo http/https sin credenciales;
  `file://` denegado. `nueva=true` crea pestaña. localhost vale con su
  puerto como origen propio.
- `leer(pestana?)` — snapshot de accesibilidad con refs `eN@g<generation>`
  **por pestaña**, ≤11000 caracteres, delimitado como contenido no
  confiable. Password enmascarado; hrefs sin query.
- `click(ref, pestana?)` / `escribir(ref, texto, pestana?)` — ref de otra
  pestaña o de generation vieja = error duro (`BROWSER_REF_STALE`).
- `click(ref, doble=true)`, `teclas(teclas, ref?)`, `elegir(ref, opcion)` y
  `arrastrar(ref, hasta)` — también piden tarjeta cada vez. `teclas` acepta una
  lista corta (Enter, Tab, Escape, flechas, Ctrl+A…); copiar y pegar no están,
  porque el portapapeles es de la persona.
- `pasar(ref)`, `desplazar(direccion, pantallas?)`, `esperar(texto?, segundos?)`
  e `historial(sentido)` — sin tarjeta, pero solo en una pestaña con permiso.
- `captura(pestana?)` — screenshot PNG (máx. 1280 px de ancho, 1.5 MB) como
  imagen **efímera de un solo envío** al modelo: tras la primera respuesta
  del provider (o al compactar/checkpoint/persistir) el base64 se sustituye
  por un placeholder con su sha256; nunca se guarda en disco, recibos ni
  stdout. Antes de capturar se enmascaran password y campos sensibles
  (`autocomplete cc-*`, `one-time-code`, `current/new-password`,
  `data-sensitive`) y se restaura el estilo; si no se puede enmascarar, se
  deniega. Si el modelo no tiene visión, debe decirlo y usar `leer`.
- `cerrar(pestana?)` — cierra la pestaña y revoca sus grants.
- `estado(pestana?)` — lista pestañas (id, título, URL segura, origen,
  control, grants, activa). Una pestaña en takeover sale ciega: sin
  título, URL ni grants.

## Cómo actúa

El agente usa mouse y teclado de verdad sobre la misma vista que miras, con un
puntero morado que dice qué está haciendo. Antes de tocar, comprueba que el
elemento siga ahí, se vea y no esté tapado. No usa Playwright ni abre el puerto
de depuración: QtWebEngine no acepta la conexión de Playwright y ese puerto
dejaría que cualquier programa local manejara tus pestañas sin tarjetas.

El panel se abre solo cuando el agente navega. Si lo cierras, respeta eso hasta
el siguiente turno y solo marca el icono; las teclas y el mouse necesitan la
página a la vista, así que el agente te lo dirá si hace falta.

## Permisos (nunca mezclados)

1. **Grant (pestaña + origen + conversación)**: aprobar `abrir` concede ese
   origen solo en esa pestaña y conversación; el mismo origen en otra
   pestaña no está concedido. Revocable cerrando la pestaña, con «Revocar
   permisos» (todas), al cambiar de proyecto y con Detener. Redirect a
   origen sin grant en esa pestaña se bloquea y se deniega.
2. **Acción consecuente**: `click/escribir/captura/cerrar` piden aprobación
   kind `browser` **cada vez**, con preview semántico. El modo auto **no**
   los aprueba, igual que bash. En PLAN, abrir/click/escribir/captura/cerrar
   se deniegan (la captura expone una imagen al provider: consecuente
   aunque no toque la página); leer/estado solo sobre pestaña ya aprobada.

La policy genérica `NETWORK` sigue denegada por defecto; la única salida de
red del agente es este navegador con grant + aprobación + recibo.

**Takeover ciego por pestaña** («Tomar control» sobre la activa): Danny
controla esa pestaña y el agente no lee, captura ni actúa ahí hasta
«Devolver control»; las demás pestañas siguen su gate. **Detener** es
global: cancela acciones en vuelo en todas las pestañas, revoca todos los
grants y exige «Reabrir». La navegación manual de Danny es libre, pero deja
la pestaña en un origen sin grant: el agente no puede leerla hasta abrir con
aprobación en esa pestaña.

**Recibos**: cada paso (también denegados) se anexa a
`<workspace>/.isycode-ide/browser-receipts.jsonl` con hash-chain verificable
(`core.browser_receipts.verify_chain`), incluida la pestaña. Sin secretos:
texto escrito como hash+longitud, URLs sin query/fragmento y captura solo
como sha256 + dimensiones/bytes.

## Qué NO hace

Sin `evaluate` libre (JS inyectado fijo en mundo aislado ApplicationWorld),
sin cookies exportables, sin upload/download (descargas denegadas), sin
escribir passwords (takeover humano), sin permisos de cámara/mic/geo/
notificaciones (denegados), errores de certificado rechazados. Limitación
conocida: la ventana de enforcement de navegación del agente dura mientras
la acción carga; un redirect tardío fuera de esa ventana deja la pestaña en
origen sin grant y las tools se deniegan (fail-closed al leer/actuar).
Capturar una pestaña inactiva la trae al frente un momento y restaura la
selección anterior.

## Cómo probarlo (Danny)

1. Reinicia la IDE (el icono aparece a la derecha; si sale el
   placeholder, falta `PySide6-WebEngine` en el venv).
2. En CODER pide: «abre https://example.com en una pestaña nueva y dime qué
   enlaces ves» — aprueba el origen, revisa título de pestaña y snapshot.
3. Pide «captura esa pestaña y dime qué ves»: debe pedir aprobación otra
   vez (también en auto) y el modelo debe describir la imagen una vez.
4. Prueba un popup/`target=_blank` (pestaña nueva sin grant), «Tomar
   control» en una pestaña (el agente debe denegar leer/captura ahí, no en
   las demás), cerrar una pestaña (grants revocados) y «Detener» (global).
