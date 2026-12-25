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

## Evidencia (25 dic 2026)

Medido en la PC de Danny con sus conversaciones reales: 109 de Claude y 26 de
AGY, cada una con el resumen que CompactNVIDIA hizo de ella. Los scripts están
en `medicion/`; las conversaciones son privadas y no se publican. Los pesos se
ajustaron con 93 conversaciones de Claude; las otras 16 y las de AGY no se
tocaron.

Contra CompactNVIDIA, al mismo tamaño (`comparar.py`), cuánto sigue ahí:

| Grupo | Quién | Pedidos | Último pedido | Archivos | Errores abiertos | Lo que el agente usó después |
|---|---|---|---|---|---|---|
| Claude, ajuste (93) | CompactNVIDIA | 59 % | 64 % | 51 % | 8 % | 50 % |
| | isycompact | 94 % | 91 % | 99 % | 34 % | 63 % |
| Claude, prueba (16) | CompactNVIDIA | 40 % | 56 % | 53 % | 5 % | 54 % |
| | isycompact | 86 % | 94 % | 99 % | 12 % | 64 % |
| AGY (26) | CompactNVIDIA | 20 % | 33 % | 21 % | 0 % | 0 % |
| | isycompact | 82 % | 86 % | 92 % | 37 % | 29 % |

Tarda unos 12 ms por conversación.

Contra acortar resultados viejos, que es lo que el IDE hacía dentro de un turno
(`comparar_ide.py`, 134 conversaciones que no caben enteras):

| Presupuesto | Camino | Caben | Tokens (mediana / máx.) | Pedidos | Archivos | Errores | Lo que usó después |
|---|---|---|---|---|---|---|---|
| 25 000 | solo acortar | 54 % | 24 278 / 74 758 | 100 % | 97 % | 100 % | 81 % |
| | acortar y, si no cabe, isycompact | 100 % | 19 111 / 24 806 | 98 % | 98 % | 95 % | 80 % |
| 16 000 | solo acortar | 16 % | 24 278 / 74 758 | 100 % | 97 % | 100 % | 80 % |
| | acortar y, si no cabe, isycompact | 100 % | 12 066 / 15 945 | 96 % | 99 % | 81 % | 75 % |

25 000 es lo que el IDE se permite por paso cuando el proveedor da unos
100 000 tokens por minuto.

## Dónde pierde contra un modelo

- No entiende: escoge líneas que ya se escribieron, no saca conclusiones. Un
  modelo enlaza causas, dice qué quedó sin comprobar y qué decisión anuló a
  otra. Eso se vio leyendo pares a ojo; los números de arriba no lo miden.
- Si el agente trabajó sin explicar nada, el resumen es una lista de archivos y
  comandos.
- La medida cuenta palabras e identificadores, así que favorece a quien copia
  tal cual. «Lo que el agente usó después» favorece al modelo, porque el agente
  siguió trabajando a partir de su resumen.
- Los errores abiertos son lo más flojo en espacios chicos: a unos 3 000 tokens
  entra uno de cada tres, o menos.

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
- IDE, dentro de un turno: antes de cada llamada se acortan los resultados
  viejos y, si aún no cabe en el presupuesto, lo viejo pasa a un checkpoint
  (`Agent._fit_context`). Lo último que pidió la persona queda entero. Solo
  pasa si antes se pudo guardar el texto completo, y el agente puede releer
  ese archivo, y solo el de su conversación, con su herramienta de leer.
- Todo es fail-closed: sin binario, con `ISYCODE_ISYCOMPACT=0`, con timeout
  o con salida que no valida, se usa el camino anterior sin cambios.

## Construir

```sh
python -m isycode.isycompact build    # zig 0.16 en PATH
python -m isycode.isycompact status
zig build test                        # en este directorio
```
