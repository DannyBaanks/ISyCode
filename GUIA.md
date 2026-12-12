# Carpetas y comandos en Flow

Desde el chat principal de Flow puedes leer, buscar, agrupar archivos y ejecutar
comandos en otras carpetas sin activar `/permissions on` ni registrarlas primero.
Puedes pedir «En isycogit, ejecuta pwd y revisa el estado de Git».
El agente usa `folder` para archivos y comandos y `repository` para la raíz Git.
Aceptan un alias registrado, una ruta absoluta, `~/` o una ruta relativa como
`../ISyCo Git`. Las rutas internas son relativas a la carpeta elegida.
Los cambios externos quedan fuera del alcance de `/undo` del chat principal.

`git_status` agrupa los directorios sin seguimiento. Si la consulta supera
10 segundos, intenta mostrar solo los cambios preparados. En ese caso
`partial` es verdadero y `clean` vale `null`. Queda pendiente comprobar
los cambios sin preparar y los archivos sin seguimiento.

## Permisos de un chat en Flow

En el chat donde quieres trabajar, selecciona Flow y escribe `/permissions`.
Revisa la carpeta indicada y elige **Activar acceso completo**. Esc cancela.
La barra muestra **Flow · Total** mientras está activo.

- `/permissions status` consulta el estado de ese chat.
- `/permissions off` desactiva el acceso. Se aplica a las próximas llamadas, incluso durante un turno.
- `/permissions on`, `/permissions full` y `/permissions yolo` abren la confirmación si está desactivado.
- Durante un turno, `/steer /permissions full` también se procesa en la terminal. El comando no se envía al modelo. Una confirmación ya abierta sigue pendiente.

El modelo podrá consultar, guardar, actualizar, consolidar y borrar memorias,
y crear y enlazar conceptos en grafos sin pedir otra aprobación. La memoria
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
