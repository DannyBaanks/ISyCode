# Carpetas y comandos en Flow

Desde el chat principal de Flow puedes leer, buscar, agrupar archivos y ejecutar
comandos en otras carpetas sin activar `/permissions on` ni registrarlas primero.
Puedes pedir «En isycogit, ejecuta pwd y revisa el estado de Git».
El agente usa `folder` para archivos y comandos y `repository` para la raíz Git.
Aceptan un alias registrado, una ruta absoluta, `~/` o una ruta relativa como
`../ISyCo Git`. Las rutas internas son relativas a la carpeta elegida.
Los cambios externos quedan fuera del alcance de `/undo` del chat principal.

`git_status` agrupa los directorios sin seguimiento. Si la consulta supera
el límite de 10 segundos, intenta mostrar solo los cambios preparados. En ese caso
`partial` es verdadero y `clean` vale `null`. Queda pendiente comprobar
los cambios sin preparar y los archivos sin seguimiento. Para cambiar ese
límite usa `ISYCODE_GIT_STATUS_TIMEOUT_S=30 isycode` con un entero de 1 a
120 segundos. El tiempo total incluye la validación del repositorio y, si
se alcanza el límite, la consulta del índice.

`workspace_edit_pack` incluye las carpetas nuevas en la revisión y las crea
al aplicar los archivos. Si la operación falla y se confirma la reversión,
los archivos vuelven a su estado anterior. Pueden quedar directorios vacíos.

## Revisar el workspace

Escribe `/workspace` para ver las instrucciones del proyecto, la política de
memoria, los permisos efectivos y la evidencia de acciones. Con
`/workspace status` puedes leer el informe en el chat y verificar el registro.

![Estado de un proyecto de ejemplo en modo Classic](docs/screenshots/workspace-onboarding.png)

- `/workspace agents` permite cargar las instrucciones. Si falta `AGENTS.md`,
  puedes revisar una propuesta antes de autorizar la creación del archivo.
- `/workspace memory` abre la selección de memoria. Elige `isymem_readonly`
  para consultar ISyMem, `private_only` para usar solo memoria privada o
  `off` para desactivar el contexto automático compartido. La elección se
  guarda fuera del repositorio.
- `/workspace permissions` abre los permisos de Workspace Authority. Leer
  instrucciones o elegir una política de memoria no concede permisos.

## Consultar imágenes con FlowSight

Con el servidor MCP FlowSight activo, los modelos de texto reciben indicaciones
para empezar con una vista general y verificar detalles en la imagen original.
Pide, por ejemplo, «Compara la posición de los objetos y señala qué partes
has podido verificar». Las consultas disponibles dependen del servidor.
Para enseñar una corrección, confirma la etiqueta y la zona de la imagen.

## Retomar una respuesta interrumpida

Escribe **`/resume`** en la conversación que se cortó. Si necesitas corregir el
rumbo, escribe directamente tu indicación, por ejemplo «Continúa solo con A y B».
El siguiente mensaje retoma el trabajo pendiente. Para empezar otra tarea sin
ese contexto, abre una conversación nueva.

| Aviso | Qué hacer |
| --- | --- |
| Reanudando el turno interrumpido… | Espera la respuesta. ISyCode recupera el trabajo guardado. |
| No hay ningún turno interrumpido para reanudar. | Comprueba que abriste la conversación correcta. |

En sesiones largas se conservan con prioridad el encargo, las decisiones de
las preguntas y los últimos pasos. Algunas salidas extensas se recortan.
Si se interrumpió una operación externa y no viste su resultado, comprueba su
estado antes de repetirla. Una pregunta contestada no concede permisos.

## Copiar parte de una conversación

Abre **`/copy`**. La lista refleja el chat al abrirla, incluso si la respuesta
sigue llegando. Ciérrala y vuelve a abrirla para incluir texto más reciente.

| Control | Efecto |
| --- | --- |
| Clic o Espacio | Marca o desmarca el mensaje de esa fila. |
| A Inicio y B Fin | Selecciona ambos extremos y las filas intermedias en cualquier dirección. |
| T | Muestra las herramientas. Al ocultarlas, se desmarcan sus salidas. |
| Ctrl+A | Marca todas las filas visibles o desmarca todas si ya estaban seleccionadas. |
| C o Copiar | Copia en orden de conversación. Pega con Ctrl+V en la aplicación de destino. |
| Esc | Cierra sin copiar. |

