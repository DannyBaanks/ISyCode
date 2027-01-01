# Plan y cola en ISyCode IDE

Panel en navegación principal (**Plan y cola**, `/tareas`, `/queue` sin texto).

Vista compacta en acordeón anidado: cada repo que lanzó planes es una caja
`[+] <repo> · N planes` (con `[!] borrador` y `[>>] en cola` si aplica); al
desplegarla lista sus planes y al seleccionar uno su lista de tareas aparece
en la caja de detalle debajo. La cola de la derecha es la de la conversación
del plan seleccionado; **Enviar ahora** solo se habilita en la conversación
actual abierta.

## Plan / tareas

- El agente usa la raíz `plan`: `ver`, `proponer(titulo, tareas[])`,
  `actualizar(id, estado, nota?)`.
- Proponer deja un **borrador** visible; no ejecuta nada. El humano edita,
  reordena, cambia estados, aprueba o rechaza en el panel.
- El agente solo actualiza estados (`pending|in_progress|done|blocked|cancelled`)
  si el plan está **aprobado**; en borrador/rechazado recibe `PLAN_NOT_APPROVED`.
  No puede reescribir tareas aprobadas: propone un plan nuevo.
- Iconos ASCII: `[ ]` pendiente, `[>]` en curso, `[x]` listo, `[!]` bloqueado,
  `[-]` cancelado.

## Cola de prompts

- `[->] steer`: entra en el siguiente paso del turno vivo, sin detenerlo.
  Escribir en el composer durante un turno sigue siendo steer; `/steer <texto>` igual.
- `[>>] queue`: prompt completo para el siguiente turno. `/queue <texto>` o el
  panel. Al terminar el turno limpio se envía solo el primero; tras Detener o
  error no se dispara nada y queda visible. **Enviar ahora** en el panel cuando
  no hay turno corriendo.
- Editar, convertir steer<->queue, reordenar y cancelar en el panel cambia la
  misma cola persistente que consume el worker.
- Límites: 8 steer y 20 queue pendientes por conversación.

## Persistencia

`.isycode-ide/plan-queue.json` por workspace, separado por conversación, con
lock entre procesos y escritura atómica. Sin conversación guardada no hay plan
ni cola (fail-closed). El badge del rail cuenta pendientes de la conversación
actual.
