# Sello ISyCo — fases B–E: evidencia

Rama `claude/sello-isyco-b-f` (apilada sobre `claude/sello-tool-presentation-a`,
PR #146). Capturas generadas por `shots.py` desde fixtures anonimizadas
(`tests/fixtures/sello/`), locale `es`, 80×24 y 120×40: `<tool>-antes-compacta`
(tarjeta genérica de hoy) y `<tool>-despues-{compacta,estructurada}`. PNG de
muestra renderizados con Chrome headless desde los SVG y revisados uno a uno.

| Elemento | Estado | Prueba |
|---|---|---|
| M0 inventario | DEMONSTRATED | `../inventory.md`, fixtures con comando de captura |
| M1 canal de tool calls (`identify_call`/`present_call`, tarjeta en TUI, rebuild de lane) | DEMONSTRATED | `tests/test_tool_call_presentation.py` (incl. TUI real con `run_test`: llamada registrada → tarjeta, no registrada → grupo genérico, resultado al modelo idéntico) |
| M2 ISyMem `◈ [mem]` (argv + tool call) y RTK `⇣ [rtk]` | DEMONSTRATED | tests de parser + capturas `isymem-*`, `rtk-*` |
| M3 MCP local / Gateway / hub | DEMONSTRATED (parser + tarjeta) · glifo `⬡ [mcp]` PROVISIONAL | `mcp-*`; error, denegado, rechazado y resultado grande distinguidos |
| M4 ISHYP `⟳ [hyp]` (`status` + `ishyp_request_access`) | DEMONSTRATED | `ishyp-*`, `hyp-access-*`; Bridge no tiene captura en este generador/paquete, queda SIN EVIDENCIA; CI nunca pintada como auditoría |
| M5 evo `◇` | DEMONSTRATED | `evo-*`; evo fallido (EXIT 2, law FAIL) → tarjeta de error |
| M5 swarm-ext / claude-dash | NOT DEMONSTRATED | Fixtures existen, pero `shots.py` no los incluye ni hay capturas en este paquete |
| Hive vía `isymem hive …` | PARTIAL | se presenta como ISyMem en líneas planas; sin vista propia |
| M6 historial restaurado desde disco | NOT_DONE | el rebuild de lane (en memoria) sí conserva la tarjeta; las sesiones guardadas no guardan identidad |
| M6 temporizador compartido | NOT_DONE | cada tarjeta sigue con su `set_interval` mientras corre (se para al terminar) |
| Prueba en TUI completa con agente real | NOT_DEMONSTRATED | solo `run_test` con despacho simulado |

Glifos pendientes de aprobación de Danny: ISyMCP/MCP (`⬡ [mcp]`, constante
`GLYPH` en `tool_presentation/mcp.py`) y Bridge (`⇄ [brg]`).
