# Gramática del composer GUI

Un solo registro de comandos alimenta la paleta Ctrl+K, el slash del
composer y el botón `[/]`.

- `/comando [args]`: comandos TUI viables en GUI (`/help`, `/models`,
  `/sessions`, `/steer`, `/queue`, `/permissions`, `/subagent`,
  `/navegador`, `/iphone`, `/compact`, `/retry`, paneles…). Los de
  vista/estado corren durante el streaming sin interrumpirlo; los que
  mutan turno/workspace esperan y el comando queda en la caja.
  Desconocido: no se envía al modelo. Una ruta absoluta no es slash.
- `@archivo`: autocompletado acotado del workspace; al enviar se adjunta
  con el router de adjuntos existente. Deniega sensibles, symlinks,
  directorios y escapes del workspace. Máximo 5 menciones.
- `!shell`: aprobación cada vez (auto no aprueba), corre con
  `bash2 --stream` fail-closed en el workspace, timeout 120 s, salida
  solo en pantalla (no al modelo) y recibo hash-chain en
  `.isycode-ide/composer-receipts.jsonl` sin comando ni salida en claro.
- Custom: `.isycode/commands/<nombre>.md` (legacy
  `.isycode-commands/`), máximo 100, 32 KiB c/u, sin symlinks y sin
  pisar builtins. `$ARGUMENTS` se sustituye; es plantilla de prompt,
  no otorga permisos.
