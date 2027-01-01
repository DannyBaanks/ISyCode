<div align="center">

# ISyCode

**Un agente de programación que vive en tu terminal.**

Una TUI para leer código, proponer cambios, correr pruebas y revisar Git
con el modelo que elijas: en la nube o local. Tú decides qué puede hacer
en cada proyecto.

[Instalar](#instalar) · [ISyCode IDE (escritorio)](#isycode-ide-escritorio) · [Guía de uso](docs/GUIA.md) ·
[Documentación](docs/reference/README.md) · [Roadmap](docs/ROADMAP.md) ·
[Reportar un problema](https://github.com/DannyBaanks/ISyCode/issues)

![ISyCode en la terminal: una pregunta, el resumen del trabajo con su llamada a herramienta y la respuesta, con el panel lateral del proyecto](docs/screenshots/2026-12-20-readme/01-chat.png)

</div>

## Instalar

Necesitas **Python 3.10 o posterior** y Git.

**Linux / macOS**
```bash
curl -fsSL https://raw.githubusercontent.com/DannyBaanks/ISyCode/main/install.sh | bash
```

**Windows (PowerShell)**
```powershell
irm https://raw.githubusercontent.com/DannyBaanks/ISyCode/main/install.ps1 | iex
```

Abre una terminal en tu proyecto y ejecuta:
```bash
isycode
```

Para actualizar: `isycode actualizar`.

<details>
<summary><b>Instalación manual desde el código (desarrolladores)</b></summary>

```bash
git clone https://github.com/DannyBaanks/ISyCode.git
cd ISyCode
./install.sh
```

O con venv manual:
```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
isycode
```

En Windows, desde el checkout: `& .\scripts\install-windows.ps1` y luego
`.venv\Scripts\isycode.exe` ([paridad de plataformas](docs/platform-parity/GUIA.md)).
Para Claude nativo: `python -m pip install -e '.[anthropic]'`.
</details>

**Primeros pasos**

1. Elige un workspace **recurrente**, para guardar conversaciones, o **temporal**.
2. Configura tu proveedor en **Configuración → Conversación → Proveedor**.
3. Pide algo concreto: «Explícame este módulo» o «Añade esta prueba».

En Linux, la ejecución aislada de comandos usa **bubblewrap y libseccomp**. Más
detalle en [instalación y actualización](docs/reference/installation.md).

## Qué puedes hacer

- **Del código al cambio.** Busca archivos, lee contexto, revisa cada edición
  directamente como diff al aprobar, corre comandos en un sandbox, trabaja sin
  límite fijo de pasos por turno y prepara commits.
- **El modelo que quieras.** Más de 30 proveedores configurables: OpenAI,
  Anthropic, suscripciones por OAuth (**ChatGPT/Codex**, **Claude Code**,
  **Google Antigravity**), NVIDIA NIM, OpenRouter, DeepSeek, Groq, Nebius,
  Google AI Studio, xAI y otros en la nube, o modelos locales con **Ollama**,
  **llama.cpp** o **LM Studio**.
- **Conversaciones que continúan.** Sesiones guardadas en tu equipo con recarga
  segura entre ventanas, cola de mensajes, búsqueda global entre sesiones
  (`Ctrl+Shift+F`), compactación automática con cápsula de continuidad sin
  perder el hilo y reanudación de turnos interrumpidos.
- **Todo queda registrado.** Cada acción pasa por IsySentinel y queda en un
  journal con recibo verificable.
- **Hecho para la terminal.** Panel lateral (Resumen y Archivos con vista
  previa), Configuración por categorías con búsqueda, selección de texto
  precisa, alto contraste, ASCII y movimiento reducido. Disponible en español,
  inglés y chino.
- **Extensible.** MCP local, LSP, Skills, Multi Harness, subagentes, modo
  headless, Telegram e integración opcional con herramientas del ecosistema
  ISyCo (ISyMem, ZiGrep, FlowSight, ISHYP y Bridge).

## Tú decides cuánto hace solo

Cambia de modo con el chip `◇ Classic` de la barra de abajo:

| Modo | Para qué |
| --- | --- |
| **Classic** | Recomendado. Revisa ediciones y comandos, o confía en la carpeta para trabajar sin preguntas repetidas |
| **Flow** | Acceso amplio en tu equipo sin preguntas (ediciones, comandos en el host con red y MCPs locales). `/undo` restaura cambios de los owners directos con preimagen verificada; los efectos de comandos host quedan fuera (no es un sandbox ni deshace efectos externos) |
| **Security** | Todo apagado hasta que lo permitas, capacidad por capacidad |

En **Classic** y **Security**, push, secretos, integraciones y cambios de autoridad siguen pidiendo aprobación o bloqueados; en **Flow**, los owners directos bloquean archivos sensibles pero la shell corre con tus permisos reales de usuario, mientras push, commits de archivos ajenos al turno y cambios de autoridad siguen preguntando. [Permisos, aprobaciones e integraciones](docs/reference/authority-and-integrations.md).

![Selector de modo de ISyCode con Classic, Flow y Security](docs/screenshots/2026-12-20-readme/02-modes.png)

## GUS, el mantenedor de ISyCode

En el repositorio de ISyCode puedes trabajar con **GUS**, un modelo con su
propio proveedor o un modelo local que mantiene y repara ISyCode. Ábrelo con
`/gus` o con el botón **GUS** de la barra de abajo.

- `/gus branch <tema>` crea su rama, con tu aprobación. Solo ahí edita, corre
  pruebas y commitea sin preguntar.
- **Nunca toca el núcleo de seguridad (L0):** IsySentinel lo impide, y si algo
  cambia de todos modos, el turno se deshace solo.
- `/undo` deshace su turno. `/gus seal` comprueba su trabajo y lo sella.
- Tú activas su trabajo al mergear su rama.

![Ventana de GUS con un cambio terminado en su rama](docs/screenshots/2026-12-20-readme/03-gus.png)

[Roadmap de GUS](docs/roadmap-gus.md) · [ADR 0013](docs/decisions/0013-gus-l1-l0.md)

## Atajos

| Acción | Atajo |
| --- | --- |
| Enviar / nueva línea | `Enter` / `Ctrl+J` (o `Shift+Enter` / `Alt+Enter`) |
| Detener un turno o volver | `Esc` |
| Comandos | `/` o `Ctrl+P` |
| Cambiar de rol del agente | `Shift+Tab` |
| Panel lateral (Archivos / Resumen) | `F6` / `Shift+F6` (`F7` / `Shift+F7` para ajustar ancho) |
| Buscar en consola / en sesiones | `Ctrl+F` / `Ctrl+Shift+F` |
| Enviar comando activo a segundo plano | `Ctrl+B` |
| IdeaBox / ShellBox | `Ctrl+S` |
| Expandir o contraer una caja | `Space` |
| Opciones de copia de una caja | Doble clic o `Alt+C` / `F2` |
| Copiar el texto marcado | Selección con el ratón + `Ctrl+C` |
| Ayuda rápida | `F1` |

![Configuración de ISyCode por categorías](docs/screenshots/2026-12-20-readme/04-settings.png)

[Flujos, proveedores y todos los atajos](docs/reference/workflows.md).

## ISyCode IDE (escritorio)

Además de la TUI en terminal, ISyCode incluye **ISyCode IDE v1.1.0**, una
aplicación nativa de escritorio (Qt6) con chat en columna de lectura, editor de
código con diffs aprobables, terminal PTY integrada, panel de **ISyMCP Hub**,
adjuntos universales con visión en 1 paso (`FlowSight`), selector
**PLAN / CODER** y recibos de evidencia estructurados. El selector de modelo
muestra el icono de cada marca (Claude, GPT, Gemini, DeepSeek y más).

![ISyCode IDE con conversación, editor de código y tarjeta de aprobación de diff](docs/screenshots/2026-12-24-ide-v1/01-ide-v1.png)

En 1.1.0 puedes revisar un [plan y su cola](docs/plan-cola-ide.md), delegar
[tareas acotadas](docs/subagentes-ide.md) y revisar cambios por turno en
[Checkpoints](docs/checkpoints-ide.md). El [navegador integrado](docs/navegador-ide.md)
usa una sesión efímera. El [panel de iPhone](docs/iphone-ide.md) requiere una conexión configurada.

### Git y GitHub sin salir del IDE

El panel **Git** es el centro del flujo: tus repositorios, pull requests,
issues, ejecuciones de CI, commits y releases, junto a las carpetas locales
enlazadas a cada repo. El guard del agente es **por carpeta**: si el agente
está trabajando en un proyecto, otro repo no se frena.

![Panel Git de ISyCode IDE con repositorio, pull requests e issues](docs/screenshots/2026-12-24-ide-v1/02-ide-git.png)

Y la **ventana de commit** lo reúne todo en una sola vista: marcas qué
archivos entran, ves el diff de cada uno, eliges o pides el nombre del commit
(con sugerencia de IA según el estilo del repo) y decides si se guarda solo en
esta PC o se sube. Nada se escribe hasta que aprietas el botón final.

![Ventana de commit: archivos marcados, diff y nombre del commit](docs/screenshots/2026-12-24-ide-v1/03-ide-commit.png)

### Proveedores sin fricción

Conecta el modelo que quieras: catálogo de proveedores, entrada **Compatible
con OpenAI** para cualquier endpoint `/v1` (nombre, endpoint y clave; los
modelos se consultan contra `GET /v1/models`) y **«Traer claves de otras
terminales…»**, que importa tus claves API ya configuradas en OpenISy/ISyCode,
opencode, Codex o Claude Code viendo solo nombres: los valores se copian al
aceptar y nunca se muestran.

![Conexiones de ISyCode IDE: proveedor compatible con OpenAI y traer claves de otras terminales](docs/screenshots/2026-12-24-ide-v1/04-ide-proveedores.png)

En **Ajustes**, el botón de actualización usa el mismo actualizador de la
terminal: primero comprueba sin instalar y solo actualiza si aceptas.

![Ajustes de ISyCode IDE con el grupo de actualización](docs/screenshots/2026-12-24-ide-v1/05-ide-ajustes.png)

### Descargar binarios (Windows, Linux y macOS)

En [Releases](https://github.com/DannyBaanks/ISyCode/releases) busca **ISyCode TUI 1.0.0rc4 + IDE 1.1.0** con la etiqueta **Pre-release**. La insignia Latest apunta al último lanzamiento estable. Descarga el archivo de tu plataforma y compara su SHA-256 con `SHA256SUMS.txt`.

Para la **terminal**, elige `isycode-<versión>-windows-x86_64.exe`, el binario Linux x64, su AppImage o su .deb, o el .pkg o .tar.gz de macOS Apple Silicon. Para el **IDE**, elige un archivo de esta tabla.

Cada PR genera ambos productos en [ISyCode TUI + IDE](https://github.com/DannyBaanks/ISyCode/actions/workflows/packages.yml). Consulta la [guía de compilaciones](docs/releases/GUIA.md) para descargar artefactos o preparar un lanzamiento.

| Plataforma | Archivo | Uso |
| --- | --- | --- |
| **Windows (x86_64)** | `ISyCode-IDE-windows-x86_64.exe` | Ejecutable portátil |
| **Linux (x86_64)** | `ISyCode-IDE-linux-x86_64.AppImage` | `chmod +x ISyCode-IDE-linux-x86_64.AppImage && ./ISyCode-IDE-linux-x86_64.AppImage` |
| **macOS (Apple Silicon)** | `ISyCode-IDE-macos-arm64.dmg` | Abrir el `.dmg` y arrastrar `ISyCode IDE.app` a Aplicaciones |

<details>
<summary><b>Ejecutar ISyCode IDE desde el código fuente</b></summary>

Requiere **Python 3.11 o posterior**.

```bash
cd ide
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[ui]"
isycode-app
```

Más detalle en [ide/GUIA.md](ide/GUIA.md) y [ide/README.md](ide/README.md).
</details>

## Documentación y comunidad

- [Guía de uso](docs/GUIA.md): primeros pasos y trabajo diario.
- [Referencia](docs/reference/README.md): instalación, comandos, permisos e integraciones.
- [Estándar visual](.agents/skills/isycode-design/SKILL.md): criterios para ampliar la TUI.
- [Contribuir](CONTRIBUTING.md) · [Seguridad](SECURITY.md) ·
  [Issues](https://github.com/DannyBaanks/ISyCode/issues).
- [Roadmap](docs/ROADMAP.md): hitos de producto, GUS y criterios de salida
  rumbo a v1.0.0.

## Estado

**TUI 1.0.0rc4** e **ISyCode IDE 1.1.0** en esta rama. Más de
**4,200 pruebas automáticas** en CI (3,900+ en la TUI y núcleo sobre
**Linux, Windows y macOS**, más 330+ en ISyCode IDE). La versión final espera
la prueba de usabilidad con 5 personas (gate **G9-05**,
[protocolo](docs/usability-g9/GUIA.md)). Antes de depender de una integración
o plataforma, revisa
[compatibilidad y verificación](docs/reference/verification.md).

Las sesiones y preferencias se guardan en tu equipo. Si usas un proveedor
remoto, el contexto que envías se procesa en ese servicio.
