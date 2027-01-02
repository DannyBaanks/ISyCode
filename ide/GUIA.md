```bash
/home/danny/.local/bin/isycode-ide /ruta/al/proyecto
```

## GUS en la conversación principal

1. Abre un proyecto y activa **GUS** junto a Plan y Coder. El botón recuerda tu preferencia. El proveedor y el ID de modelo del chat identifican al coordinador. Puedes cambiarlos antes del siguiente turno.
2. Escribe el objetivo. Para un encargo, GUS propone de una a tres tareas. También puede pedir una aclaración. Cada tarjeta muestra la tarea, el modo, los límites y el destino del informe.
3. Elige **Proveedor** e **ID del modelo** para esa tarea y pulsa **Aceptar y enviar**. El selector usa las conexiones configuradas y los modelos descubiertos. Si falta uno, descúbrelo en Conexiones antes del turno. **Rechazar** descarta solo ese encargo. Cada decisión vale una vez, incluso con permisos automáticos.
4. Abre **Tareas** con Ctrl+6. Puedes filtrar por estado, leer la entrega, volver al chat o detener todo el turno. La vista GUS conserva el mantenedor en **Mantenimiento**.

En Plan todos los subagentes trabajan en Plan. En Coder solo el primero puede modificar el proyecto. Los cambios que necesiten permiso se consultan aparte. Cada subagente tiene una sesión propia en la carpeta del proyecto, con límites de 12 pasos, 300 segundos y 64 000 tokens según el uso informado. No puede delegar, controlar el navegador ni manejar el iPhone. El coordinador recibe hasta 6 000 caracteres del resultado de cada subagente. Revisa el encargo y el proveedor antes de compartir datos.

Con **/movil todo** puedes consultar el tablero desde el iPhone. Con **/movil** solo puedes responder solicitudes del chat compartido. Si respondes desde la PC, el teléfono deja de aceptar esa misma solicitud.

## Inicio rápido (30 segundos)

1. **Abrir proyecto:** inicia ISyCode IDE con `/ruta/al/proyecto`.
2. **Configurar conexión:** abre **Proveedor / Conexión** con `Ctrl+Shift+P`.
3. **Validar acceso:** pulsa **Descubrir modelos**, elige uno, pulsa **Guardar conexión** y después **Probar modelo**.
4. **Empezar:** elige el modelo en la barra superior y escribe tu primer mensaje.

La GUI Qt ya se abrió y capturó con proyectos de prueba en modo offscreen.
El AppImage también arrancó y comprobó Qt y namespaces con un proyecto temporal.
La generación con cuentas reales sigue NOT_DEMONSTRATED.
El AppImage está instalado con launcher e icono propios. Busca **ISyCode IDE**
en el menú de Ubuntu. También existe el entorno editable `.venv` de este checkout.

# ISyCode IDE — guía de uso

## ISyMCP y aprobaciones en el chat

En **ISyCo → ISyMCP**, **Iniciar Hub** ejecuta `isymcp panel start` para levantar
el panel local en el puerto 8798. **Abrir Hub** lo abre en el navegador.
**Conectar túnel** ejecuta `isymcp tunnel connect` con el perfil configurado y
consulta `isymcp tunnel status`. El indicador del puerto solo refleja el panel local.

Junto a Plan y Coder, abre **Normal** antes de enviar un mensaje para elegir cómo
responder a las solicitudes del agente. Puedes cambiar de modo entre turnos.

- **Normal** respeta los permisos guardados para comandos concretos.
- **Preguntar siempre** ignora esos permisos y pide cada aprobación del agente.
- **Catálogo** añade a Normal la aprobación de búsquedas de herramientas MCP, que consumen contexto.
- **Permitir siempre** requiere confirmar una alerta. Durante esa conversación
  aprueba las solicitudes del agente, incluidos cambios y borrados de archivos,
  comandos permitidos y envío de memoria al proveedor. El selector muestra **⚠ Auto**.

Al abrir otra conversación, cambiar de proyecto o reiniciar, se vuelve a Normal.
Los modos conservan las restricciones de Plan, las políticas del proyecto y el aislamiento
de comandos. Las acciones manuales de otros paneles conservan sus propios diálogos.
En cada actividad del chat, **Detalles** muestra los argumentos y el resultado disponible.

## Regla de oro

Configurar un **Proveedor / Conexión** no demuestra que esté conectado. Consulta su catálogo
y revisa el resultado. Las claves nuevas usan keyring o memoria de la sesión;
no se guardan en un nuevo JSON sin cifrar.

## Instalar y abrir

En este host ya se instaló `/home/danny/.local/bin/isycode-ide`, con entrada
`/home/danny/.local/share/applications/isycode-ide.desktop`. La ruta y SHA-256 del AppImage instalado están en
`/home/danny/Development/ISyCode-IDE/docs/verification/package-manifest.json`.
El launcher usa extracción para funcionar sin FUSE. Conserva esa carpeta del
paquete mientras uses el launcher. Su self-check, TUI/help y accounts/help
terminaron con exit 0; evidencia con SHA-256 en `docs/verification/`.

Para instalar otro build sin sustituir archivos existentes:

```bash
.venv/bin/python packaging/install_ide.py /ruta/al/ISyCode-IDE-x86_64.AppImage --name isycode-ide-nuevo
```


Desde `/home/danny/Development/ISyCode-IDE`, crea un entorno propio e instala
la distribución `isycode-ide` con el extra `ui`. No instala el comando `isycode`
de la TUI oficial. Se conservan `isyvm` e `isycode-app` como alias de compatibilidad.

