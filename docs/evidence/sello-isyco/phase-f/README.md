# Sello ISyCo — fase F (M6)

Rama `claude/sello-isyco-b-f` (PR #147, apilada sobre #146). Solo presentación.

## Qué cambia

1. **Sesión restaurada con tarjetas Sello.** Al abrir una sesión guardada, cada nota de
   `tool_history` cuya llamada registrada identifica una integración ISyCo se repinta con su
   tarjeta (`CommandOutputCard`, clase `sello-restored`, estado «Earlier · not run again»).
   La identidad sale **solo** de lo que la nota registró de la llamada real: nombre de la
   función del proveedor + argumentos (`identify_call`), o el argv aprobado de `workspace_run`
   (`identify`). Nada se infiere de la salida; una nota desconocida, malformada, un shell
   (`bash -c ...`) o un resultado redactado se quedan en el historial genérico, que ahora solo
   lista lo que no se repintó. Máximo 24 tarjetas (las más recientes). Nada se vuelve a ejecutar.
2. **Un único reloj de animación compartido** (`MotionClock` en `tui_widgets.py`). Los
   spinners/glifos de `CommandOutputCard`, `ToolActivityGroup` y la actividad del turno se
   suscriben a un solo `set_interval(0.12)` de la app; sin suscriptores no queda ningún timer.

## Desviación del plan (documentada)

El plan pedía *guardar* la identidad (key + argv/tool name) en el historial. El esquema de
`tool_history` en disco es estricto (`{name, arguments, result}`; `normalize_tool_history`
rechaza campos extra), así que añadir un campo rompería la carga en versiones anteriores. El
nombre y los argumentos **ya** son la identidad registrada de la llamada y `identify_call` /
`identify` son funciones puras sobre ellos, así que la identidad se reconstruye sin cambiar el
formato. Límite honesto: el programa resuelto (`program`) no se guarda, de modo que al
restaurar un comando se identifica por su argv (sin el cruce argv[0]↔ejecutable resuelto que
sí se hace en vivo); `identify` sigue rechazando shells, intérpretes y envoltorios.

## Medición (`measure.py` → `measurements.json`)

Textual headless (`run_test`), 3 corridas por variante, ventanas de 6 s, 8 tarjetas en curso;
host con carga de fondo (load avg ~4–6), así que los % son comparativos, no absolutos.

| Variante | timers con 8 en curso | CPU reposo | CPU 8 en curso | CPU tras terminar |
|---|---|---|---|---|
| antes (un timer por tarjeta) | 8 | 0.65 % | 10.83 % | 0.66 % |
| fase F (reloj compartido) | 1 | 0.68 % | 8.97 % | 0.68 % |

Ver `measurements.json` (medianas en `*_median`); reloj sin timer tras terminar
(`clock_timer_after_finish: false`). Repintado de sesión restaurada con 24 notas:
`restore_repaint` — genérico 74.6 ms, sello 114.6 ms (mediana; máx 237.7 ms en la primera pasada) (genérico = un colapsable; sello = 24 tarjetas con parseo acotado).

## Pendiente / NOT_DEMONSTRATED

- Prueba en la TUI completa con un **agente real** ejecutando ZiGrep, ISyMem e ISyMCP:
  NOT_DEMONSTRATED (la medición usa Textual headless, no un proveedor real).
- Danny aprobó Enter/`c` el 2026-12-03. Implementados para la tarjeta Sello o su texto enfocado: Enter abre/cierra, Space conserva el ciclo estructurada/cruda/cerrada, c solicita copiar la salida cruda completa por el owner habitual. Sin prioridad global ni captura del editor.
- Danny aprobó los glifos MCP `⬡` y Bridge `⇄` el 2026-12-03; se conservan sus alternativas ASCII.

## Pruebas

`tests/test_sello_phase_f.py` (restauración, «nunca adivina», reloj compartido real en la TUI y
con app falsa). Suites relacionadas: ver mensaje del commit.
