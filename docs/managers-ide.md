# Managers MCP, skills, hooks y memoria

Panel ISyMCP, pestañas Servidores MCP / Skills / Hooks / Memoria / Conectores.
Slash: `/mcp`, `/skills`, `/hooks`, `/memoria` (alias `/memory`).

- MCP: estado, transporte, comando/URL saneado, activar/desactivar con copia
  `.bak`, permiso por workspace `ask|deny` (`deny` bloquea `isymcp(usar/cadena)`)
  y Descubrir tools con aprobación, sin ejecutar ninguna tool.
- Skills: instaladas en `.agents/skills`, búsqueda, preview y activación
  (máx. 8). Las activas entran al system prompt del siguiente turno con
  presupuesto y redacción; no otorgan autoridad nueva.
- Hooks: lectura de `.isycode/hooks.json` y settings de Claude. Activar/
  desactivar vive en el estado de la IDE y no edita la fuente. Ejecutar es
  manual, una vez, con aprobación, timeout, entorno mínimo y recibo. La IDE
  todavía no los dispara automáticamente por evento. Si el comando no puede
  mostrarse tal cual (secretos redactados o más de 500 caracteres), no se
  ejecuta nunca: hay que editarlo en su archivo fuente y volver a cargar.
- Memoria: búsqueda y edición acotada a `.md` en `docs/agent/memory` y
  `.isycode/memory`, sin symlinks ni sensibles, máximo 256 KiB, control de
  cambios por hash y rechazo si parece contener un secreto.

Estado: `.isycode-ide/managers.json`. Recibos hash-chain sin secretos:
`.isycode-ide/manager-receipts.jsonl`.
