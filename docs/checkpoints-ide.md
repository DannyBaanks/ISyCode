# Checkpoints IDE: undo/redo por turno

Cada turno del agente deja un checkpoint de los archivos del workspace que
creo, modifico o borro. Panel **Checkpoints** (o `/checkpoints`, `/undo`,
`/redo` en el composer; F1 lista los atajos). `/undo` y `/redo` **abren el
panel y preseleccionan** el ultimo checkpoint aplicable: nunca ejecutan a
ciegas; el diff se revisa y se aprueba con un dialogo explicito.

## Como funciona

1. Antes de `worker.start()` se captura un manifiesto (SHA-256, tamano,
   modo) y los blobs *content-addressed* de los archivos capturables.
2. Al terminar el turno (tambien con error o cancelacion) se compara y se
   guarda solo lo creado/modificado/borrado, con estado `applied`.
3. **Undo** solo aplica si el estado actual coincide *exacto* (hash+modo, o
   ausencia) con el lado `after` en **todos** los archivos; **redo** solo
   si esta `undone` y el estado actual coincide exacto con `before`. Un
   cambio manual posterior es conflicto fail-closed: no se toca nada.
   La aplicacion es atomica por archivo y verifica hashes al final.
4. Metadata en `.isycode-ide/checkpoints/<id>.json`, blobs por SHA-256 en
   `.isycode-ide/checkpoints/blobs/`, recibos hash-chain sin contenido en
   `.isycode-ide/checkpoint-receipts.jsonl`
   (`create/undo/redo/conflict/reject`). El prompt no se guarda: solo
   hash + longitud; el titulo es fecha UTC + modelo.

## Alcance honesto (disclaimer)

Solo archivos capturados del workspace. **No** deshace red, GitHub, bases
de datos, procesos ni efectos externos, ni archivos excluidos:

- `.git`, `.isycode-ide`, `.isycode` y sensibles (`.env*`, llaves, etc.,
  segun `core/sensitive_paths.has_sensitive_path_part`).
- Directorios generados: `__pycache__`, `.zig-cache`, `node_modules`,
  `.venv`, `target`, `dist`, `build`.
- Symlinks y archivos grandes/binarios grandes: se vigilan por firma
  (tamano/mtime o destino); si cambian durante el turno, el checkpoint
  nace **PARTIAL** y undo se deniega.

## Limites exactos

| Limite | Valor |
|---|---|
| Archivos escaneados por captura | 20 000 |
| Tamano por archivo capturado | 2 MiB |
| Binario excluido vigilado desde | > 512 KiB (con NUL en los primeros 8 KiB) |
| Snapshot total por turno | 64 MiB |
| Retencion | 50 checkpoints y 256 MiB de store por workspace (poda del mas viejo + GC de blobs sin referencia) |
| Diff preview | truncado a 20 000 caracteres |

Si se excede un limite, hay archivos ilegibles, cambian durante el escaneo
o dos turnos corren en paralelo sobre el mismo workspace (solapados), el
checkpoint queda **PARTIAL/UNAVAILABLE**: el turno **no se bloquea**, se
avisa en el chat y undo/redo se deniegan (fail-closed).
