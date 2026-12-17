# Cómo ejecutar ISyCode IDE

Esta es la guía vigente para el IDE Qt nativo. La documentación histórica de
IsyVM y `isyvm.cmd` se conserva en [HOW_TO_RUN_ISYVM.md](HOW_TO_RUN_ISYVM.md).

## Instalar

Desde la carpeta del checkout del IDE, crea un entorno virtual e instala el
paquete en modo editable con el extra de interfaz gráfica:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[ui]'
```

El extra `[ui]` instala PySide6 y las dependencias necesarias para la interfaz
Qt. El proyecto requiere Python 3.11 o posterior. En Windows, usa los
equivalentes `.venv\Scripts\python.exe` y `.venv\Scripts\isycode-ide.exe`.

## Primer arranque

Abre el proyecto que quieras trabajar pasando su ruta como argumento:

```bash
.venv/bin/isycode-ide /ruta/al/proyecto
```

Si `isycode-ide` está disponible en el PATH, también puedes ejecutar:

```bash
isycode-ide /ruta/al/proyecto
```

En Windows:

```bat
.venv\Scripts\isycode-ide.exe C:\ruta\al\proyecto
```

Sin una ruta, el IDE abre el proyecto o carpeta de trabajo predeterminada de
la sesión. Si aparece el mensaje de que falta PySide6, instala el extra con
`python -m pip install -e ".[ui]"` y vuelve a ejecutar el comando.

## Configurar la conexión

1. Abre **Proveedor / Conexión** desde el menú o con `Ctrl+Shift+P`.
2. Elige el proveedor (OpenAI, Anthropic, Google, un servicio compatible o uno
   local), introduce un nombre y el endpoint, y selecciona el método de
   autenticación.
3. Introduce la clave si corresponde. No pegues tokens OAuth en el campo de
   clave API.
4. Pulsa **Descubrir modelos** para consultar el catálogo, selecciona un
   modelo y pulsa **Guardar conexión**.
5. Selecciona la conexión y el modelo en la barra superior y usa **Probar
   modelo** antes de iniciar una conversación.

**Descubrir modelos** usa el borrador del formulario sin guardarlo ni enviar un
prompt. El servicio local debe estar iniciado. La consulta del catálogo no
demuestra generación; por eso conviene ejecutar también **Probar modelo**.

Las claves nuevas se guardan en el keyring o en la memoria de la sesión según
la configuración. Si la pantalla indica memoria, tendrás que introducir la
clave de nuevo al reiniciar. Dejar la clave vacía al editar conserva la
existente.

## Otros modos

El entry point principal abre la GUI. También mantiene modos explícitos para la
TUI y las cuentas:

```bash
isycode-ide tui chat --dir /ruta/al/proyecto
isycode-ide accounts --help
isycode-ide migrate
isycode-ide migrate --project /ruta/al/proyecto
isycode-ide --self-check
```

La migración es aditiva y conserva los archivos antiguos; no copia tokens ni
credenciales. El modo `tui` y los comandos de compatibilidad de IsyVM son
secundarios: para el flujo normal del IDE usa `isycode-ide /ruta/al/proyecto`.
