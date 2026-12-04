# Sello ISyCo fixtures (phases B–E)

Text fixtures are real captures (2026-12-03) trimmed and anonymised (home
paths → `/home/user`, private memory text shortened); the line shapes are
byte-for-byte those of the tools. JSON fixtures reproduce the exact result
shapes returned by ISyCode's own owners (`mcp_local.LocalMCPOwner.call`,
`ishyp_native.IshypRunner.request_access`, `tui_app_tools._call_bridge_tool`,
`isymem_bridge.execute_isymem_tool`).

| Fixture | Captured with |
|---|---|
| `isymem/card.txt` | `isymem isycode` |
| `isymem/open.txt` | `isymem isycode --open` |
| `isymem/recall.txt` | `isymem recall "sello ziggrep"` |
| `isymem/projects.txt` | `isymem projects` |
| `rtk/gain.txt` | `rtk gain` |
| `rtk/filtered.txt` | `rtk ls src/isycode/tool_presentation` |
| `ishyp/status.txt` | `ishyp status --recent 4` |
| `evo/context.txt` | `evo.exe CoEvoLang/examples/context.evo` (stdout+stderr, as the command owner merges them) |
| `evo/failed.txt` | shape of a failing runtime block (EXIT 2, law FAIL) |
| `claude-dash/sbx_list.txt` | `claude-dash sbx list` |
| `swarm-ext/run.txt` | `swarm-ext run` status lines (stderr) + worker answer |
