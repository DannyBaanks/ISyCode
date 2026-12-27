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

## Superficies compartidas

- La barra de proyecto, el estado, la navegación lateral y las pestañas de los grupos tienen destinos propios. La vista Código + chat combina varios paneles.
- Los diálogos incluyen búsqueda rápida y paleta, consumo de tokens, revisión de cambios, Bash y salida privada, importación de claves, alta de herramientas, servidores y skills, detalles de llamadas y creación de worktrees.
- Git añade edición, commit, comparación, descarga, escaneo, creación, composición, confirmación y fusión. También hay avisos y selectores del sistema operativo.
- Antes de esta intervención, los proyectos y chats guardados de la barra lateral y el árbol de archivos tenían menús propios. Los campos de texto utilizaban la edición de Qt. Las burbujas ofrecían acciones en el botón de más opciones.
