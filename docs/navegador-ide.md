# Navegador embebido en ISyCode IDE (MVP)

Panel **Avanzado → Navegador**: una vista QtWebEngine compartida entre Danny y
el agente, con sesión **efímera off-the-record** (sin cookies persistentes ni
caché en disco; nunca el perfil personal). Requiere el extra opcional
`isycode-ide[browser]` (`PySide6-WebEngine>=6.7`, que trae Addons; en Qt 6.12 WebEngine ya no va dentro de Addons); sin él, el panel muestra la
instrucción de instalación y la raíz `navegador` no se ofrece al agente
(fail-closed, tampoco en TUI).

## Superficie del modelo

Novena raíz mincmd `navegador(accion, args)`:

- `abrir(url)` — solo http/https sin credenciales; `file://` denegado.
  localhost vale con su puerto como origen propio.
- `leer()` — snapshot de accesibilidad (headings + interactivos) con refs
  `eN@g<generation>`, ≤11000 caracteres, delimitado como contenido no
  confiable. Password enmascarado; hrefs sin query.
- `click(ref)` / `escribir(ref, texto)` — ref de generation vieja = error
  duro (`BROWSER_REF_STALE`), hay que leer de nuevo.
- `estado()` — control, origen actual y grants de la conversación.

## Permisos (dos, nunca mezclados)

1. **Origen** (esquema+host+puerto): aprobar `abrir` a un origen nuevo concede
   grant solo para esa conversación/sesión; revocable con «Revocar permisos»
   y al cambiar de proyecto. Redirect a origen sin grant se bloquea en la
   navegación y se deniega. Sin grant no hay `leer/click/escribir`.
2. **Acción consecuente**: `click/escribir` piden aprobación kind `browser`
   **cada vez**, con preview semántico (origen, rol, nombre, texto). El modo
   auto **no** los aprueba, igual que bash. En PLAN, abrir/click/escribir se
   deniegan; leer/estado solo sobre página ya aprobada.

La policy genérica `NETWORK` sigue denegada por defecto; la única salida de
red del agente es este navegador con grant + aprobación + recibo.

**Takeover ciego** («Tomar control»): Danny controla, el agente no lee ni
actúa hasta «Devolver control». **Detener** cancela acciones en vuelo, revoca
grants y exige «Reabrir». El indicador muestra HUMANO / AGENTE / ESPERANDO /
DETENIDO con texto y color. La navegación manual de Danny es libre, pero deja
la página en un origen sin grant: el agente no puede leerla hasta abrir con
aprobación.

**Recibos**: cada paso (también denegados) se anexa a
`<workspace>/.isycode-ide/browser-receipts.jsonl` con hash-chain verificable
(`core.browser_receipts.verify_chain`). Sin secretos: texto escrito como
hash+longitud, URLs sin query/fragmento.

## Qué NO hace el MVP

Sin `evaluate` libre (JS inyectado fijo en mundo aislado ApplicationWorld),
sin cookies exportables, sin upload/download (descargas denegadas), sin
captura/screenshot al modelo, sin escribir passwords (takeover humano), sin
permisos de cámara/mic/geo/notificaciones (denegados), errores de certificado
rechazados, sin ventanas emergentes, una sola vista/pestaña. Limitación
conocida: la ventana de enforcement de navegación del agente dura mientras la
acción carga; un redirect tardío fuera de esa ventana deja la página en origen
sin grant y las tools se deniegan (fail-closed al leer/actuar).

## Cómo probarlo (Danny)

1. Reinicia la IDE (el panel aparece en Avanzado → Navegador; si sale el
   placeholder, falta `PySide6-WebEngine` en el venv).
2. En CODER pide: «abre https://example.com en el navegador y dime qué
   enlaces ves» — aprueba el origen, revisa la tarjeta y el snapshot.
3. Pide un click concreto: debe pedir aprobación otra vez (también en auto).
   Prueba «Tomar control» (el agente debe denegar leer) y «Detener».