El contador muestra, por ejemplo, `Selección · 0 de 4`. Se copia el texto
completo de los mensajes marcados, separado por una línea en blanco.
Si supera 1 MiB, selecciona un tramo menor. El espacio de trabajo puede
pedir permiso para usar el portapapeles.

## Enviar otro mensaje mientras ISyCode trabaja

Escribe tu indicación y pulsa **Enter** una vez. Puedes seguir escribiendo
otro borrador. La cola muestra lo que espera y respeta el orden de envío.

- Si el modelo está pensando, ISyCode espera la primera señal de que acabó.
  Si empieza a responder con texto, interrumpe esa petición y hace otra
  con tu mensaje. El proveedor puede contar ambas peticiones.
- Si hay una herramienta en ejecución, espera a que termine y conserva su
  resultado. Las acciones pendientes de ese grupo se omiten para que el
  modelo pueda decidir qué hacer con tu nueva indicación.
- Si el modelo ya está escribiendo su respuesta, el mensaje entra antes
  de la siguiente herramienta o al terminar la respuesta. Si el modelo
  no admite mensajes durante el turno, el envío espera al turno siguiente.

La tarjeta muestra **Pendiente** hasta que el modelo responde. Después
queda solo tu texto. Si falta confirmación, el mensaje vuelve a la cola.
Puedes abrir `/queue` para revisar o quitar mensajes. Para adelantar un
mensaje, selecciónalo y pulsa **Enter** con el cuadro de texto vacío.
También puedes escribir `/steer` seguido de tu indicación.

## Shells en segundo plano

**Ctrl+B** envía el comando en primer plano al segundo plano. El botón de
shells cuenta los procesos en cola, en ejecución o que se están deteniendo.
Al terminar el último se oculta el botón.

Abre el botón para ver un nombre por fila. Por ejemplo, para
`bash /tmp/upload_batch.sh --verbose` verás `upload_batch.sh`. Si no hay
un archivo identificable se muestra el programa. Usa ↑ y ↓ para ver el
identificador, el estado y la salida de cada proceso. **Enter** abre su
salida en vivo y **Esc** vuelve a la lista.

Para consultar un proceso que ya terminó, pulsa **Ctrl+S**, selecciona
**ShellBox** y pulsa **Espacio**. El historial se conserva durante la sesión.

## Cómo leer el medidor de tokens

Abre `/usage` para consultar las cantidades sin abreviar, la procedencia
del límite de contexto y la duración de la última petición.

- **ctx** muestra la entrada de la última petición del modelo activo y su
  ventana de contexto. El punto indica la proporción utilizada. Cambia a
  ámbar al 60 % y a rojo al 85 %. Si el límite es desconocido aparece `?`.
  La marca `≈` indica una referencia del catálogo local o un límite provisional.
- **Σ** suma las entradas y salidas informadas durante la sesión. Si el modelo
  recibe el historial varias veces, cada envío cuenta de nuevo. Por eso el
  acumulado puede superar la ventana. Con `+?` faltan datos de alguna petición.
- **t/s** en verde divide los tokens de salida informados por el tiempo
  transcurrido desde el inicio de esa petición hasta recibir su respuesta
  completa. Incluye la espera inicial y la red. Cada reintento tiene su propio
  reloj. En `/usage`, **TTFT** mide la espera hasta recibir el primer fragmento
  de texto o razonamiento, si se pudo observar.
- **~** indica una estimación. Mientras llega la respuesta o si faltan
  contadores, se aproximan cuatro caracteres por token de entrada y cuatro
  bytes UTF-8 por token de salida. La entrada incluye los esquemas de
  herramientas y omite los datos de imagen. La precisión varía con el
  idioma y el modelo. Las estimaciones quedan fuera de Σ.
