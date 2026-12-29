# Descargas y versiones de ISyCode

```bash
gh run list --workflow packages.yml --limit 5
```

**Publicar requiere una etiqueta deliberada.** Un PR, un push a main y una ejecución manual solo producen archivos de prueba. El flujo de PR usa permisos de lectura. Mantén las revisiones independientes para cualquier versión estable.

## Probar un PR

En GitHub, abre Actions → ISyCode TUI + IDE y elige la ejecución de tu commit. En Artifacts descarga el ZIP de tu plataforma y el de checksums. Descomprime ambos y compara el hash del archivo interior con su línea de SHA256SUMS.txt. Los artefactos se conservan hasta 14 días. Revisa el código de los PR de terceros antes de ejecutar sus binarios.

En una versión publicada, los nueve archivos se descargan directamente en Releases. Con todos los archivos en el mismo directorio, usa `sha256sum -c SHA256SUMS.txt` en Linux o `shasum -a 256 -c SHA256SUMS.txt` en macOS. En Windows, compara la salida de `Get-FileHash .\ISyCode-IDE-windows-x86_64.exe` con el manifiesto. Si hay discrepancias, descarta esa descarga.

## Preparar una versión preliminar

Comprueba las versiones de los dos pyproject.toml desde la raíz del repositorio. Ejemplo para la segunda candidata de la terminal.

```bash
GITHUB_REF=refs/tags/preview-v1.0.0rc2 python3 scripts/release_bundle.py versions
```

```text
tui=1.0.0rc2
ide=1.0.0
```

Solo el responsable de publicación debe enviar la etiqueta del commit verificado. Para esta candidata se usa `git push origin HEAD:refs/tags/preview-v1.0.0rc2`. Cada candidata nueva requiere una versión rc distinta. Nunca muevas una etiqueta publicada.

El canal de prueba exige comprobaciones de empaquetado, pruebas seleccionadas de la terminal, validación histórica de evidencias, suite del IDE y los nueve archivos con SHA-256. La CI completa del PR se ejecuta por separado. GitHub muestra la candidata como Pre-release y conserva Latest para el canal estable. Si un trabajo falla, revisa su registro y reintenta solo si el fallo es transitorio. Si cambió el producto, incrementa la versión.

## Preparar una estable

Sigue la [hoja de ruta de aprobaciones](../roadmap-classic-security-ux.md). Para una etiqueta vX.Y.Z la CI completa precede a los paquetes y `python3 scripts/validate_gates.py --require-approved` debe aceptar el candidato. Ambas versiones deben ser finales. La automatización crea un borrador para revisión. Las antiguas etiquetas ide-v ya no publican por separado.
