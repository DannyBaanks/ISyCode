# Permisos de un chat en Flow

En el chat donde quieres trabajar, selecciona Flow y escribe `/permissions`.
Revisa la carpeta indicada y elige **Activar acceso completo**. Esc cancela.
La barra muestra **Flow · Total** mientras está activo.

- `/permissions status` consulta el estado de ese chat.
- `/permissions off` desactiva el acceso. Si hay un turno en curso, detenlo primero.
- `/permissions full` abre la confirmación si está desactivado.

El modelo podrá leer la memoria local del proyecto, incluidos los temas y
grafos. Los resultados pueden llegar al proveedor seleccionado. También podrá
aplicar lotes de ediciones en la carpeta principal y crear commits locales
de rutas concretas, incluso con cambios que ya tenías antes del turno.
Revisa tus cambios antes de activarlo.

Las operaciones de ISyCode para escribir o borrar memoria, publicar y cambiar
permisos conservan sus controles. Flow permite ejecutar comandos con tus
permisos del sistema y acceso a la red. La terminal puede realizar acciones
fuera de esos controles. Usa Flow solo en proyectos de confianza.

Otro chat empieza sin esta autorización. Se pierde al vaciar o volver a
cargar la conversación, cambiar la política o cerrar la aplicación.
Desactivarla no revierte cambios ya hechos.
