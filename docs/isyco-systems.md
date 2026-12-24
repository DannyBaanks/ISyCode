# Sistemas ISyCo de primera clase en el IDE

Cada sistema declara capacidades y frontera de autorización. Lectura libre;
escritura/acción con aprobación explícita de Danny; credenciales siempre
negadas. El panel **Sistemas** sondea en vivo: lo ausente se muestra ausente,
lo roto se muestra roto, nada se inventa.

| Sistema | Superficie | Frontera |
|---|---|---|
| ISyMem | `isymem` CLI, recall de contexto | lectura libre |
| ZiGrep | `zgrep` para buscar código | lectura libre |
| FlowSight | repo/integración, lectura visual | lectura libre |
| ISyMCP | puente MCP entre agentes | aprobación explícita |
| ishyp / Sentinel | workers TUI `/ishyp`, `ishyp_request_access` | aprobación explícita |
| ISyWatch | vigilancia CI si responde | lectura libre |
| isyco planner | planes verificables | aprobación explícita |
| ISyPocket | iMessage con aprobaciones/recibos; Linq no se toca desde el IDE | aprobación explícita |
| GitHub CLI | historial CI/PRs | aprobación explícita |

## Bucle CI

Falla un CI → «Investigar» en la vista GitHub deja en el compositor la
petición con el bucle completo: historial de regresiones con gh (primer paso
que falla, racha roja, último verde), recall de ISyMem, búsqueda con zgrep,
corrección preparada en copia aparte y presentación para aprobación antes de
cualquier push/PR. Sin modelo, `core/ci_investigation.diagnose` da el
diagnóstico determinista y `Proposal.apply` no toca nada sin aprobación.

## Malbolgato por sistema

`core/malbolgato_states.state_for(evento, herramienta)` mapea la llamada
activa a pose del Malbolgato que ya dibuja `ui/cat.py`:

| Evento | Pose | Etiqueta |
|---|---|---|
| ZiGrep buscando | sniff | olfateando con ZiGrep |
| ISyMCP llamando | think | llamando herramienta ISyMCP |
| ishyp workers | run | workers ishyp corriendo |
| FlowSight/captura | sniff | mirando con FlowSight |
| ISyMem recall | think | recordando con ISyMem |
| CI corriendo / verde / rojo | run / joy / error | CI corriendo / en verde / en rojo |
| commit / push | type / run | creando commit / subiendo commits |
| aprobación Sentinel | ask | esperando tu aprobación |
| error | error | algo falló |

Los clips 3D del Malbolgato se sueltan en `ide/ui/assets/malbolgato/` y se
cuelgan de estas claves de pose sin tocar el mapeo.

## Fases siguientes

1. ISyWatch real alimentando el historial sin pasar por gh.
2. Corrección automática en worktree con diff aprobable en la misma vista.
3. Clips 3D por pose y estado en la barra de estado.
