# Sello ISyCo — aprobación y atajos (2026-12-03)

Danny aprobó los glifos MCP `⬡` y Bridge `⇄`, y pidió añadir Enter y `c`.
Implementación: `db82277`, PR #147; worktree separado para no modificar el código
mientras la suite completa de Claude seguía ejecutándose en `3f4a126`.

## Comportamiento verificado

- Enter abre/cierra una tarjeta Sello enfocada; con presentación usa la vista
  estructurada. Space conserva el ciclo estructurada → cruda → cerrada.
- `c` copia la salida cruda retenida completa, sin recortar espacios, tabs o saltos,
  solicitándolo mediante `_request_clipboard_copy` → ClipboardOwner. Rechazar el
  permiso impide llegar al portapapeles. No muestra éxito por anticipado.
- Las teclas funcionan con foco en la tarjeta o en su cuerpo de solo lectura;
  no tienen prioridad global. El editor sigue recibiendo `c` y espacios; las
  tarjetas genéricas conservan el comportamiento anterior.
- Pruebas en Textual headless a 80×24 y 120×40, más ciclo estructurado/crudo.
  No se modificaron los permisos ni los resultados enviados al modelo.

## Pruebas y límites

La suite completa heredada terminó: `3125 passed, 173 skipped, 10 warnings`,
`rc=0`, 1196.08 s, sobre **3f4a126**. No se atribuye ese resultado a los atajos
posteriores. La corrida conserva avisos de asyncio al cerrar el loop.

Pruebas de la implementación nueva:

```sh
env -u NVIDIA_API_KEY python3 -m pytest -q -p no:cacheprovider \
  tests/test_sello_shortcuts.py tests/test_tool_presentation.py tests/test_action_coverage.py
```

Resultado: **52 passed**, 68.12 s. Ruff (`F821,F811,E9`) sin errores.
La corrida relacionada obtuvo **177 passed, 1 failed**: la comprobación RGB de un
encabezado esperaba truecolor, pero el shell tenía `NO_COLOR=1`, `TERM=dumb`.
Se reprodujo sola con ese entorno. Con `NO_COLOR` quitado, `TERM=xterm-256color`
y `COLORTERM=truecolor`, pasó sin cambiar ni omitir la aserción ni el producto.
La evidencia conserva ambos resultados; no se presenta la corrida fallida como verde.

La prueba con proveedor real ejecutando ZiGrep/ISyMem/MCP en terminal real sigue
**NOT_DEMONSTRATED**, como ya estaba documentado en la fase F. Las pruebas de
teclado y restauración usan la TUI real con transporte/efectos aislados; no afirman
haber verificado el portapapeles del escritorio ni fuentes de terminal reales.

Los logs originales quedan en el estado local de ISHYP; sus hashes se registran
abajo. No se publican las rutas privadas de la estación ni credenciales.

| Log local | SHA-256 |
|---|---|
| `sello-f-pytest.log` | `0200f1705ee102d4d32484e77f328e820366152f843c3d175b9165d67b0cc748` |
| `sello-shortcuts-red.log` | `e0831286d30a3b3312a5e04d23740b820c36d7b5f3cbc374fe19215feaab941c` |
| `sello-shortcuts-final.log` | `9f7a66df5adc1ed44c0aef534e8716b541d13ec35940489f1cb45c80f02ffa97` |
| `sello-shortcuts-related.log` | `4411b69c92383836633281188f330d2fe0820d6cf8e6326bfe82820d60ef9bac` |
| `sello-focus-isolated.log` | `345c1d92dd5cb5b9784277597817fbb52ac578d604914c99a5b1f680d72d832e` |
| `sello-focus-truecolor.log` | `dc60a397770ef859264dfaedeadf318237b73db396d5d5cc5a96c4862ba064c1` |

La suite completa `tests/test_tui_ux_adv_fixes.py`, con el entorno truecolor
indicado arriba, terminó **26 passed**, 80.68 s. No se cambió el test ni se
omitieron aserciones.

Se conserva una copia derivada de los logs, con el prefijo de home sustituido
por `<home>`, en `shortcuts-tests.log`; SHA-256 `2fd5351dd8041cc8a709a451b34561254702aa9bb310f141e9d5e3aa5d85574b`.