Comandos de preparación ejecutados desde este checkout:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --disable-pip-version-check -e '.[ui,browser]'
```

`venv` terminó sin salida (exit 0). Extracto de la salida real de instalación:

```text
Successfully built isycode-ide
```

La instalación terminó con exit 0. Su salida completa y SHA-256 se conservan
en `.superpowers/sdd/2026-10-10-isycode-ide/install.log` y `installation.json`.
Las capturas reales de Qt se conservan en `docs/verification/qt-release-final/` y
`docs/verification/qt-hidpi-final/`;
usan archivos ficticios y se distinguen de los mockups de diseño.

## Configurar un Proveedor / Conexión

1. Abre **Proveedor / Conexión** desde el menú o `Ctrl+Shift+P`.
2. Elige OpenAI, Anthropic, Google, un servicio compatible o uno local.
3. Introduce un nombre, el endpoint y el método de autenticación.
4. Introduce la clave si corresponde. No pegues tokens OAuth en este campo.
5. Pulsa **Descubrir modelos**, o escribe el identificador manualmente.
6. Pulsa **Guardar conexión** y selecciónala en la barra superior.
7. Pulsa **Probar modelo** antes de enviar el primer mensaje.

El botón ▷ de la caja de texto hace la misma prueba con el modelo elegido.

Anthropic adapta la opción de temperatura a la firma del SDK instalado. Si
el SDK no la admite, se usa su valor por defecto. Las peticiones API no siguen
redirecciones con la clave; configura directamente el endpoint correcto.

**Descubrir modelos** usa el borrador del formulario sin guardarlo ni enviar
un prompt. El servicio local debe estar iniciado. La consulta no demuestra
generación, límites de contexto ni compatibilidad con herramientas.

Dejar la clave vacía al editar conserva la existente. La pantalla indica
keyring, memoria de sesión o ausencia de clave. Si indica memoria, tendrás
que introducirla de nuevo al reiniciar. Importar `auth.json` copia solo
registros API; no configura automáticamente los endpoints ni importa OAuth.

### Effort: cuánto piensa el modelo

Junto al modelo, en la caja de texto, hay una luna si ese modelo deja elegir su effort.
Al pulsarla se abre el selector: cada parada del camino es un nivel que publica el
proveedor. Más arriba el modelo piensa más, tarda más y gasta más tokens. Bajo el
horizonte es **Automático**: no se manda nada y decide el proveedor. El anillo marca el
nivel que el proveedor dice usar por defecto.

Se mueve con el mouse, con las flechas, **Inicio** y **Fin**, o sin abrirlo con `Alt+.` y
`Alt+,`. Cada modelo guarda el suyo y vale desde el siguiente turno. También está en la
pestaña **Modelo**.

El IDE no trae una lista de niveles. Los lee de donde cada proveedor los publica y los
guarda en `model_efforts.json`; la flecha circular del selector vuelve a preguntar.

| Proveedor | De dónde salen | ¿Dice cuál usa por defecto? |
| --- | --- | --- |
| ChatGPT (Codex) | `model/list` del CLI oficial | Sí |
| Claude (Claude Code) | saludo del CLI oficial, sin iniciar un turno | No |
| Anthropic API | `/v1/models` | No |
| OpenRouter, xAI, DeepSeek, Venice | su lista de modelos | Sí |
| Mistral, Vercel AI Gateway | su lista de modelos | No |
| Ollama 0.34.3 o posterior | `/api/show`, modelo por modelo | Sí |
| LM Studio | su lista propia, `/api/v1/models` | Sí |

La API de OpenAI, Groq, Gemini, Kimi, Cerebras, Hugging Face, Fireworks y Together no
documentan los niveles en su lista. NVIDIA, Z.AI, Nebius, OpenCode Go, SPUR, Adaption, UTIM
y FreeLLMAPI tampoco constan. Con ellos la luna no aparece, salvo que su lista los traiga
en alguna de las formas anteriores. Si conoces el nivel por su documentación, escríbelo en
la pestaña **Modelo**: se manda tal cual y la luna aparece para poder quitarlo.

Si el proveedor retira el nivel que tenías, el modelo vuelve a **Automático** y la luna
queda en amarillo con la explicación. Si rechaza un nivel, el error lo nombra.

### Traer claves de otros programas

En **Conexiones**, **Traer claves de otros programas…** muestra dos listas: los
programas de esta computadora (OpenISy, ISyCode terminal, opencode, Kilo Code,
Crush, Qwen Code, Pi, ISyMotron, Codex y Claude Code) y los proveedores que cada
uno tiene. Solo se ven nombres. Al pulsar **Traer claves**, las de los
proveedores marcados se copian al llavero del sistema: si ya tienes esa conexión
se actualiza su clave; si no, se crea con un modelo que el proveedor ofrece. Las
sesiones con cuenta (OAuth) no son claves y no se copian.

### Cuando el proveedor falla

El error dice la causa: límite de uso, saldo, clave, permiso, modelo que ya no
existe o conversación que no cabe. Un límite de uso, una caída del servidor, un
corte de red o un timeout se reconectan solos durante tres minutos desde el
primer fallo: cada 5 s hasta los 30 s, cada 10 s hasta 1:30 y cada 30 s hasta
3:00. Si el proveedor pide esperar más (retry-after), se respeta y nunca se
reintenta antes. La espera muestra intento, cuenta atrás y cuánto queda de
reconexión; **Detener** cancela de verdad y **Reintentar ya** salta la espera
solo cuando el proveedor no la pidió. Solo se reintenta la llamada que falló:
las herramientas ya hechas no se repiten y lo ya escrito se conserva. Clave
inválida, saldo, permiso, modelo inexistente y petición inválida no se
reintentan: fallan rápido con su causa.

Algunos proveedores (Adaption) limitan los tokens por minuto de toda la cuenta,
entre todos sus modelos: cambiar de modelo dentro del mismo proveedor no lo
evita, porque cada paso reenvía la conversación completa. Cuando el IDE recibe
ese aviso aprende el tope, espacia los pasos, acorta los resultados viejos de
herramientas y muestra una estimación de los tok/min que él mismo envió. Si la
reconexión se agota, la tarjeta ofrece reintentar el mismo modelo continuando
el turno, compactar el contexto y reintentar, o cambiar de proveedor. Nunca se
acorta lo que escribiste tú.

### Actualizar el IDE

**Ajustes → Actualizar ISyCode IDE** busca cambios para la copia desde la que
corre este IDE (no la terminal), los enseña y solo los instala si aceptas. Si esa
copia tiene commits propios se conservan con un commit de unión. Al terminar
ofrece reabrir el IDE.

## ISyMem e ISyMCP desde el agente

El agente tiene dos órdenes propias. `isymem` recuerda, lee, anota y guarda en el mismo
banco que usan tus otros agentes, con el programa `isymem` instalado; si no está, lee el
banco directo. `isymcp` busca una herramienta en el Hub, enseña qué pide y la usa. Leer va
libre o con el permiso de memoria de esa conversación; escribir, cerrar y cada herramienta
del Hub piden tu aprobación. Si nombras uno de tus sistemas en el mensaje, el agente recibe
una línea que le recuerda cuál es y con qué orden se usa.

## Contador de tokens

Dentro de la caja, entre las cifras, una onda azul muestra lo que el modelo escribe en
los últimos 12 segundos; el borde de arriba se ondula con la misma velocidad. A la izquierda, el contexto ocupado y la ventana del modelo; a la
derecha, la velocidad y el total de la conversación con su costo. Un clic abre el
detalle por modelo. `~` es una estimación local, `≥` dice que alguna respuesta llegó
sin conteo del proveedor, y el precio sale solo cuando se conoce. La barra de abajo
se pone amarilla al 60 % y roja al 85 %. Sin un turno en marcha no se mueve nada.

La ventana y los precios salen de la lista del proveedor, que se lee al descubrir
sus modelos. En **Modelo** puedes fijar los tuyos: lo que dejes sin definir usa lo
que dice el proveedor.

## Conversaciones

La navegación izquierda abre pantallas completas. **Conversación** conserva
chat al centro, proyecto/conversaciones a la izquierda y Editor/Cambios/Diff a
la derecha. **Código + chat** amplía el editor y coloca el mismo chat en una
columna compacta. Los botones superiores o `Ctrl+1` / `Ctrl+2` cambian la vista
sin crear otra sesión ni vaciar el borrador. Cada vista recuerda el reparto que
ajustes al arrastrar el separador durante la sesión. En ventanas pequeñas la
navegación usa iconos con ayuda al pasar el puntero. En **Código + chat**,
**Archivos** o `Ctrl+B` recuperan el árbol cuando se pliega. **Ideas** reúne
las sugerencias de la pantalla inicial cuando falta espacio.

### El panel de la derecha

**Navegador**, **iPhone** y **Terminal** viven a la derecha, junto al chat. Pulsa
su icono o usa `Ctrl+3`, `Ctrl+4` y `Ctrl+5`; el mismo icono lo cierra, igual que
`Ctrl+Shift+B`. Arrastra el borde para darle más espacio: recuerda el ancho y la
última herramienta. Cuando el agente empieza a usar una, el panel se abre solo y
un puntero morado muestra dónde hace clic y qué escribe. **Tomar control**,
**Detener** y **Revocar permisos** siguen arriba.

### Comandos que corres tú, con aviso al agente

La **Terminal** es tuya: el agente no escribe ni pulsa Enter ahí. Si necesita
algo con `sudo`, te deja el comando y el motivo. **Ponerlo en la terminal** solo
lo escribe; lo revisas, pulsas Enter y, si pide contraseña, la caja la tapa y no
la guarda. Al terminar, el agente recibe el comando, el código de salida y un
resumen de la salida hecho con ISyWatch: entra en su siguiente paso si está
trabajando, o le abre un turno si estaba parado.

Con **Avisar al agente al terminar** también se entera de los comandos que
corres por tu cuenta. La salida de esos solo va si marcas **con la salida**.
Se ocultan claves y tarjetas conocidas, pero revisa antes de compartir una salida.

### Las secciones de la casa

**ISyCo** y **Taller** están siempre a la vista en la barra izquierda.

Usa `Ctrl+K` para buscar **Pruebas**, **Evidencia**, **Herramientas** o un
archivo por nombre. Pulsa Enter para abrir la selección, elige «ventana
aparte» para separar el panel o pulsa Esc para salir. `Ctrl+P` busca archivos
directamente. El prefijo `>` limita cualquiera de las dos búsquedas a acciones.

**Proveedor / Conexión** abre su pantalla mediante `Ctrl+Shift+P`. **Sistema** agrupa estado,
políticas y memoria local. **Ajustes** configura la vista inicial, si se recuerda
la última vista y la fuente del editor; también ofrece migración explícita.
Los paneles siguen pudiendo abrirse en una ventana desde el menú: se mueve el
mismo widget y se devuelve al cerrarla.

La distribución y sus pantallas se capturaron a 1024×768, 1366×768 y
1920×1080, también con escala 2. Las capturas usan datos de ejemplo.

El panel **Conversaciones** permite crear otra o reabrir el historial del
proyecto. La GUI reabre la más reciente al arrancar. La TUI incluida consume
el mismo almacén y muestra el historial de la más reciente. `/sessions` abre
el selector; `/resume <ID>` reabre otra; `/clear` empieza una nueva sin borrar
las anteriores. Al reabrir se restauran el proveedor y modelo guardados. Si la
conexión falta o cambió su protocolo, se bloquea el envío hasta elegir un
reemplazo explícito. Elegirlo enviará el historial a esa conexión.

Los proyectos conservan el orden en que aparecen durante la sesión. Cada chat
nuevo queda al final de su proyecto, incluso si otro recibe una respuesta.
Usa **+** junto al proyecto o **Ctrl+N** en el actual. Verás un borrador al
final de la lista. Se guarda en el historial al enviar el primer mensaje.
El filtro busca por proyecto, título, rama o número de PR. Al limpiarlo se
recuperan los grupos plegados. Pasa el puntero sobre el título para leerlo
completo y consultar la rama. El clic derecho permite renombrar o duplicar.

Puedes cambiar de conversación mientras el agente trabaja. En la interfaz gráfica,
cada proyecto y conversación conserva en memoria su borrador de chat con sus
adjuntos. Vuelve a esa conversación para enviarlos. Si vas a cerrar la
aplicación, copia antes el texto que quieras conservar. **Detener**
cancela la tarea del agente y su petición HTTP. Los turnos fallidos/cancelados
conservan la respuesta parcial. El historial de chat se almacena en SQLite,
separado de las sesiones técnicas del residente.

La TUI se comprobó con el driver local de Textual y un proyecto de prueba:

```bash
isycode-ide tui chat --dir /ruta/al/proyecto
```

## Seleccionar texto en una respuesta larga

En el chat de escritorio, arrastra con el botón izquierdo y, sin soltarlo,
gira la rueda o acerca el puntero al borde superior o inferior del historial.
El texto se desplaza hasta el límite del mensaje en el que empezaste.
Suelta el botón para detener el desplazamiento y pulsa **Ctrl+C** para copiar.

## Acciones con el botón derecho

Haz clic derecho sobre el objeto que quieras usar. Con el teclado, enfoca
un control o selecciona una fila y pulsa **Mayús+F10**. **Esc** cierra el menú.

| Dónde | Qué puedes hacer |
| --- | --- |
| Mensaje o respuesta | Copiar el mensaje completo, exportarlo como Markdown o continuar en un chat nuevo. Si seleccionas texto, **Copiar** toma solo esa parte. |
| Sugerencia | **Insertar en el borrador** la lleva al cuadro de texto sin enviarla. |
| Pestaña del editor | Copiar nombre, ruta completa o relativa. Cerrar la pestaña conserva la confirmación si hay cambios pendientes. |
| Árbol o resultados | Abrir en el editor. En el árbol puedes copiar rutas o plegar una carpeta. |
| Propuestas, recibos y herramientas | Copiar el ID, consultar el JSON de un recibo o ver el detalle de una llamada. |
| Git, procesos y espacios | Abrir un detalle de Git, consultar el registro de un proceso o explorar una carpeta sin cambiar el proyecto. |
| Fondo de un panel | Consultar sus acciones, cambiar de pestaña o abrirlo en ventana aparte. Usa **Devolver al IDE** para reintegrarlo. |
| Barra del proyecto | Copiar la ruta del proyecto, ir a Espacios o abrir la paleta de comandos. |

En las filas con varias acciones, **Opciones del panel** reúne los comandos
generales. Una opción gris depende del mismo control que su botón. Los
campos de contraseña y los selectores del sistema conservan su menú nativo.
Consulta el [inventario de pantallas y acciones](docs/design/clic-derecho.md).

## Animaciones

El IDE usa el faro, la aldea y el gato de ISyCode para enseñar qué está pasando.
Ninguna animación concede un permiso ni prueba un resultado: el texto de estado, las
tarjetas y el diff siguen siendo la referencia.

| Dónde | Qué significa |
| --- | --- |
| Portada | La aldea en la pantalla de inicio. Navideña del 1 de diciembre al 6 de enero. Se detiene a los 45 segundos sin actividad. |
| Bahía del proyecto | Una casa por carpeta. El faro alumbra la que toca el agente. Una ventana se enciende solo cuando un cambio quedó aplicado ahí, y se apaga con una conversación nueva. |
| Líneas que vuelan | Un cambio aprobado va a su casa cuando de verdad se aplicó. Uno rechazado cae y desaparece. |
| Gato | Camina mientras espera al modelo, olfatea al leer, teclea al escribir, corre con un comando, levanta la pata si espera tu permiso y duerme en reposo. Se ondula y dice `RAM 91%` o `CPU 97%` cuando tu PC da un salto de memoria o procesador, o casi se queda sin ella. |
| Luna del effort | Sube y se llena con el nivel elegido, y el mar se agita: más arriba piensa, tarda y gasta más. |
| Marea | El borde de la caja de texto sube con el texto que llega del modelo. Quieto significa que no llega nada. |
| Haz | Al abrir otra carpeta con **Ctrl+O** puede aparecer un barrido visual. El selector de proyectos y los chats cambian directamente. La bahía muestra las carpetas existentes, incluida `native` cuando forma parte del proyecto. |
| Constelación | En **Pruebas**, una estrella por prueba y una constelación por archivo; roja si falló. Lee salidas de pytest y unittest. Con otras no aparece. Pasados 400 resultados muestra todos los fallos y una muestra del resto. |

En **Ajustes → Animaciones** eliges **Según tu sistema**, **Completas**, **Sin
movimiento** (los mismos dibujos, quietos) o **Apagadas**. La primera respeta la opción
de reducir movimiento del sistema operativo con Qt 6.12 o posterior.

Todas comparten un reloj (`ui/motion.py`). Se detiene cuando nada se mueve y cuando la
ventana se minimiza, se oculta o pierde el foco. Si la máquina va lenta, dibuja menos
cuadros. En ventanas bajas o angostas la bahía cede su lugar a la conversación. Para ver
la otra temporada, arranca con `ISYCODE_SEASON=on` u `off`.

## Migrar desde IsyVM

La migración es explícita, aditiva y conserva los archivos antiguos. No copia
claves, permisos de comandos ni tokens de suscripciones. Los conflictos dejan
los datos de destino intactos y aparecen en el resultado y el manifiesto.

Migración comprobada con orígenes y conflictos de prueba:

```bash
isycode-ide migrate
isycode-ide migrate --project /ruta/al/proyecto
```

El primero importa metadatos de proveedores de `~/.isyvm/config.yaml`. El segundo
copia modo, TODO, planes e historial técnico conocido de `.isyvm` al nuevo
`.isycode-ide`. El residente antiguo no se transforma en una conversación.
Cada archivo importado queda registrado con su SHA-256.

Estado global: `~/.isycode-ide`; proyecto: `.isycode-ide`; keyring: `isycode-ide`.
`ISYCODE_IDE_HOME` permite seleccionar otro estado global.

## Herramientas y cambios

### Crear una herramienta con GUS

1. Elige conexión y modelo en el chat. Abre **Taller → Herramientas →
   Activar o desactivar herramientas → Añadir herramienta**.
2. Cuéntale a GUS qué quieres conseguir. Por ejemplo, «Quiero listar mis cinco
   ejecuciones recientes de CI con gh». Solo los mensajes de este diálogo se
   envían al modelo para diseñar la herramienta. También puedes escribirla a mano.
3. Pulsa **Usar propuesta** y revisa los campos. Para MCP, **Buscar en ISyMCP**
   consulta el catálogo. Selecciona un servidor local para insertar una llamada.
   **Consultar esquema MCP** muestra los parámetros. Completa el objeto de
   argumentos antes de guardar. Ejemplo de formato:
   `{"server":"nombre","tool":"operacion","arguments":{}}`.
4. **Guardar herramienta** crea una receta fija con prefijo `local_` en el
   estado privado del IDE para este proyecto. Podrás pedirla en Coder, desactivarla
   en la tabla y revisar el comando con doble clic. La descripción se ofrece al
   modelo. No guardes secretos. Una receta MCP invoca un servidor existente,
   no publica un servidor nuevo en el Hub.

### Bash y GitHub Actions

**bash** ejecuta un comando en la carpeta real del proyecto, como tu terminal:
con tu entorno, tu red, git y gh. Solo está en Coder. Cada llamada abre un
proceso nuevo, así que los alias y los cambios de carpeta no pasan a la
siguiente. Sus cambios son inmediatos y el límite es 120 segundos. Antes se
llamaba host_bash: si lo tenías apagado en un proyecto, sigue apagado.

**isycode_github_ci** consulta Actions con la misma sesión de gh que la pestaña
Git. Usa origin para listar ejecuciones y un identificador para consultar
trabajos o registros fallidos.

Cada comando te pide permiso, y antes de mandar al modelo lo que imprimió te lo
enseña, porque puede traer datos privados. Rechazar la salida no deshace el
comando. La única excepción la activas tú: en **Auto**, el aviso de Bash trae el
interruptor **Permitir Bash automáticamente durante esta conversación**. Con él,
los comandos corren sin otro aviso y su salida, igual que la de Actions, va
directo al modelo. **Ejecutar una vez** autoriza solo la llamada mostrada. El
permiso se borra al iniciar o reanudar otra conversación, al cambiar de proyecto
o al cerrar el IDE.

La tarjeta de cada comando muestra el final de su salida. **Detalles** abre la
consola completa, con sus colores, y la evidencia: quién lo pidió, dónde corrió,
cuánto tardó, con qué permiso y si la salida se mandó al modelo. **Ver JSON**
muestra los datos originales.

Los commits y PR que hace el agente van firmados como ISyCode IDE, y el botón
**Crear PR…** agrega la misma firma al texto, donde puedes quitarla.

La pestaña Git reconoce lo que sube el agente. Después de un push, un PR o un
merge hecho con Bash, vuelve a leer la carpeta y consulta GitHub. Lo que hiciste
en otra terminal lo reconoce al volver a abrir la pestaña. **Por subir** cuenta
solo los commits que todavía no están en tu rama de GitHub ni en la principal.

### Catálogo del proyecto

En **Herramientas → Activar o desactivar herramientas**, los switches guardan la configuración
del proyecto. El agente consulta esa configuración al ofrecer herramientas al
modelo y antes de ejecutarlas. Desactivar una escritura mientras espera tu
aprobación bloquea su aplicación. Los switches afectan al agente; el botón
**Guardar** del editor es una acción explícita de la persona y consulta la
política y el hash de origen.

En CODER, `write` y `edit` preparan primero una propuesta de texto UTF-8
(hasta 2 MB). La tarjeta del chat muestra el diff y la base SHA-256:

1. Revisa la ruta y el cambio completo.
2. Pulsa **Aprobar una vez** o **Rechazar**. La TUI incluida muestra un modal
   equivalente; Esc rechaza.
3. Consulta el resultado de la herramienta: aprobar no garantiza aplicar.
   Un archivo cambiado desde el preview produce una propuesta obsoleta.
4. El panel **Cambios** conserva diff, base y estado después del turno.

Cada escritura de archivo es atómica. Los cambios de comandos se agrupan en un
Changeset con hasta 100 archivos y 10 MB. Se comprueban todas sus bases antes
de escribir, pero un fallo de disco intermedio puede dejar una aplicación parcial.
El journal conserva los recibos. **Preparar recuperación** muestra otro diff
para devolver archivos existentes a su contenido anterior; exige aprobación.
Los archivos nuevos se conservan, nunca se borran como recuperación automática.
Una propuesta pendiente no se aplica automáticamente al reiniciar.

Si el editor detecta que otro proceso modificó el archivo, conserva el texto
sin guardar y bloquea el guardado obsoleto. Conserva tu borrador antes de volver
a abrir el archivo. El agente no puede acceder a `.git`, `.isyvm` o
`.isycode-ide` mediante las herramientas de archivos.

`python` legado está **no disponible**. Usa `run_command` con una lista argv,
o abre **Pruebas**, revisa el comando sugerido o escribe el tuyo y pulsa
**Revisar y ejecutar**. La detección lee los scripts de prueba de
`package.json` sin ejecutarlos. Si hay varios, elige uno en la lista.
Por ejemplo, `npm run test:e2e` solo se sugiere si el proyecto lo declara.
Esto no instala dependencias ni abre un navegador. Cambiar de panel conserva
tu edición. Al cambiar de carpeta se separan los comandos y la salida.

**Falló** indica una ejecución fallida. **Sin casos** significa que la
herramienta informó que no encontró pruebas. **Pruebas sin verificar** indica
que falta un resumen reconocible. En **Evidencia → Recibos** puedes consultar
los últimos 100 recibos de comandos del proyecto, incluso al reabrir el IDE.
Los textos largos muestran una vista parcial. Los originales quedan en
`.isycode-ide/commands/`. Un código de salida cero por sí solo no verifica la suite.

El perfil obligatorio usa bwrap, namespaces Linux, red separada, entorno limpio
y copia en tmpfs. Si las capacidades fallan, no se ejecuta en el host.

**Permitir siempre este comando** guarda un permiso exacto por proyecto:
ejecutable y hash, argv, cwd y hash del perfil. Se revoca desde **Ajustes**.
Cambiar cualquiera de esos campos necesita otra decisión. El permiso no salta
PLAN, policy ni herramientas desactivadas; los archivos modificados en la copia
siempre requieren una aprobación separada. **Detener** termina el proceso aislado.

El perfil inicial monta herramientas de `/usr`; no monta el venv del usuario,
`node_modules`, `.git`, metadatos ni archivos ocultos. Excluye nombres comunes de
credenciales y claves. Eso no detecta secretos pegados en archivos de código:
revisa qué contiene el proyecto antes de ejecutar. Copia máxima: 50 MB/5000
archivos; salida 1 MB; cambios UTF-8 de hasta 2 MB por archivo. No aplica borrados,
binarios, enlaces ni cambios de permisos. Los límites de memoria/CPU son por
proceso; RLIMIT_NPROC es un techo de 4096 hilos por UID, no una cuota de cgroup
del comando. El kernel se comparte con el host.

El verificador disponible inspecciona contratos internos del IDE (`all`,
`sandbox_interp`, `cpu`); no ejecuta pruebas del proyecto. Añadir integraciones
personalizadas sigue pendiente de un adaptador ejecutable; registrar un JSON
Schema no crea una herramienta funcional.

Los controles de aprobación, rechazo, base obsoleta, permiso permanente,
recuperación parcial y persistencia se probaron con proyectos de prueba.
Los recibos indican ejecución y aplicación; no prueban que el código sea correcto.

## Administrador de espacios

Abre **Espacios** debajo de **Procesos** en la barra izquierda. La medición
empieza al entrar. Puedes detenerla o volver a medir. Se ejecuta en tu equipo
con Git y GNU du, sin consultar el remoto. La comparación usa la última
referencia local disponible de la rama principal, que aparece junto al commit.

- **Proyecto y copias** muestra la carpeta principal, los espacios registrados
  por Git, las rutas ausentes y las copias vecinas que apuntan al mismo
  registro sin tener entrada propia. **Otra carpeta…** permite medir otro
  repositorio sin cambiar de conversación. Si no hay Git, mide solo la carpeta.
- **Instalación y datos** muestra los archivos de la aplicación y el estado
  global. En una instalación local como la de Linux, abre la carpeta de la
  aplicación para desglosar entornos, repositorios, copias previas y respaldos.
  El estado de cada proyecto está dentro de su carpeta oculta `.isycode-ide`.
- Busca por nombre, ruta, rama o estado. Selecciona una fila para ver la ruta
  completa. En **Contenido** haz doble clic para bajar un nivel y usa **Subir**
  para volver. El trazo bajo cada tamaño indica la proporción de la carpeta.
  **Copiar ruta** copia la selección y **Abrir carpeta** la revela en el explorador.
- **Git y procesos** detalla los cambios locales, los archivos ignorados y
  los procesos visibles en Linux durante la medición. También se comprueba
  la actividad de los agentes del IDE. Una captura sin actividad no garantiza
  que nadie use esa carpeta.

El tamaño indica bloques ocupados en disco. Incluye ocultos y cachés. No
sigue enlaces simbólicos ni cruza a otros sistemas de archivos. Las mediciones
incompletas se señalan como parciales. Los bytes compartidos entre copias
pueden contarse más de una vez. **Libre en disco** corresponde al volumen
de la carpeta medida. El total de espacios aptos es una estimación.

**Integrado** significa que la referencia indicada contiene el commit.
Busca **Apto** para localizar las copias auxiliares que además están limpias
y sin bloqueos. Las carpetas activas, huérfanas, con cambios, ignorados o
incertidumbre quedan protegidas en este administrador. Selecciona una copia,
comprueba su contenido y elige **Revisar y retirar espacio…**. Para confirmar,
escribe el nombre exacto. Se vuelve a comprobar el estado antes de pedir a
Git que quite esa carpeta completa. La operación no pasa por la papelera.
La rama se conserva. Nunca se fuerza la retirada desde este administrador.

### Cambios al recuperar una conversación

Cada turno con propuestas muestra un resumen. **Detalles** permite ver
qué se aplicó, rechazó o canceló y los archivos correspondientes. Usa
**Ver cambio** para abrir la propuesta exacta con sus diferencias guardadas.
Si el registro falta, se indica en la ventana.

## GitHub y carpetas locales

La vista **Git** trabaja con la sesión de GitHub CLI (`gh`) de esta PC. No consulta nada
hasta que pulsas **Conectar con GitHub**; si dejas marcada la casilla, se conecta sola al abrirla. Muestra la cuenta de gh
en uso y permite cambiarla si hay varias. No lee, copia ni exporta tokens de gh.

### Encontrar tus carpetas

Al conectar, o con **Buscar otra vez**, eliges en qué carpetas se puede buscar. Dentro de ellas
se leen nombres de carpetas y el archivo `config` de cada Git, para saber a qué repositorio
apunta su remoto. No se abre tu código, no se siguen enlaces simbólicos ni `include` de Git y se
omiten carpetas ocultas y dependencias (`node_modules`, entornos…). La lista queda en
`~/.isycode-ide/github-map.json`. **Quitar permiso** la borra. También puedes vincular a mano
una carpeta que esté en otro sitio. Una carpeta vinculada que ya no existe se cambia por la
encontrada; si no hay reemplazo, el vínculo se conserva.

Los estados junto a cada repositorio (↑ por subir, ↓ por traer, Δ sin commit) salen de tu copia sin
usar la red. Una ↓ sin número significa que GitHub tiene en la rama principal un commit que tu carpeta
aún no conoce. **Traer novedades** actualiza solo esa referencia remota: tus archivos y tus ramas quedan
igual.

Al abrir la vista ves lo último que viste: la bandeja, los repositorios, su CI y el estado de tus carpetas.
Mientras tanto se pregunta a GitHub quién eres y qué cambió. De los repositorios solo se piden los que
cambiaron, y de las carpetas solo se leen las que se movieron o llevan más de 5 minutos sin leerse. Hasta que
gh confirma la cuenta no se puede abrir nada; si la cuenta es otra, lo anterior se quita de la pantalla. Ese
resumen queda en `~/.isycode-ide/`, solo para tu usuario, sin tokens ni registros de CI.

### Qué se puede hacer

- **Inicio**: tu año de contribuciones, lo que espera tu revisión, tus PRs, issues, CI en rojo, avisos sin
  leer y carpetas con algo pendiente. Los avisos solo se leen; no se marcan como vistos.
- **Repositorio**: PRs, issues, ejecuciones de CI, commits, versiones y README. Se muestran los
  más recientes de cada sección, no el total.
- **PR**: conversación, archivos con diferencias y pruebas. Puedes comentar, revisar, unir, unir cuando
  pase el CI, marcar como listo, cerrar o reabrir, y abrirlo en una copia aparte (`carpeta-pr-N`, un worktree)
  sin tocar tu carpeta.
- **CI**: elige un trabajo y ve sus pasos, como en la página de Actions. Cada paso se abre con lo que
  imprimió, y el que falló se abre solo. Mientras corre, los pasos se actualizan cada 6 segundos, con su reloj y
  un avance estimado por la última vez que pasó. GitHub entrega la salida cuando termina el trabajo. Desde las
  pruebas de un PR, un clic abre ese trabajo. Se muestran las últimas 400 líneas de cada paso. Puedes repetir lo que falló o
  detener una ejecución.
- **Crear**: issues y PRs. Para un PR primero se sube tu rama.
- **Carpeta**: clonar, subir la rama, comprobar el remoto, ver diferencias y bajar cambios.
- **Crear commit…**: aparece en cualquier carpeta con cambios, sin tener que abrirla en el IDE. La ventana ya trae
  los archivos marcados, su diff y un nombre. Tú revisas, cambias el nombre si quieres y eliges **Guardar solo en
  esta PC** o **Commit y subir**. La ventana dice a qué repositorio y rama va, y si suben commits anteriores.
- **Editar archivos…**: en la carpeta abierta en el IDE, un editor pequeño para cambios a mano. Guarda con Ctrl+S.
- **Espacio nuevo…**: otra carpeta con su propia rama (un worktree), desde main al día con GitHub o desde donde
  estás. La carpeta de ahora y sus cambios no se tocan.

Si vuelves a abrir un archivo, verás tu borrador. Para volver a la versión
del disco usa **Recargar** y confirma si quieres descartar tus cambios.
Antes de cambiar de proyecto, guarda con Ctrl+S cada pestaña modificada o
ciérrala descartando los cambios. Al salir o reiniciar puedes guardar todos
los archivos, descartarlos o cancelar el cierre. El editor conserva los finales
de línea CRLF de Windows.

**Dejar de rastrear** solo quita del índice los archivos seleccionados y conserva
las copias en disco. Al forzar una subida con protección, el IDE envía el commit
que revisaste. Si la revisión pierde vigencia, comprueba de nuevo el remoto y
los cambios antes de volver a intentarlo.

El nombre del commit se propone en la PC, con el idioma y los prefijos de los commits anteriores. **Sugerir con IA**
le manda el diff de los archivos marcados y los nombres anteriores al modelo de tu conversación, y trae tres
opciones. Solo lo hace cuando lo pulsas.

La ventana dice qué archivos no entran y por qué: sensibles, enlaces, binarios, de más de 1 MB o preparados solo en
parte. Los archivos nuevos dentro de carpetas ocultas aparecen sin marcar. Lo que ya tenías preparado y no marcaste sigue igual. El IDE no ejecuta los hooks de Git del repositorio
al crear el commit.

#### Mapa

La pestaña **Mapa** dibuja el Git de la carpeta. Eliges algo y sus acciones aparecen abajo.

- **Grafo**: los últimos 400 commits de todas las ramas, con sus líneas. Los cambios sin commit salen arriba. Desde
  cualquier commit puedes abrir un espacio o una rama, ver sus cambios, copiarlo a tu rama o deshacerlo con otro commit.
- **Ramas**: lo que a cada una le falta de main y lo que tiene de más. Git prueba en memoria si entraría limpia o en
  qué archivos choca, sin tocar tus carpetas.
- **Espacios**: todas las carpetas del repositorio y sus cambios sin guardar.
- **Cajón**: cambios que guardaste aparte (stash), con los archivos nuevos incluidos.
- **Commits perdidos**: los que ya no están en ninguna rama y Git todavía conserva. Se rescatan en una rama nueva.

Nada de esto fuerza ni borra commits. Un espacio solo se quita sin cambios pendientes; si tiene archivos que Git
ignora, como `.venv`, la confirmación los nombra porque se van con la carpeta. Una rama solo se borra si todos sus
commits están en otra. Copiar o deshacer un commit pide una carpeta limpia y, si choca, la deja como estaba.

Todo lo que escribe en GitHub o cambia una carpeta pide confirmación y nombra el repositorio, la acción y la
cuenta. Unir un PR queda atado al commit que viste: si cambió, GitHub lo rechaza. Subir usa siempre el mismo
nombre de rama y nunca fuerza. Un clon incompleto se descarta.

Los botones que piden ayuda al agente (arreglar el CI, revisar un PR, resolver un issue) preparan un mensaje en el compositor con el contexto del PR,
issue o fallo. No se envía solo. El texto escrito por otros va delimitado y marcado como datos; aun así,
léelo antes de enviarlo. El texto de GitHub se muestra sin HTML activo ni imágenes remotas.

### Revisar un PR sin mezclar la carpeta local

En **Git → PR → Que ISyCode lo revise**, comprueba el repositorio y el commit
en el borrador. Puedes añadir instrucciones antes o después del bloque. Envíalo
en un turno propio, sin adjuntos. Si modificas el bloque, reinicias el IDE o el
borrador caduca, vuelve a pedir la revisión desde el PR.

El IDE comprueba la punta del PR y compara los dos commits por SHA en GitHub.
La revisión queda fijada a esa versión aunque la rama avance después.
Durante ese turno el modelo solo recibe la solicitud y los datos del PR,
sin historial, árbol local ni herramientas. No se crea otra copia del proyecto.
Las conversaciones normales posteriores vuelven a tener su contexto habitual.

El informe indica cuántos archivos tienen parche completo. La revisión es
**parcial** si faltan parches o se alcanza el límite de 100 000 caracteres
del diff numerado. El IDE muestra las rutas con parches incompletos en el
borrador y prioriza código y pruebas sobre ejemplos y registros generados.
Si el modelo carece de contexto suficiente, el IDE avisa.
El IDE coteja el identificador y el texto de cada cita. Los enlaces de líneas
añadidas llevan al commit revisado y los de líneas retiradas al ancestro común.
Muestra hasta diez hallazgos, descarta duplicados y avisa si ninguno de los
propuestos pudo validarse. Una cita válida acredita la ubicación. Comprueba
el diagnóstico antes de cambiar código. Esta acción no ejecuta pruebas.

Mientras un CI que estás mirando corre, la página se actualiza cada pocos segundos; se detiene al
terminar o al salir de la vista.

### Actualizar una carpeta

1. **Comprobar remoto** descarga objetos y referencias de la rama con upstream; los archivos de trabajo
   siguen intactos. Muestra commits delante y detrás y cambios locales.
2. **Ver diferencias** compara las dos revisiones.
3. **Bajar cambios** enseña cada archivo y si es nuevo, cambia o se borra. Solo **Bajar estos cambios**
   los aplica. Se vuelve a consultar la base y el remoto antes de aplicar. Un cambio
   desde el preview requiere otra revisión.

El Pull usa avance directo (`--ff-only`), sin reset, stash, rebase, cambio
automático de rama, push o limpieza. Cambios locales, divergencia, conflictos,
HEAD separado, historia shallow y upstream ausente bloquean el pull automático.
También se bloquea si una adición del remoto coincide con contenido local
ignorado. Se conservan sus bytes; la operación usa `--no-overwrite-ignore`.
Filtros Git personalizados/LFS, URLs reescritas, submódulos y metadatos privados
versionados requieren revisión manual en esta versión. Los hooks de Git se
deshabilitan en las operaciones del panel, también al subir (`pre-push` no corre);
no cambia la configuración global.

El agente y las operaciones Git del panel esperan mutuamente dentro de esta
ventana. Otros programas pueden cambiar la carpeta; las guardas vuelven a
comprobar su base, sin prometer exclusión contra procesos externos. Cerrar el IDE
espera a que termine una actualización ya iniciada. Un fallo deja un recibo
`review_required` en `~/.isycode-ide/git-sync/`; conserva la carpeta y revísala
manualmente. Nunca se intenta arreglar un fallo con `reset`.

Las guardas, el avance directo, subir, traer referencias y las copias de PR se prueban con Git real en repos
locales y una frontera de red simulada; las consultas y escrituras de GitHub, con una cuenta inventada. Las capturas de
la vista usan esa cuenta. Comportamiento de CLI: [gh api](https://cli.github.com/manual/gh_api),
[avance directo Git](https://git-scm.com/docs/git-merge).

## Referencia de estados

| Estado | Significado y acción |
|---|---|
| Sin comprobar | Metadatos guardados o borrador modificado; consulta el catálogo. |
| Catálogo consultado | El endpoint respondió; la generación aún no se comprobó. |
| Falta clave | Introduce una clave API o elige un endpoint local sin autenticación. |
| Credenciales rechazadas | Revisa la clave y los permisos en el servicio. |
| Catálogo no soportado | Introduce el modelo manualmente. |
| Tiempo agotado / error de red | Revisa endpoint, red y servidor local. |
| Solo memoria | La clave desaparecerá al cerrar el proceso. |
| Turno activo | Otra GUI/TUI está usando esa conversación. |
| Turno interrumpido | El proceso anterior terminó; puedes iniciar otro turno. |

## Suscripciones ChatGPT, Claude y Grok

1. Abre **Proveedor / Conexión → Suscripciones** y selecciona la cuenta.
2. Elige el CLI oficial instalado y pulsa **Preparar conector**. Se guarda su
   ruta y SHA-256; una actualización requiere volver a prepararlo.
3. Pulsa **Comprobar sesión** o **Iniciar sesión oficial**. ChatGPT muestra un
   botón para abrir su dirección oficial. Claude/Grok abren el navegador mediante
   su CLI. Puedes cancelar la espera.
4. Elige un modelo del catálogo, o escribe su ID cuando no hay catálogo.
5. Pulsa **Guardar conexión** y selecciónala en la barra superior.

Los perfiles viven bajo `~/.isycode-ide/accounts/`, separados de las carpetas
habituales de los CLIs. Se usa el keyring propio de la carpeta Codex. No se
importa el login global ni se modifican las rutas globales del usuario. **Cerrar
sesión del IDE** pide al CLI cerrar solo este perfil. Claude requiere auth
`claude.ai`; un acceso API no se acepta como suscripción. Grok distingue sesión
guardada con fecha válida de servicio verificado; necesita un ID de modelo.

ChatGPT usa el app-server oficial con HTTP y herramientas dinámicas; el peer
se cierra al devolver una solicitud al host. Claude usa modo restringido,
herramientas nativas apagadas y una respuesta estructurada con propuestas;
esa respuesta aparece al completarse, sin simular streaming de tokens. El
transporte de sesión Grok procede del adaptador TUI y depende de un endpoint
sin contrato público estable. No hay fallback a una API de pago.

Para la TUI, usa la misma configuración guardada en la GUI o estos comandos:

```bash
isycode-ide accounts configure codex-subscription
isycode-ide accounts login codex-subscription
isycode-ide tui provider add chatgpt --provider codex-subscription --model auto --auth subscription
isycode-ide tui chat --provider chatgpt --model auto --dir /ruta/al/proyecto
```

`accounts inspect <tipo>` muestra estado sin valores de credenciales;
`accounts logout <tipo>` cierra el perfil. Los tipos son `codex-subscription`,
`claude-subscription` y `grok-subscription`. En pruebas se comprobó el handshake
sin login de Codex y el estado sin sesión de Claude. No se inició OAuth ni se
hizo generación con cuentas reales: **NOT_DEMONSTRATED**. Los CLIs deben
actualizarse manualmente; una versión que cambie el protocolo puede rechazarse.
La procedencia está en `docs/connectors/PROVENANCE.md`.

## Paquete independiente

La carpeta `dist/ide-<fecha>-<id>/` contiene el ejecutable de PyInstaller, un
AppDir y, si se seleccionó appimagetool, el AppImage. Cada build crea una carpeta
nueva y conserva los anteriores. No uses el script histórico `build_appimage.sh`.

```bash
.venv/bin/python packaging/build_ide.py --appimagetool /ruta/a/AppRun --runtime-file /ruta/al/runtime-x86_64
./ISyCode-IDE-x86_64.AppImage /ruta/al/proyecto
```

Si el equipo no tiene FUSE:

```bash
APPIMAGE_EXTRACT_AND_RUN=1 ./ISyCode-IDE-x86_64.AppImage /ruta/al/proyecto
```

`isycode-ide --self-check` comprueba Qt y los namespaces Linux con un proyecto
temporal propio. No consulta cuentas. El paquete requiere Linux x86_64,
`bwrap`, `prlimit` y Python 3 del sistema para el broker de comandos. GitHub
necesita `git` moderno y `gh`; las suscripciones requieren sus CLIs oficiales.
El build se hizo en Ubuntu 24.04; otras distribuciones: NOT_DEMONSTRATED.

## Límites de esta entrega

- El Terminal es manual y usa el host; el aviso al terminar necesita bash. Runtime A restringe rutas por código y
  no ofrece la frontera de aislamiento de los comandos Linux.
- OpenAI, Anthropic, Google y Ollama tienen eventos estructurados. Sus modelos,
  credenciales y compatibilidad real deben comprobarse con la cuenta elegida.
- Las pruebas GitHub usan Git real con red/gh de prueba. Ninguna escribe en
  una cuenta real.
- Las capturas son renders Qt con datos de ejemplo; los PNG de
  `docs/design/mockups/` son las referencias aprobadas. Ninguno demuestra una cuenta.
- MCP externo, Git avanzado y marketplace quedan fuera de v1.

Verificación y límites por capacidad: `docs/verification/README.md`.
Plan aprobado: `docs/superpowers/plans/2026-10-10-isycode-ide.md`.

## Icono y retirada de la instalación antigua

El menú usa una ruta absoluta al PNG del gato neón en
`/home/danny/.local/share/icons/hicolor/256x256/apps/isycode-ide.png`.
La imagen original adjunta coincide byte por byte con `ui/assets/isycode.png`
y con el recurso del AppImage instalado. El instalador crea ahora la entrada
con ese enlace directo, sin depender de que el icono ya esté en la caché.

A petición del usuario se retiraron únicamente la entrada antigua
`/home/danny/.local/share/applications/isycode.desktop` y su ejecutable
`/home/danny/Applications/ISyCode.AppImage`. La TUI `isycode`, las conversaciones,
la configuración y los directorios fuente se conservan. `IsyVM/.git` sigue
respaldando este worktree y no es un programa instalado que deba desinstalarse.

Se actualizaron las cachés del escritorio/iconos. Si una ventana abierta sigue
mostrando el engranaje en el dock, guarda tu trabajo y vuelve a abrir ISyCode IDE.
El manifiesto de retirada y la comprobación real de GNOME/GIO están en
`docs/verification/old-gui-removal-result-20261011.json` y
`icon-desktop-final-20261011.json`; los logs de verificación llevan SHA-256.

## Navegación e iconos de archivos

**Conversación** muestra el chat y el historial del proyecto. El inspector
aparece cuando abres un archivo. **Archivos** muestra el editor grande con
chat compacto a la derecha. Cambiar entre ambas vistas conserva la conversación,
el borrador del mensaje y las ediciones sin guardar.

El explorador, los resultados de búsqueda, la cabecera del editor y las propuestas
usan SVG de vscode-icons para Python, JS, TS, React, Markdown, JSON, YAML, Rust,
Go, C/C++, Java, HTML/CSS, shell, TOML, Docker, Git e imágenes. Carpetas y archivos
desconocidos tienen un icono genérico. La TUI usa etiquetas ASCII literales
en las propuestas y el workspace (`[PY]`, `[JS]`, `[DIR]`, etc.) y en los estados
de herramientas (`[OK]`, `[ERR]`, `[TOOL]`); no requiere Nerd Fonts.

Los recursos originales y sus atribuciones se incluyen en
`ui/assets/vscode-icons/NOTICE.md`, `README.md`, `LICENSE` y `manifest.json`.
El proyecto upstream distingue código MIT, iconos CC BY-SA e iconos de marcas
bajo sus licencias de copyright. Los iconos de navegación son Tabler (MIT),
con licencia y procedencia en `ui/assets/tabler/`. El logo del gato se conserva.

Tras actualizar el ejecutable, guarda tu trabajo y vuelve a abrir ISyCode IDE.

## Progreso del agente y Detener

El indicador bajo el compositor distingue la espera de respuesta del modelo,
la recepción de texto, la recepción de argumentos de una herramienta, su
ejecución y la espera de tu aprobación. Muestra el paso del agente y los segundos
en la fase actual. Si pasan 15 segundos sin otro evento, lo dice explícitamente;
ese aviso no confirma que el modelo esté pensando ni diagnostica un bloqueo.
Solo se muestra el texto que realmente envía el proveedor. La actividad de
razonamiento del proveedor puede actualizar el estado, pero no se presenta su
razonamiento privado como respuesta.

**Detener** solicita cancelación una sola vez y cambia a **Deteniendo el agente**.
La herramienta interrumpida muestra **detenida** y el historial conserva la
respuesta parcial. El compositor se habilita cuando acaba la cancelación.

Las búsquedas `glob` recorren directorios por partes, no siguen enlaces a
directorios y excluyen los metadatos del host. Tienen un máximo de 20 000
entradas inspeccionadas, 200 coincidencias, 12 KB de salida y 10 segundos.
Al alcanzar un límite devuelven `SEARCH_LIMIT`, no una lista supuestamente
completa. Abre la carpeta concreta del proyecto o pide un patrón más acotado.

Estas correcciones se empaquetaron tras una revisión de sintaxis. La cancelación
en la sesión real de NVIDIA/Nemotron y la regresión visual de esta versión
siguen **NOT_DEMONSTRATED** hasta repetir el recorrido E2E.

## Vista del proyecto para el modelo

Abre una carpeta concreta con **Ctrl+O**. El IDE no permite iniciar el agente
con la carpeta personal completa ni con `/` como proyecto.
El botón **Árbol** de la barra superior (o **Ctrl+B**) permite volver a mostrar
los archivos después de minimizar ese panel, sin cambiar de pantalla.

El contexto inicial incluye una vista de la raíz, sin contenidos de archivos.
La herramienta **project_tree** expande una carpeta mediante una ruta relativa,
como `src`. Devuelve directorios y archivos con tipos ASCII, una versión de la
lista y `next_offset` para pedir otra página. Cada página contiene hasta 60
entradas por defecto (máximo solicitado: 100) y unos 12 000 caracteres de filas.
Si cambia la versión entre páginas, vuelve a solicitar desde offset 0.
`truncated` y `scan_limited` distinguen una página parcial de un límite de lectura.

El árbol lateral y el descubrimiento del agente comparten el filtro: omiten
dependencias, cachés, salidas `build`/`dist`/`target`, metadatos, enlaces y archivos ocultos, salvo `.gitignore`,
`.gitattributes` y `.editorconfig`. Esta vista se reconstruye al consultarla;
no representa un índice congelado ni necesariamente las carpetas expandidas
en tu pantalla. Es una ayuda de contexto, no una nueva frontera de seguridad.
Las políticas y aprobaciones existentes siguen autorizando lecturas, cambios
y comandos. Leer contenido requiere una llamada **read** explícita.

Un **glob** general (`*`, `**` o `**/*`) devuelve la vista de la raíz,
identificada como no recursiva. Los patrones específicos mantienen resultados
acotados. **grep** busca ahora texto literal dentro de un archivo o una carpeta
del proyecto: hasta 30 líneas coincidentes, 12 000 caracteres de resultados y
2 000 archivos revisados. No interpreta expresiones regulares. Archivos binarios,
no UTF-8 o mayores de 1 MB se omiten y se contabilizan; una búsqueda parcial
o con archivos omitidos no demuestra ausencia global de coincidencias.

El buscador lateral trabaja por lotes y muestra si su resultado es una muestra
acotada. En el chat, el descubrimiento aparece como **Árbol del proyecto** con
su número de entradas y estado parcial, sin añadir el JSON a la respuesta del
asistente. Los detalles técnicos siguen disponibles en la tarjeta.
Esta capa de estructura es propia del IDE; no incorpora ni copia RTK.
La integración optativa de RTK para salida de comandos queda pendiente.
La comprobación E2E de esta nueva vista sigue **NOT_DEMONSTRATED**.


## Razonamiento del proveedor y diagnóstico del turno

Al recibir texto en `reasoning_content` o `reasoning`, el chat muestra **Razonamiento del modelo**:
pulsa ese encabezado para desplegarlo. Se actualiza mientras llegan fragmentos y queda separado
de la respuesta y las herramientas. **Copiar** sigue copiando solamente la respuesta.
Si el proveedor no envía ese texto, el IDE mantiene el estado de actividad sin inventarlo.
No se modifica la configuración del proveedor para forzar thinking ni se aumenta max_tokens.
El campo público de streaming aparece en el [ejemplo oficial de NVIDIA](https://build.nvidia.com/nvidia/nemotron-3-ultra-550b-a55b/build).

La vista conserva como máximo 32 KB UTF-8 por turno. El historial privado del proyecto conserva
una copia acotada como evento, incluso en cancelaciones/errores normales. Al reabrir la conversación
se muestra como bloque guardado al final del historial; no se vuelve a enviar como respuesta al modelo.
Un cierre abrupto del proceso puede perder ese evento pendiente. No es evidencia de acciones realizadas.

Una vista completa y vacía significa **sin entradas visibles bajo el filtro del IDE**;
no prueba ausencia de archivos ocultos. Tras tres páginas idénticas dentro del turno,
el host solicita una respuesta final sin herramientas. Los cambios exitosos de archivos/comandos
reinician ese contador. Si el modelo sigue llamando herramientas, se detiene con un código explícito.

| Código | Significado / siguiente paso |
|---|---|
| PROVIDER_TOKEN_LIMIT | Se agotó max_tokens; salida parcial. Revisar límite en la configuración del provider. |
| PROVIDER_TOOL_ARGUMENTS | Argumentos incompletos o inválidos; esa respuesta no se ejecutó. |
| PROVIDER_TIMEOUT | Se agotó el tiempo de espera; se conserva lo recibido. |
| PROVIDER_TRANSPORT | Falló la conexión; se conserva lo recibido. |
| PROVIDER_HTTP_… | Estado HTTP del provider; revisar disponibilidad/configuración. |
| PROVIDER_STREAM_INCOMPLETE | Flujo cortado sin respuesta completa. |
| PROVIDER_EMPTY_ANSWER | El provider terminó sin respuesta textual; el razonamiento no la sustituye. |
| AGENT_REPEATED_DISCOVERY | El modelo insistió en herramientas después de repetir la vista. |
| AGENT_INTERNAL_ERROR | Error interno; el historial guarda fase, paso y ubicaciones de código acotadas. |

Los diagnósticos omiten cuerpos HTTP, credenciales y el texto de excepciones SDK.
Los turnos anteriores a esta versión sólo conservaron el mensaje genérico; su causa terminal
no puede reconstruirse con certeza desde esa captura. No confundir una denegación de PLAN con
un fallo del explorador: PLAN bloquea comandos y cambios aunque el modelo los solicite.

Entrega: análisis de sintaxis/diff y empaquetado; **NOT_DEMONSTRATED** para el nuevo flujo
con Nemotron real, restauración del bloque y regresión visual. Sin nuevas pruebas automatizadas
ni solicitudes de inferencia a la cuenta durante esta entrega.


## Tarjetas de herramientas sin JSON a la vista

El chat y **Herramientas** pasan los eventos por un formateador determinista de presentación.
La tarjeta muestra el destino mientras trabaja y un resumen del **resultado recibido** al terminar.
Ejemplos de formato (ilustrativos, no nuevas ejecuciones):

- `Carpeta: core · no encontrada`, sólo cuando el runtime confirma ausencia.
- `Carpeta: raíz del proyecto · sin entradas visibles`, sólo con página vacía completa.
- `Carpeta: src · 4 elementos en esta página · vista parcial`, si el resultado está truncado.
- `Archivo: README.md · no encontrado`, según el código de la lectura.
- `Residente: 3 referencias registradas · 2 restricciones`; esa consulta no comprueba existencia en disco.
- `Comando: … · bloqueado en PLAN`, cuando el host deniega la ejecución.

**Detalles** conserva nombre técnico, argumentos originales, stdout/stderr, código de salida y evidencia.
Las vistas de stdout/stderr que ya estaban limitadas a 4000/2000 caracteres ahora se identifican
como acotadas. El resumen se calcula antes de ese recorte. Nada de este formateador modifica la
salida enviada al modelo, los permisos, las aprobaciones o las evidencias del host.
No traduce o reescribe la respuesta ni el razonamiento del modelo.

Entrega: sintaxis, diff y empaquetado. **NOT_DEMONSTRATED** para la nueva presentación en E2E
con Nemotron y revisión visual. Sin nuevas pruebas automatizadas ni llamadas de inferencia.


## Logos en Proveedor / Conexión y barra superior

La barra muestra el logo del proveedor identificado junto al nombre de la conexión.
El catálogo, **Mis conexiones**, el encabezado de conexión y el selector de
suscripciones usan los mismos SVG. Los modelos llevan el logo de quien los hizo,
aunque lleguen por otro servicio (`spur-glm-5-3` lleva el de Z.AI). Las marcas son
datos: un SVG en `ui/assets/providers` y sus familias en `brands.json`.

Los logos de color mantienen su identidad y los monocromos usan un tono claro.
Lo que no tiene logo lleva una ficha con su inicial. El logo identifica
la marca; el estado de conexión se consulta por separado. Los SVG y su licencia
MIT de Lobe Icons están incluidos en el paquete, sin descargas al abrir el IDE.

Cierra y vuelve a abrir **ISyCode IDE** para cargar una versión instalada nueva.

### Pruebas locales del IDE en Linux

Desde `ide/`, instala el entorno con `python -m pip install -e '.[dev,ui,browser]'` y
ejecuta `QT_QPA_PLATFORM=offscreen python -m pytest -q`. Las pruebas usan un
servidor de imágenes de prueba por entrada y salida estándar y un ejecutable
temporal para comprobar la búsqueda en `~/.local/bin`. El runtime Linux
requiere Bubblewrap.

Para probar también las instalaciones reales, configura FlowSight y su
intérprete, Zig en `~/.local/bin/zig` e ISyMCP Hub en el usuario activo.
El extra `.[flowsight]` instala las bibliotecas de Python para FlowSight.
Si el servidor usa otro intérprete, instala allí esas dependencias y comprueba
los imports en ese mismo entorno.

```bash
python -c "import mcp, PIL, numpy, cv2, scipy"
ISYCODE_IDE_LIVE=1 QT_QPA_PLATFORM=offscreen python -m pytest -q -rs \
  tests/test_attachments_rag.py tests/test_isycode_motors_and_hub.py
```

Revisa las omisiones indicadas por `-rs`. Una integración omitida queda sin verificar.

## El IDE en el iPhone: `/movil`

El iPhone es otra ventana de este IDE: las mismas conversaciones, los mismos permisos y el mismo Git. Hace falta Tailscale en la PC y en el iPhone, con la misma cuenta, e ISyCode Móvil.

| Escribe | Qué pasa |
| --- | --- |
| `/movil` | Da un código para llevar **esta conversación** |
| `/movil todo` | Da un código para llevar **todo**: conversaciones, carpetas, archivos y Git |
| `/movil apagar` | Quita todos los teléfonos y cierra el servicio |

1. Escribe `/movil`. Si Tailscale ya está conectado, aparece el código. Si no, la ventana te lleva a iniciar sesión y después da el código sola.
2. En el iPhone abre **Tus computadoras → Conectar mi PC** y pon los seis números, o escanea el QR. La dirección solo se pide la primera vez, y el QR la trae.
3. El teléfono queda guardado. Con una conversación dura un día sin usarse; con todo, 90 días. No hace falta otro código cada vez.

**Qué se puede hacer desde el teléfono.** Leer la respuesta mientras se escribe, mandar mensajes, fotos y archivos, agregar algo mientras el agente trabaja, detenerlo, contestar sus permisos con el cambio completo a la vista, y elegir modelo. Con `/movil todo`, además: abrir, renombrar y eliminar conversaciones, cambiar entre planear y hacer cambios, ver archivos, revisar cambios, hacer commit, subir la rama, cambiar de rama, y ver los PR con sus pruebas.

**Qué no cambia.** El agente pide los mismos permisos que en la PC. Desde el teléfono cada permiso vale una vez; «para toda la conversación» solo se da en la PC. Un cambio demasiado largo para verse completo se aprueba en la PC. El commit solo lleva lo que se revisó: si los archivos cambiaron después, pide revisarlos otra vez. Los archivos de claves no se abren.

**Quién puede entrar.** El servicio escucha en `127.0.0.1:8767` y Tailscale le da una dirección HTTPS privada (`https://tu-pc.tu-red.ts.net:10446`). Nunca usa Funnel, así que no sale a internet. Cada petición debe venir de tu misma cuenta de Tailscale y traer la clave de un teléfono conectado. El código sirve una vez, dura cinco minutos y se cancela al quinto intento fallido. En la PC solo se guarda la huella de cada clave. **Quitar**, en la misma ventana, corta a ese teléfono al instante.

**Si no conecta.** El IDE tiene que estar abierto. Revisa que Tailscale esté conectado en los dos, con la misma cuenta. Si la dirección cambió, escanea el QR otra vez.

La terminal, el navegador del agente y el iPhone por cable siguen siendo de la PC.

## Compartir un chat con el iPhone (versión anterior)

Para una ISyCode Móvil que todavía no tiene **Conectar mi PC**. Con la app nueva usa `/movil`.

1. Abre una conversación guardada. Mantén pulsado el botón de la barra lateral y selecciona **Compartir chat con iPhone…**. El servicio se abre en `127.0.0.1:8766` mientras el diálogo esté activo.
2. Usa un proxy privado de confianza con HTTPS que reenvíe las peticiones al puerto local de la IDE. Si ya usas Tailscale en ambos dispositivos, consulta `tailscale serve status`. Con el puerto HTTPS 8443 libre, puedes ejecutar en primer plano `tailscale serve --https=8443 http://127.0.0.1:8766`. Usa la dirección HTTPS que imprima. Comprueba quién tiene acceso en tu red privada. Evita publicar el puerto en Internet.
3. En ISyCode Móvil abre **Tus computadoras → Chat del IDE**. Introduce esa dirección y el PIN. Caduca a los cinco minutos, al quinto error o al primer canje.
4. Compara el identificador del diálogo con el **Key ID** del teléfono. Solo si coinciden, pulsa **Compartir este chat**. El PIN por sí solo permite comprobar la conexión.
5. El teléfono recibe texto reciente y nuevo del hilo elegido, hasta 80 mensajes y 64 000 caracteres. El filtro oculta algunas claves y datos adjuntos. Revisa antes si el propio texto contiene información privada. El historial de herramientas, las aprobaciones y el acceso a archivos quedan en el escritorio.
6. Revisa cada propuesta. **Copiar al borrador** requiere el chat original y un borrador vacío sin adjuntos. Puedes editar el texto y enviarlo con el botón habitual. **Rechazar** devuelve la propuesta para editarla en el iPhone.
7. **Dejar de compartir**, cerrar el diálogo, eliminar el chat o cambiar de proyecto revoca el acceso. Cambiar de hilo mantiene fijo el elegido. La clave dura como máximo una hora desde el canje. Si abriste Tailscale Serve en primer plano, ciérralo con Ctrl+C.

Si el puerto está ocupado, cierra el diálogo de la otra instancia. Si el PIN caducó, cierra y vuelve a abrir el diálogo. El servicio no configura red, VPN ni cuentas automáticamente.
