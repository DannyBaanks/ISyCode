# Flow y los nombres de herramientas de Antigravity — 2026-12-03

Danny observó que Gemini buscaba con `workspace_grep` y decía que `workspace_run`
no estaba declarado, aunque la TUI indicaba Flow. El texto del modelo no es un
recibo de denegación. Al inspeccionar la política efectiva del workspace activo,
el modo era Flow y `workspace.command.run` estaba habilitado. No se cambiaron
sus grants, modo ni configuración.

El catálogo se arma en `tui_app_chat.py`: en Flow añade `command_tool(mode)` si
está habilitado. Antigravity publica esas funciones mediante un MCP temporal:
`workspace_run` aparece para ACP como `mcp_isycode_workspace_run`. El conector
ya distinguía esas llamadas de los comandos internos de AGY, que están bloqueados
para impedir que ejecuten fuera de los owners. Sin embargo, el texto para el
modelo no explicaba la correspondencia entre nombres canónicos y alias. Eso
permitía confundir el veto a herramientas internas con la herramienta de ISyCode.

La corrección hace explícita esa correspondencia y enumera por petición los
nombres actuales, obtenidos de los esquemas ya validados. Esa nota reserva bytes
dentro del presupuesto existente de ACP. Las solicitudes vuelven al owner de
ISyCode; el cambio no convierte funciones ausentes o revocadas en disponibles.

## Evidencia y límites

- Prueba de la TUI: Flow anuncia `workspace_run`; una revocación explícita lo
  oculta. La búsqueda permanece disponible en ambos casos.
- El esquema MCP generado conserva la definición de `workspace_run`.
- Un AGY simulado recibe en el prompt la nota del manifiesto y devuelve
  `mcp_isycode_workspace_run`; el conector la normaliza a `workspace_run` y cierra
  ACP para entregarla a ISyCode. Ningún comando se ejecuta en esta prueba.
- Suites de Flow y conector: **62 passed**, 27.69 s. Snapshot de cobertura de
  autoridad: **1 passed**, 5.08 s. Ruff F821/F811/E9 correcto.
- No se capturó el manifiesto del turno original de Danny ni se hizo una llamada
  nueva al modelo real. La ambigüedad está verificada en las instrucciones; que
  fuera la única causa de aquella respuesta sigue siendo una inferencia. El
  siguiente turno con el conector actualizado permite verificar el caso real.

Reproducción:

```sh
env -u NVIDIA_API_KEY python3 -m pytest -q -p no:cacheprovider \
  tests/test_flow_tool_aliases.py tests/test_antigravity_connector.py \
  tests/test_flow_tui.py tests/test_flow_mode.py
```

Logs originales conservados en el estado local de ISHYP; hashes:

| Log | SHA-256 |
|---|---|
| `flow-alias-red.log` | `1e7e6092273706ab27f4ac1d4edc30e02b2739ea2c22057d199fee00a34bc64b` |
| `flow-alias-manifest.log` | `8c42cdaa8ba7263533932dd8353310973ea0dcdba7adef5e75e7d63f2a090595` |
| `flow-alias-coverage.log` | `d0a6a7dd1b43a93b88e128f8c7dd40d5e4d9e91ff742e7debc4fe7907ddb9bc8` |
