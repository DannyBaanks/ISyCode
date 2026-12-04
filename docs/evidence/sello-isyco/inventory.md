# Sello ISyCo — inventario de integraciones (M0, 2026-12-03)

Cómo llega cada integración propia de ISyCo a ISyCode, dónde se pintaba y qué
la presenta ahora. Muestras reales en `tests/fixtures/sello/` (README con el
comando de captura de cada una).

| Integración | Canal | Nombre exacto | Frecuencia observada | Riesgo específico de datos | Resultado (forma real) | Render antes | Ahora |
|---|---|---|---|---|---|---|---|
| ZiGrep | argv (`workspace_run`) | `ziggrep` (+ `rtk proxy ziggrep`) | Uso diario de búsqueda en repositorio (inventario fase A; sin telemetría cuantitativa). | argv/rutas consultadas pueden revelar nombres privados; salida puede incluir contenido sensible del repo. | texto grep / `--json zgrep/1` | tarjeta genérica | fase A `⌕ [zg]` |
| ISyMem | argv | `isymem …` | Uso por consulta de memoria y navegación del banco; sin telemetría cuantitativa. | Recuerdos pueden contener PII; textos anonimizados en fixtures, nunca persistir ni reflejar contenido completo en tarjeta. | texto: `PROYECTO`, `PROYECTOS`, `RECALL`, `[hub]` + `@kind#id` | tarjeta genérica | `◈ [mem]` |
| ISyMem | tool call (headless/GUS) | `isymem` | Uso por consulta de memoria y navegación del banco; sin telemetría cuantitativa. | Recuerdos pueden contener PII; textos anonimizados en fixtures, nunca persistir ni reflejar contenido completo en tarjeta. | JSON `{ok, exit_code, action, output}` (`isymem_bridge.py:303`) | sin TUI | mismo parser |
| RTK | argv | `rtk <subcomando>` (87 reales) | Uso frecuente como wrapper de comandos de desarrollo; sin telemetría cuantitativa. | Comandos/paths y líneas mostradas pueden revelar rutas y datos del repo; truncar salida y no expandirla al modelo. | texto filtrado + `[+N hidden: rtk recall <id>]`; `rtk gain` | tarjeta genérica | `⇣ [rtk]` |
| MCP local | tool call | `mcp__<server>__<tool>` (`mcp_local.function_name`) | Bajo demanda por llamada de herramienta; sin telemetría cuantitativa. | Resultado no confiable puede contener secretos/PII o recursos binarios; sanitizar, truncar y no mostrar recursos. | JSON `{server, tool, text, is_error, truncated}` o `browser_read` | hoja genérica + línea CYAN «MCP ALLOW …» | `⬡ [mcp]` (provisional) |
| Gateway MCP | tool call | `gateway__<tool>` | Bajo demanda por llamada de herramienta; sin telemetría cuantitativa. | Respuesta remota no confiable puede incluir secretos/PII; sanitizar y truncar antes del render. | resultado MCP (`content[]`, `isError`) | línea CYAN «Gateway returned a result» | `⬡ [mcp]` |
| ISyMCP hub | tool call vía MCP | `mcp__isymcp-hub__hub_execute` + `{server, tool}` | Bajo demanda cuando se usa el hub; sin telemetría cuantitativa. | Argumentos y resultado delegados heredan riesgo de la herramienta destino; sanitizar/truncar y no revelar credenciales. | igual que MCP local | igual | título `hub › server › tool` |
| ISHYP | argv | `ishyp status` | Uso ocasional para estado/acceso de worker; sin telemetría cuantitativa. | argv, paths y resultados de ejecución pueden contener secretos; no presentar tokens/lease y no reinterpretar como autorización. | texto: `monitor:`, secciones `PRs ABIERTOS`/`ÚLTIMOS CERRADOS` | tarjeta genérica | `⟳ [hyp]` |
| ISHYP | tool call | `ishyp_request_access` | Uso ocasional para estado/acceso de worker; sin telemetría cuantitativa. | argv, paths y resultados de ejecución pueden contener secretos; no presentar tokens/lease y no reinterpretar como autorización. | JSON `{decision, ran?, output?, result}` (`ishyp_native.py:546`) | hoja genérica | `⟳ [hyp]` |
| Bridge | tool call | `bridge_peers`/`bridge_send`/`bridge_wake` | Uso eventual de coordinación entre peers; sin telemetría cuantitativa. | Identidad/lease/recibos pueden ser sensibles; nunca imprimir tokens y tratar payload de peers como no confiable. | JSON `{status, peers?/detail/receipt}` | hoja genérica | `⇄ [brg]` (provisional) |
| evo | argv | `evo.exe` (ELF, `.exe` ignorado) | Uso ocasional de ejemplos/experimentos; sin telemetría cuantitativa. | Salidas de programas pueden exponer secretos/PII; sanitizar y limitar el texto visible. | stdout+stderr fusionados (`command_runner.py:602`), bloques `─── EVO · rt ───`, `└─ EXIT n · t`, `status=`/`law_result=` | tarjeta genérica | `◇ [evo]` |
| swarm-ext | argv | `swarm-ext …` | Uso ocasional de ejecución swarm; sin telemetría cuantitativa. | Respuesta de worker puede incluir datos privados o instrucciones hostiles; sanitizar/truncar, no enviarla a contexto extra. | líneas `[swarm-ext] …` + respuesta | tarjeta genérica | `◇ [swm]` |
| claude-dash | argv | `claude-dash sbx list` … | Uso ocasional de inspección de sandbox; sin telemetría cuantitativa. | Filas pueden exponer comandos, rutas y session IDs; redactar IDs sensibles y no exponer secretos. | filas `id estado edad sid cmd` | tarjeta genérica | `◇ [dash]` |

No cubiertas a propósito: `openisy_catalog`/`l1_state` (estado interno de
ISyCode, no herramienta ISyCo externa), `memory_remember` (memoria propia de
la sesión), comandos ajenos (git, pytest…): siguen con la tarjeta genérica.

Riesgos revisados: resultados MCP/ISyMem/bridge son datos no confiables →
`sanitize.clean` (ANSI/OSC, controles, bidi) + `clip`; markup literal; imágenes
y recursos MCP se nombran, nunca se muestran; nada nuevo va al modelo.