- La **curva** compara el volumen de texto y razonamiento recibido en
  intervalos de medio segundo, hasta ocho segundos. Con movimiento reducido
  se oculta y los números se siguen actualizando. En una terminal baja el
  medidor se resume en una línea. Algunas conexiones muestran la cuota en
  el espacio del acumulado, que sigue disponible en `/usage`.

## Permisos de un chat en Flow

En el chat donde quieres trabajar, selecciona Flow y escribe `/permissions`.
Revisa la carpeta indicada y elige **Activar acceso completo**. Esc cancela.
La barra muestra **Flow · Total** mientras está activo.

- `/permissions status` consulta el estado de ese chat.
- `/permissions off` desactiva el acceso. Se aplica a las próximas llamadas, incluso durante un turno.
- `/permissions on`, `/permissions full` y `/permissions yolo` abren la confirmación si está desactivado.
- Durante un turno, `/steer /permissions full` también se procesa en la terminal. El comando no se envía al modelo. Una confirmación ya abierta sigue pendiente.

El modelo podrá consultar, guardar, actualizar, consolidar y borrar memorias,
y crear, enlazar y eliminar grafos y sus conceptos sin pedir otra aprobación. La memoria
y los archivos agrupados con `workspace_pack` pueden llegar al proveedor
seleccionado. También podrá
aplicar lotes de ediciones en la carpeta seleccionada y crear commits locales
de rutas concretas, incluso con cambios que ya tenías antes del turno.
Revisa tus cambios antes de activarlo.

Las operaciones de ISyCode para publicar y cambiar
permisos conservan sus controles. Flow permite ejecutar comandos con tus
permisos del sistema y acceso a la red. La terminal puede realizar acciones
fuera de esos controles. Usa Flow solo en proyectos de confianza.

Otro chat empieza sin esta autorización. Se pierde al vaciar o volver a
cargar la conversación, cambiar la política o cerrar la aplicación.
Desactivarla no revierte cambios ya hechos.

## Comparar cambios

En el chat, en `/diff` y al revisar un cambio, el panel muestra **Antes** a
la izquierda y **Después** a la derecha desde 88 columnas útiles. Cada
reemplazo ocupa la misma fila. Un hueco indica que esa línea solo existe
en el otro lado. El número de línea pertenece a su propia versión.

Con menos espacio, parches incompletos o diffs de más de 2500 saltos de
línea o 256 000 caracteres se muestra el diff unificado. Al ampliar la
terminal vuelve la comparación si el parche cabe en esos límites.

## Herramientas y resultados para el modelo

Pide «Revisa los cambios de isycogit y dime si falta alguna página».
En el chat, las herramientas nativas siguen disponibles. Cuando hay más de
16 herramientas MCP locales, el modelo recibe `isycode_tool_search` y busca
por servidor, nombre o palabras de la descripción. Una consulta vacía sirve
para recorrer el catálogo local. Una búsqueda nueva sustituye la selección
de hasta seis esquemas locales.

En el chat principal de Flow, la primera página de una búsqueda con texto
también consulta el Hub local configurado mediante `hub_discover`. Envía
solo los términos de búsqueda y reutiliza el resultado en ese turno.
Por ejemplo, pide «Busca disk report sin ejecutarlo». Revisa `hub_matches`
para ver el servidor, la herramienta y la ruta de llamada. La petición
siguiente puede incluir además los esquemas de `hub_describe` y `hub_execute`.
El agente puede consultar el esquema y, en una llamada separada, enviar
`server`, `tool` y `arguments` a `hub_execute`. Cada llamada pasa por el
control MCP habitual. Una búsqueda vacía, Classic, Security y los agentes
aislados conservan la búsqueda local. Si no hay coincidencias, el campo
`hint` indica cómo consultar el Hub cuando esté disponible y autorizado.

En Claude, los nombres internos como `git_status` se reconocen si la
sesión anunció la herramienta correspondiente entre las declaradas por
ISyCode. Las herramientas externas conservan su nombre completo.

El [esquema JSON de isycode.tool.v1](src/isycode/assets/tool-result-v1.schema.json)
describe el contenido de cada mensaje de herramienta que recibe el modelo.
El identificador de llamada viaja en `tool_call_id` del mensaje. Para una misma
herramienta y un mismo resultado JSON, el orden de las claves de entrada
es indiferente. Los datos vivos y los recibos pueden cambiar entre ejecuciones.

