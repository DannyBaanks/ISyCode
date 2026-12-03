# Sello ISyCo · fase A (marco común + ZiGrep) — evidencia

Fecha: 2026-12-03 · rama `claude/sello-tool-presentation-a` · compose
`isycode-sello-isyco-tool-presentation-20261203` rev 1 (despacho `dsp-mx7ywp6g-4ed8c3`).

## Qué hay

- `src/isycode/tool_presentation/`: registro de herramientas (`identify`, `present`),
  modelo tipado, sanitizador y renderer común (`render.py`, solo `Text.append`).
- ZiGrep (`⌕` / `[zg]`): `-n`, `-C/-A/-B`, `--heading`, `--json` (`zgrep/1`), `-c`, `-l/-L`, `-q`.
  Sin `-n`, `--null`, `--json=compact` o esquema desconocido → tarjeta genérica intacta.
- `CommandOutputCard`: glifo + nombre en el acento, comando en texto normal; pulso de 3
  cuadros solo en el glifo mientras corre; Space recorre compacta → estructurada → cruda;
  doble clic copia siempre la salida cruda; duración medida desde que el dueño arranca el comando.

## Estados

| Punto del compose | Estado | Evidencia |
|---|---|---|
| Identificación por argv aprobado + programa resuelto; `rtk proxy` único envoltorio; shell/`zgrep`/discrepancia → genérico | DEMONSTRATED | `tests/test_tool_presentation.py` |
| Parser con salida real (fixtures `tests/fixtures/ziggrep`, ziggrep 0.4.0-dev) | DEMONSTRATED | 9 fixtures reales |
| Cero coincidencias / error / truncado / cuenta parcial distinguidos | DEMONSTRATED | tests `files_mode_none_and_error`, `huge_output` |
| Markup Rich, ANSI, bidi y CJK inertes | DEMONSTRATED | fixture `hostile.txt`, capturas |
| 80×24 y 120×40 | DEMONSTRATED (widget en app Textual real) | `*.png` / `*.svg` aquí |
| Movimiento: 3 cuadros solo en glifo, sin timer al terminar, reduced motion estático | DEMONSTRATED | test `glyph_pulses_only_while_running` |
| Temporizador compartido entre tarjetas | PARTIAL | reutiliza el timer que cada tarjeta en curso ya tenía; no añade ninguno, pero no es uno solo global |
| Interacción con Enter / `c` | NOT DONE a propósito | el estándar de ISyCode reserva Space para expandir y doble clic para copiar; no se roban atajos |
| Identidad en historial restaurado | NOT DONE | fase posterior; el historial no guarda argv hoy |
| Tema claro | NOT APPLICABLE | ISyCode solo tiene la paleta «Contraste esencial» |
| Prueba en la TUI completa con un agente ejecutando ziggrep | NOT_DEMONSTRATED | las capturas son del widget real montado en una app Textual, no de una sesión completa |

## Medidas (mediana de 20, 5000 líneas `-n`, 40 archivos)

| Ruta | ms |
|---|---|
| parse (fuera del hilo de UI, `asyncio.to_thread`) | 42.8 |
| genérico, compacta (2 últimas líneas) | 0.20 |
| genérico, expandida (`semantic_plain` de toda la salida) | 71.3 |
| nuevo, compacta | 0.01 |
| nuevo, estructurada (acotada a 800 líneas) | 7.3 |

`shots.py` regenera las capturas: `PYTHONPATH=src python3 docs/evidence/sello-isyco/phase-a/shots.py <out> <dir-con-fixtures>`.
`SHA256SUMS.txt` cubre capturas y script.
