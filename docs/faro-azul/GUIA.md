# Faro Azul

Abre `isycode` en una terminal con color y Unicode. El faro aparece en la
bienvenida si el chat deja al menos 52 columnas y 8 filas libres. Prueba a
ocultar la barra lateral para ganar espacio. La escena se adapta al ancho.
Si caben pocas filas, conserva la luna y el faro y recorta la orilla inferior.

Cada ciclo dura dieciséis segundos. A los tres segundos el haz apunta
hacia ti. El centro de la linterna se vuelve blanco y la luz dorada ilumina
el pueblo. Durante cuatro segundos el faro mantiene el ángulo mientras una
chispa escribe ISYCODE y deja una estrella en la O. El tren, el velero y los
reflejos siguen en movimiento. Al desvanecerse el nombre, el haz gira hacia
la izquierda.
El chat y los controles mantienen sus colores.

La animación se pausa bajo los diálogos y queda fija al pasar al historial.
Activa **Movimiento reducido** en los ajustes para ver el fotograma inicial.
En modo ASCII se muestra el resumen de estado.

## Editar la escena

Cada fotograma es un programa ISyVG independiente. En el generador
`scripts/faro_azul.py`, las coordenadas de la linterna, la luna y el horizonte
se fijan en `LAMP`, `MOON` y `SEA`. La fase va de 0 a 1 en dieciséis segundos.
La fase 1 vuelve a la fase 0. Los trazos de cada letra se definen en
`LETTERING`. En `program`, cada valor de `pen.zoom` controla cuánto se acerca
un plano al espectador. Las montañas quedan fijas y la orilla se desplaza
más que el puente. La perspectiva converge en la linterna. En terminales
estrechas, el encuadre se abre gradualmente para que quepa el rótulo.

Para variar las casas, edita las listas de `near_shore`. Cada entrada indica
posición, escala y tipo de edificio. `cabin` es la cabaña clásica, `chalet`
tiene tejado triangular, `shop` lleva toldo y `clock` añade la torre con reloj.
La taberna (`tavern`) tiene un letrero oscilante y chimenea.

Desde la raíz de ISyCode, con el paquete de ISyVG disponible en Python,
genera un programa editable y compílalo a SVG.

```bash
python3 scripts/faro_azul.py faro.isyvg --phase 0.375
python3 -m isyvg.cli run faro.isyvg -o faro.svg
```

Para preparar la versión de terminal, el generador usa también PyGObject,
librsvg y GdkPixbuf. Estos convierten los SVG de ISyVG a una secuencia RGB
comprimida. Los fotogramas nocturnos guardan las diferencias respecto al
inicio del ciclo. El tramo iluminado usa como referencia el primer fotograma
del destello dorado.

```bash
python3 scripts/faro_azul.py faro-prueba.rgbz
python3 -m pytest -q tests/test_faro_azul.py tests/test_startup_art.py
```

Las pruebas leen la secuencia instalada en `src/isycode/assets/faro_azul.rgbz`.
Para comprobar una reconstrucción idéntica compara los dos archivos con
`cmp faro-prueba.rgbz src/isycode/assets/faro_azul.rgbz`. La aplicación solo
necesita la secuencia ya compilada y la convierte a cuadrantes de terminal
a cinco fotogramas por segundo. Si la secuencia falta o está dañada, se
conserva el paisaje estático anterior como respaldo.