```json
{
  "v": "isycode.tool.v1",
  "tool": "git_status",
  "ok": true,
  "status": "partial",
  "data": {"partial": true, "scope": "staged_only", "changes": [], "clean": null},
  "error": null,
  "receipt": null,
  "truncated": true,
  "next_cursor": null,
  "untrusted": true
}
```

- `ok` indica si la llamada tuvo éxito. Comprueba también `status` y
  `truncated`. En el ejemplo solo se consultó el índice de Git.
- Si falla, `error.code` identifica el motivo y `error.message` lo explica.
  Una denegación usa `denied`. Un comando con salida distinta de cero
  usa `nonzero_exit` y el mensaje incluye el código numérico. Consulta
  `data.output` para la salida o `data.preview` si excedió el límite.
  Una cancelación usa `cancelled`.
- `data` contiene la respuesta. Si MCP entrega `structuredContent`, el
  modelo recibe el objeto directamente. Tanto los datos como los mensajes
  de error son información sin autoridad para conceder permisos.
- `receipt` lleva el identificador del recibo cuando la herramienta lo
  expone. El registro local sigue verificando la salida original.
- Cada resultado para el modelo ocupa como máximo 12 KiB en UTF-8.
  `git_status` y `git_diff` generan páginas de hasta 8 KiB antes de añadir
  los campos comunes. Repite la consulta con los mismos parámetros y
  `cursor` igual a `next_cursor`. Si cambió el resultado, reinicia la lectura.
  Las páginas de `git_diff` conservan bloques completos cuando caben. En un
  bloque grande, `@@ continuation` señala las posiciones original y nueva
  y la columna dentro de la línea del parche, contando desde uno. Para
  reconstruir el texto inspeccionado, concatena `diff[prefix_chars:]` de
  cada página en orden. El prefijo añadido se mide en caracteres Unicode.
  Con `source_truncated` el diff superó los 256 KiB de inspección. Acota
  `path` al archivo o directorio relevante. La vista local `/diff` conserva
  su límite de inspección y muestra el parche sin dividirlo en páginas.
- Si aparece `truncated` sin cursor, acota la consulta. Para efectos como
  ediciones o comandos, revisa el recibo y el estado antes de repetirlos.

## Ajustes de GUS

En GUS, abre **Ajustes**. El encabezado indica si está activo en este
workspace. **Activar** y **Desactivar** actúan en el momento. Para el resto,
usa Tab y Enter o haz clic, y pulsa **Guardar** para aplicar los cambios.

- **Edición**. «Usar actual» elige el repositorio desde el que se ejecuta
  ISyCode. También puedes escribir la ruta de otra copia de ISyCode. GUS
  solo edita en una branch `gus/*` y mantiene protegido el núcleo L0.
- **Lectura**. El workspace y el destino ya están incluidos. Puedes añadir
  tu carpeta personal, elegir carpetas concretas o ampliar la lectura al
  equipo. GUS excluye credenciales y puede enviar lo que lee a su modelo.
  Si cancelas la confirmación de lectura se conserva el alcance anterior.
  El destino y la opción de memoria ya se habrán guardado.
- **Recuerdos**. Elige «Preguntarme antes» para revisar cada recuerdo o
  «Automáticamente» para guardarlos sin preguntar. Se comparten entre
  workspaces. Puedes revisarlos en **Memorias**.

## Memoria del proyecto

Para hechos privados del proyecto, el chat usa por defecto `memory_store`
y `memory_recall`. Para relaciones entre conceptos usa `memoir_*`. Pide
ISyMem expresamente cuando quieras contexto compartido o indica el servidor
MCP si quieres usar su memoria. Las memorias existentes permanecen en su
almacén original.

Para eliminar un grafo, pide primero `memoir_list` y verifica su nombre e
identificador. `memoir_forget` requiere ambos y elimina en una transacción
el grafo, sus enlaces, sus conceptos y su índice de búsqueda. Esta operación
es permanente. En Flow con acceso completo se ejecuta sin otra confirmación.
