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

## Steer/queue con foto pegada (2027-01-01)

Con el turno corriendo, enviar con una foto pegada (o `@archivo`) ya no
bloquea: entra como steer para el siguiente paso. `/queue` también acepta
el adjunto del composer para el siguiente turno.

- La foto se stagea a `.isycode-ide/attachments/` con permisos 0600; la cola
  persistente guarda solo ruta/nombre/tamaño, nunca base64.
- Límites: máximo 5 adjuntos y 8 MB en total por mensaje; una imagen con
  extensión de foto pero bytes que no son imagen se rechaza y el borrador
  conserva texto y adjuntos.
- Al aplicar el steer, el modelo recibe la misma guía de adjuntos que en un
  turno normal (token `att_…` + `isycode_see_image`/FlowSight si no tiene
  visión), sin imagen cruda al proveedor.
- Editar, convertir steer↔queue, reordenar y cancelar en Plan y cola
  conservan el adjunto; la fila muestra `[adjunto: nombre]`.
