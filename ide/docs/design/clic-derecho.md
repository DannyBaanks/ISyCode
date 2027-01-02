# Corpus de pantallas del IDE de escritorio

Inventario de la ventana Qt de ISyCode sobre `97554950`. Se contrastaron
`MainWindow._setup_panels`, `DesktopShell` y los widgets de una ventana
con un proyecto temporal. La columna clave identifica el panel en el código.
Cada fila cuenta una superficie aunque tenga varias pestañas. Las ventanas
separadas muestran los mismos widgets y conservan su estado.

## Pantallas y zonas de interacción

| Clave | Superficie y objetos |
| --- | --- |
| Conversaciones | Historial, filtro, carpeta, conversación guardada, borrador y enlace a PR |
| Chat | Fondo, compositor, mensaje, respuesta en curso, sugerencia, llamada, revisión de permisos, medidor de tokens |
| Workspace | Explorador del proyecto, resultados de búsqueda y árbol del sistema de archivos |
| Editor | Pestaña de archivo, código, búsqueda y reemplazo |
| Cambios | Propuesta en el árbol, estado, diferencias e historial |
| Diff | Comparación del archivo abierto con el último guardado |
| GitHub | Bienvenida, cuentas, lista de repositorios e inicio. Repositorio con Inicio, Pull requests, Mapa, Issues, CI, Commits, Versiones y Léeme. Detalle de PR con conversación, archivos y pruebas. Detalles de issue, ejecución, commit y versión |
| Procesos | Filtros, tarjetas y registro de ejecución |
| Espacios | Ubicaciones, contenido de cada carpeta, Git y procesos |
| ISyMCP | Servidores, skills, conectores y vista previa |
| Tool calls | Historial, catálogo de herramientas y ecosistema |
| Tests | Comando, detección de pruebas y salida |
| Evidence | Recibos, tarjetas, JSON y contratos |
| Status | Resumen del sistema y JSON |
| Policy | Tabla de políticas |
| Resident | Grafo de memoria, búsqueda, sesiones, planes y estado del residente |
| Worktrees | Lista de copias Git y detalle de la selección, cuando el panel está instalado |
| Sistemas | Comprobación de componentes |
| Config | Catálogo, perfiles, modelos, parámetros de conexión y suscripciones |
| Modelo | Proveedor y ficha del modelo |
| Ajustes | Apariencia, permisos, preferencias y versión |
| Terminal | Entrada, salida e historial de comandos |
| Plan y cola | Tareas del plan, aprobación y mensajes en cola |
| Subagentes | Conexión, tarea, límites y tarjetas de cada subagente |
| Checkpoints | Lista de turnos, diferencias, deshacer y rehacer |
| Navegador | Dirección, pestañas y control. El interior de la página usa el menú del motor web |
| iPhone | Espejo, control y permisos |
| ishyp | Estado de ishyp y acciones preparadas |
| Casos/Audit | Casos y auditoría del proyecto |
| Hive/isymem | Estado de la hive y de la memoria |
| GUS | Destino, rama y generaciones de GUS |
| Tareas | Filtro, lista de encargos de GUS y detalle |

## Superficies compartidas

- La barra de proyecto, el estado, la navegación lateral y las pestañas de los grupos tienen destinos propios. La vista Código + chat combina varios paneles.
- Los diálogos incluyen búsqueda rápida y paleta, consumo de tokens, revisión de cambios, Bash y salida privada, importación de claves, alta de herramientas, servidores y skills, detalles de llamadas y creación de worktrees.
- Git añade edición, commit, comparación, descarga, escaneo, creación, composición, confirmación y fusión. También hay avisos y selectores del sistema operativo.
- Antes de esta intervención, los proyectos y chats guardados de la barra lateral y el árbol de archivos tenían menús propios. Los campos de texto utilizaban la edición de Qt. Las burbujas ofrecían acciones en el botón de más opciones.

## Corpus de acciones

El catálogo ejecutable [context_catalog.py](../../ui/context_catalog.py)
asocia cada clave anterior con sus acciones de fondo. Contiene el texto,
la operación y el control o método del IDE. Las acciones de objeto tienen
prioridad y se resuelven en el punto del clic.

| Objeto o zona | Acciones posibles y límites |
| --- | --- |
| Proyecto o barra de estado | Copiar ruta del proyecto, abrir otra carpeta, explorar archivos, ir a Git o Espacios |
| Navegación y pestañas | Abrir el destino indicado, cambiar de pestaña, separar el panel y devolverlo |
| Historial | Mantener las opciones propias del proyecto y la conversación. El fondo da acceso al filtro y a crear un chat |
| Burbuja o respuesta | Copiar el mensaje, insertarlo en el borrador, exportar y continuar en una rama cuando esté disponible |
| Sugerencia, tarjeta de herramienta o cambios | Insertar texto sin enviarlo, desplegar detalle o resumen |
| Archivos y pestañas del editor | Abrir, copiar nombre y ruta, plegar o desplegar carpeta, cerrar pestaña respetando el aviso de edición pendiente |
| Lista, árbol o tabla | Copiar celda y fila visible, seleccionar el elemento bajo el puntero. Una zona vacía nunca hereda el último elemento |
| Propuesta, llamada o herramienta | Copiar identificador de cambio, ver detalle o esquema |
| Git, mapa y procesos | Abrir fila de Git, copiar referencia de commit, consultar registro del proceso |
| Espacio o worktree | Copiar ruta exacta, explorar carpeta, consultar estado o abrir la copia en el IDE |
| Perfil, modelo o recibo | Seleccionar perfil o modelo, examinar recibo y alternar JSON |
| Campo de texto | Conservar las acciones de edición y selección de Qt. Las contraseñas usan exclusivamente su menú nativo |
| Diálogos | Mantener acciones locales de texto, filas, foco y pestañas. Ninguna acción confirma operaciones ni sale del diálogo |
| Ventanas del sistema y menús abiertos | Respetar el comportamiento de la plataforma |

Abrir el menú no ejecuta operaciones, no aplica cambios, no borra archivos y
no envía mensajes. Una fila eliminada durante una actualización deja de ser
un destino válido. Los botones ocultos o bloqueados conservan su restricción.
