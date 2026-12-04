# ISyMCP: resultados legibles en la tarjeta (2026-12-03)

La captura de Danny mostró una respuesta MCP normalizada como `{server, tool,
is_error, truncated, text}`, donde `text` contenía otro objeto JSON con el resultado
de `shell_exec`. La tarjeta trataba ese objeto interior como texto y mostraba
los campos de transporte y saltos escapados.

Se desenvuelven hasta cuatro contenedores conocidos (adaptador local, contenido
MCP o structuredContent), conservando los flags de error y truncamiento. El
esquema de shell presenta comando, código de salida, duración y bloques de salida
y stderr. Timeout, error y código desconocido quedan separados. Otros objetos
JSON interiores se muestran como campos legibles con un recorrido acotado.

El resultado sigue siendo dato no confiable: controles terminales se quitan,
markup no se interpreta, hay límites de profundidad y filas, y el comando
reportado nunca cambia la identidad de la herramienta MCP. El resultado devuelto
al modelo y el texto para copia/vista cruda permanecen exactamente iguales.

## Validación

`tests/test_mcp_result_presentation.py` usa un fixture representativo de la
estructura de la captura, no una ejecución nueva del comando en el backend.
Cubre salida limpia, error, timeout, no ejecución, código desconocido, error
exterior, JSON genérico, truncamiento, caracteres hostiles y límites.

La prueba de integración recorre `_dispatch_chat_tool` y la tarjeta real de la
TUI a 80×24 y 120×40 con el owner simulado, conserva el retorno original, cambia
entre vistas y restaura el resultado. Se revisaron las capturas SVG mediante
Chromium y los PNG resultantes; esto no prueba fuentes de un terminal real.

Suite relacionada: **122 passed**, 56.99 s. Ruff F821/F811/E9 correcto. No se
repitió la suite global de veinte minutos: el cambio está limitado al parser y
las comprobaciones incluyen las presentaciones anteriores, atajos, restauración,
localización y cobertura de autoridad.

```sh
env -u NVIDIA_API_KEY -u NO_COLOR TERM=xterm-256color COLORTERM=truecolor \
  python3 -m pytest -q -p no:cacheprovider \
  tests/test_mcp_result_presentation.py tests/test_tool_call_presentation.py \
  tests/test_tool_presentation.py tests/test_sello_shortcuts.py \
  tests/test_sello_phase_f.py tests/test_localization_coverage.py tests/test_action_coverage.py
```

La primera corrida encontró únicamente un error del harness de capturas: la ruta
relativa dejaba de existir al cambiar al workspace temporal del test. Se repitió
con una ruta de capturas absoluta; no se alteró el producto para hacerla pasar.

## SHA-256

| Artefacto | SHA-256 |
|---|---|
| `docs/evidence/sello-isyco/phase-f/mcp-readable-80x24.svg` | `b86f2b2d04384f899cd27ed369822c094bdbe66f7f6b4069529e775764653de2` |
| `docs/evidence/sello-isyco/phase-f/mcp-readable-120x40.svg` | `1cbc410a46b71b5ff3b6f41f442c0dc9e75bff2ad7e98871aa05f05bb1639c67` |
| `docs/evidence/sello-isyco/phase-f/mcp-readable-120x40.png` | `e037c6b6ed82aaad62c2574a41517c03aa97adbae790858d0e8c500860a611a8` |
| `src/isycode/tool_presentation/_mcp_payload.py` | `78307087776a5ef927199f9fb4673b979df0b48f1c7ee5e80bbf0e063fc26ad5` |
| `tests/test_mcp_result_presentation.py` | `8d0ad469a44c9b7248f62034ed57b1da7dad8fdf6d5f35d221c4ef50b38d2d9b` |
| Log local `sello-mcp-red.log` | `b88b1233dc703d5ad53058da3b75ad72f9c522cf0131a54df4ace4e564c59252` |
| Log local `sello-mcp-green.log` | `5e8fb5224205d7f816d270b1b09e5ba0dded9f4be46070dc245ea39c1b8e1975` |
| Log local `sello-mcp-final.log` | `406a07016ab793ba8d11b74dc8b9ea7767b757ee87160d97d085ac79e03c649c` |
