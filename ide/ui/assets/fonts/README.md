# Fuentes de la interfaz

ISyCode IDE incluye sus propias fuentes para verse igual en Linux, Windows y macOS.

| Archivo | Fuente | Versión | Licencia |
| --- | --- | --- | --- |
| `Inter-*.otf` | [Inter](https://github.com/rsms/inter) (Regular, Medium, SemiBold, Bold) | 4.0 | SIL Open Font License 1.1 (`LICENSE-Inter.txt`) |
| `JetBrainsMono-*.ttf` | [JetBrains Mono](https://github.com/JetBrains/JetBrainsMono) (Regular, Bold) | 2.304 | SIL Open Font License 1.1 (`LICENSE-JetBrainsMono.txt`) |

Copiadas sin modificar de los paquetes `fonts-inter` 4.0+ds-1 y
`fonts-jetbrains-mono` 2.304+ds-4 de Ubuntu 24.04. Los hashes están en
`SHA256SUMS.txt`. `ui/theme.py` las registra con `QFontDatabase` al arrancar.
