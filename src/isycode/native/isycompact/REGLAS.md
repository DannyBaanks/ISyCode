# isycompact — reglas y evidencia

Motor determinista de compactación de contexto en Zig, apoyado en el
matcher de ZiGrep (dependencia real, fijada por hash en `build.zig.zon`).
Sin modelo, sin reloj, sin azar, sin flotantes: mismos mensajes y mismas
opciones, mismos bytes.

## Salidas

- `texto` — la conversación completa como texto numerado, nunca recortado.
  El texto de una conversación más larga empieza con el de su prefijo, así
  que el archivo solo crece. Nada se pierde al compactar: el resumen cita
  líneas (`L123`) de este archivo y ZiGrep encuentra el resto.
- `resumen` — checkpoint Markdown con los siete encabezados de compactación
  de ISyCode (Objective, Requirements, Earlier Checkpoint, Decisions,
  Work State, Next Move, Relevant Files, Important Context).
- `historial` — el arreglo de mensajes a enviar: sistema, checkpoint y
  mensajes recientes, sin separar una llamada de su resultado.
- `sesion` — el mismo checkpoint desde el archivo Markdown que la TUI
  guarda por conversación.

## Cómo gana su lugar una línea

Por regla, no por competencia:

- los pedidos de la persona (el último completo, los demás recortados con
  reparto justo; los acuses viejos se omiten),
- los errores abiertos (llamada fallida sin un éxito posterior de la misma
  llamada),
- el último resultado de cada prueba/build/check,
- la lista de tareas tal como el agente la dejó,
- los archivos tocados, sin ruido.

El resto del presupuesto es una cobertura voraz ponderada: una línea vale
los identificadores que trae y que nada de lo anterior ya dijo, más un bono
por pista (resultados y decisiones suben, narración baja). Las pistas se
buscan con el motor regex de ZiGrep, una pasada por pista. Los pesos viven
declarados en `pesos.zig`.

## Evidencia (reportada, sesión de Claude del 24 dic 2026)

Corpus: 199 resúmenes de CompactNVIDIA, 107 conversaciones originales de
Claude y 26 de AGY para comparar. En 135 pares, las compactaciones con IA
conservan 57 % de los pedidos, la mitad de los archivos tocados y la mitad
de lo que el agente necesitó después (Claude; en AGY bastante menos).

Al mismo tamaño, isycompact guarda 9 de cada 10 pedidos y casi todos los
archivos, en unos 17 ms; compacta 3 MB en 40 ms. Estas cifras son las
reportadas por esa sesión; el corpus y el arnés de medición no están en
este repo, así que quedan como REPORTED hasta re-medir con recibo.

## Integración

- TUI: `_summarize_older` prueba isycompact primero y el modelo queda de
  respaldo (binario ausente, o instrucciones de compactación de la persona
  que solo un modelo puede honrar). El texto completo queda junto al
  archivo de contexto de sesión (`<sesión>.compact.txt`, y `-2`, `-3`…
  cuando la numeración reinicia, para no romper citas anteriores).
- IDE: `ConversationService` compacta el historial de cable antes de cada
  turno cuando pasa el límite (96 000 caracteres por defecto, ajustable
  con `ISYCODE_ISYCOMPACT_LIMITE_CHARS`), y guarda el texto completo en
  `.isycode-ide/isycompact/<sesión>.txt`.
- Todo es fail-closed: sin binario, con `ISYCODE_ISYCOMPACT=0`, con timeout
  o con salida que no valida, se usa el camino anterior sin cambios.

## Construir

```sh
python -m isycode.isycompact build    # zig 0.16 en PATH
python -m isycode.isycompact status
zig build test                        # en este directorio
```
