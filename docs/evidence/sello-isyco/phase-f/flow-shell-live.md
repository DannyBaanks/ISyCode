# Antigravity: alias shell_exec y catálogo compacto — 2026-12-03

Seguimiento de `flow-antigravity.md`. La aclaración inicial del prompt no bastó:
Danny reprodujo de nuevo que Gemini decía no ver `workspace_run`. Pidió un nombre
más familiar para el comando. Se expone **shell_exec** a ACP, y se traduce de vuelta
a **workspace_run** antes de devolver la llamada a ISyCode. No cambia el nombre
interno del owner ni el formato del historial. Colisiones de alias fallan cerradas.

## Reproducción con el proveedor real

Se usó Gemini 4 Neon Medium mediante el conector oficial, ProviderNetworkOwner y
la cuenta ya configurada. El probe captura solicitudes; solo `--execute-probe`
permite ejecutar mediante CommandRunOwner un argv fijo y validado: printf de una
marca o el comando ZiGrep de este caso. Nunca ejecuta comandos arbitrarios del modelo.
Los clientes MCP que crea para leer esquemas se cierran al terminar.

Los resultados negativos se conservaron. Un conjunto sintético de 113 funciones
permitía pedir el comando incluso situado al final. El conjunto real de MCP y
funciones nativas fallaba con 112 y con 96: el modelo declaraba ver 100 y 91,
respectivamente. Separarlo en cuatro servidores MCP no resolvió el fallo. Un
subconjunto nativo de 28 sí funcionaba. Por tanto, no se presenta como demostrado
un límite universal de 100 herramientas ni que renombrar baste por sí solo.

Con los mismos esquemas configurados, acortar las descripciones permitió recibir
la solicitud correcta. Se integró esa representación compacta: descripción de
función ≤240 caracteres y descripción de parámetro ≤120. Solo se recorren keywords
que contienen subesquemas. Se conservan propiedades, tipos, required, rangos,
enums, defaults literales y referencias. No se elimina ninguna función; las
definiciones originales de ISyCode siguen intactas. El mecanismo exacto de
filtrado/selección dentro de Antigravity sigue NOT_DEMONSTRATED.

La versión de producción se comprobó con el catálogo configurado y el comando
real. Gemini solicitó el alias, el conector normalizó la llamada y CommandRunOwner
produjo `ALLOW`, código 0 y recibo, con las tres líneas de MotionClock. Se fijó
`cwd` al worktree: el `.isyroot` de su padre hace que el workspace lógico sea más
amplio. La comprobación no depende de que el modelo escoja workspace_grep.

## Pruebas

- **94 passed**, 79.19 s: alias, colisión, rechazo de tool no declarado, conector,
  Flow, revocación explícita, tarjetas, atajos y cobertura de autoridad.
- El test de catálogo grande conserva 113 funciones y sus restricciones.
- El test de esquema conserva datos literales con una clave llamada description;
  no modifica el objeto original.
- Ruff F821/F811/E9 correcto.

Probe ejecutado desde el worktree con política Flow y cuenta existentes:

```sh
python3 scripts/probe_antigravity_manifest.py configured --execute-probe --ziggrep
```

Esta es una prueba real del transporte y los owners, no de la terminal interactiva
completa. Las pruebas de tarjetas y atajos usan la TUI con efectos aislados. No se
fusionó el PR ni se cambió la política del workspace.

## SHA-256 de logs locales

| Log | SHA-256 |
|---|---|
| `agy-manifest-113.json` | `30f32809269f91a3183f26c4a42f46439ab4199b24864b109808c85a3dd0a038` |
| `agy-manifest-113-last.json` | `e99eca85368dd689008605b58aa89b0b66d081decde08406bc2b14e191e0ebeb` |
| `agy-manifest-configured.json` | `79a09eca3bc902f3845834355c47282ab6b547a1d8ba9d485435758e6c39a5c4` |
| `agy-manifest-configured-96.json` | `5153f5d74689c82ef8f8bb727d9fdea2573c56a0d96355c401298231378dd618` |
| `agy-manifest-configured-28.json` | `6994eb46d95e4b006cc915f10deb4b7457d0bba79180369103cefcd98bf0b722` |
| `agy-manifest-configured-chunked.json` | `5af1cfd17dd3edd76a9a743df8c284201a87ac7f0ba0b6f88b28c9ac40b2a727` |
| `agy-manifest-configured-compact.json` | `7acec35fa53fc960788627142a4b6f83f3b97a44373b973636a7d53cb80ff3c3` |
| `agy-shell-production-live.json` | `aac4853b462aa8a91491e5940f821aec78932f3734b5e0004e48e9fb1e1da106` |
| `agy-shell-ziggrep-live.json` | `a89ed9ed289225b69b54e85ff5aa93992645965154f84de6353df68d0276b49b` |
| `flow-shell-compact-tests.log` | `cb8cf118c41c80e4632c4f3162e7a365e8f2b5a98615c7107930304ea569aaa0` |

## Verificación final de 113 funciones

Se añadió la definición real de update_session_title para reproducir también
la función adicional de la sesión de Danny: **113 funciones**, Gemini 4 Neon
Medium, solicitud correcta de shell_exec normalizada a workspace_run, ejecución
real de ZiGrep por CommandRunOwner, **exit_code 0**, tres coincidencias y recibo.
El log JSONL está en `flow-shell-113-live.jsonl`; SHA-256 `53ac69e798c6535984e8642c96c3c607c0630ac43ee8fc317592ddad6114fc58`.
