# Integración directa sobre main — 2026-12-03

Base `bb38a32304e7b6696d9e228462171f7be2a5e113` (fase A, PR146). Se trasladaron
las fases B–F y los arreglos posteriores a `fix/sello-complete-main`, sin repetir
la fase A en el diff. HEAD de código verificado: `1a42339`.

Se conservó la versión de arranque de main: `_paint_idle` pinta aunque Mount
siga pendiente, e IdleBoard reinicia sus medidas al montarse. Esos dos archivos
difieren del worktree de prueba anterior; por ello se ejecutó la integración
sobre la base nueva, incluyendo las pruebas de startup/foco de UX avanzada.

Resultado: **218 passed**, 178.01 s; Ruff F821/F811/E9 correcto. No se repitió
la suite global de veinte minutos; el PR contra main activa los checks completos.
Los resultados negativos y capturas anteriores se conservan sin reescribirlos.

Comando ejecutado con NVIDIA_API_KEY y NO_COLOR quitados, TERM=xterm-256color
y COLORTERM=truecolor:

```sh
python3 -m pytest -q -p no:cacheprovider \
  tests/test_flow_tool_aliases.py tests/test_antigravity_connector.py \
  tests/test_flow_tui.py tests/test_flow_mode.py tests/test_command_cards.py \
  tests/test_sello_shortcuts.py tests/test_mcp_result_presentation.py \
  tests/test_tool_call_presentation.py tests/test_tool_presentation.py \
  tests/test_sello_phase_f.py tests/test_localization_coverage.py \
  tests/test_action_coverage.py tests/test_tui_ux_adv_fixes.py
```

Log: `main-integration.log`, SHA-256 `424fce4247ad679617e1cf797a193747413af265ce174dbc98cd8e5c82a30b04`.
