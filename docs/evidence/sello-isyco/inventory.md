# Sello ISyCo — inventario de integraciones (M0, 2026-12-03)

Cómo llega cada integración propia de ISyCo a ISyCode, dónde se pintaba y qué
la presenta ahora. Muestras reales en `tests/fixtures/sello/` (README con el
comando de captura de cada una).

| Integración | Canal | Nombre exacto | Resultado (forma real) | Render antes | Ahora |
|---|---|---|---|---|---|
| ZiGrep | argv (`workspace_run`) | `ziggrep` (+ `rtk proxy ziggrep`) | texto grep / `--json zgrep/1` | tarjeta genérica | fase A `⌕ [zg]` |
| ISyMem | argv | `isymem …` | texto: `PROYECTO`, `PROYECTOS`, `RECALL`, `[hub]` + `@kind#id` | tarjeta genérica | `◈ [mem]` |
| ISyMem | tool call (headless/GUS) | `isymem` | JSON `{ok, exit_code, action, output}` (`isymem_bridge.py:303`) | sin TUI | mismo parser |
| RTK | argv | `rtk <subcomando>` (87 reales) | texto filtrado + `[+N hidden: rtk recall <id>]`; `rtk gain` | tarjeta genérica | `⇣ [rtk]` |
| MCP local | tool call | `mcp__<server>__<tool>` (`mcp_local.function_name`) | JSON `{server, tool, text, is_error, truncated}` o `browser_read` | hoja genérica + línea CYAN «MCP ALLOW …» | `⬡ [mcp]` (provisional) |
| Gateway MCP | tool call | `gateway__<tool>` | resultado MCP (`content[]`, `isError`) | línea CYAN «Gateway returned a result» | `⬡ [mcp]` |
| ISyMCP hub | tool call vía MCP | `mcp__isymcp-hub__hub_execute` + `{server, tool}` | igual que MCP local | igual | título `hub › server › tool` |
| ISHYP | argv | `ishyp status` | texto: `monitor:`, secciones `PRs ABIERTOS`/`ÚLTIMOS CERRADOS` | tarjeta genérica | `⟳ [hyp]` |
| ISHYP | tool call | `ishyp_request_access` | JSON `{decision, ran?, output?, result}` (`ishyp_native.py:546`) | hoja genérica | `⟳ [hyp]` |
| Bridge | tool call | `bridge_peers`/`bridge_send`/`bridge_wake` | JSON `{status, peers?/detail/receipt}` | hoja genérica | `⇄ [brg]` (provisional) |
| evo | argv | `evo.exe` (ELF, `.exe` ignorado) | stdout+stderr fusionados (`command_runner.py:602`), bloques `─── EVO · rt ───`, `└─ EXIT n · t`, `status=`/`law_result=` | tarjeta genérica | `◇ [evo]` |
| swarm-ext | argv | `swarm-ext …` | líneas `[swarm-ext] …` + respuesta | tarjeta genérica | `◇ [swm]` |
| claude-dash | argv | `claude-dash sbx list` … | filas `id estado edad sid cmd` | tarjeta genérica | `◇ [dash]` |

No cubiertas a propósito: `openisy_catalog`/`l1_state` (estado interno de
ISyCode, no herramienta ISyCo externa), `memory_remember` (memoria propia de
la sesión), comandos ajenos (git, pytest…): siguen con la tarjeta genérica.

Riesgos revisados: resultados MCP/ISyMem/bridge son datos no confiables →
`sanitize.clean` (ANSI/OSC, controles, bidi) + `clip`; markup literal; imágenes
y recursos MCP se nombran, nunca se muestran; nada nuevo va al modelo.
