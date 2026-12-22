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

La animación se pausa bajo los diálogos y cuando la ventana pierde el foco. Queda
fija al pasar al historial.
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

## La aldea navideña

Del 1 de diciembre al 6 de enero, la portada usa
`src/isycode/assets/faro_navidad.rgbz`. Es la misma geografía de noche, con
nieve, luces y árbol. La genera `scripts/faro_navidad.py`. Si falta o está
dañada, aparece el Faro Azul de siempre.

El título se escribe con una pluma caligráfica de punta ancha y la Y es un abeto
de copa abierta. Las letras están en la isla, detrás de la orilla cercana. Por
eso los pinos y los tejados las tapan, y el agua devuelve su luz. En una ventana
baja, la cámara desciende hasta ellas.

El trineo cruza el cielo en la primera vuelta y después en una de cada cuatro.
Sus cuadros van al final del atlas, tras los 80 del ciclo.

En el chat, el nombre ISyCode lleva un copo en lugar del destello.

```bash
python3 scripts/faro_navidad.py navidad.isyvg --phase 0.1
python3 scripts/faro_navidad.py navidad-prueba.rgbz
python3 scripts/faro_real.py navidad-real-prueba.rgbz
```

El volumen lo añade `scripts/faro_luz.py`, que necesita NumPy y SciPy. Dibuja
cada programa ISyVG dos veces: con sus colores y con un número por trazo. Con esos
números calcula el relieve, las sombras de contacto, la bruma de los planos
lejanos, los reflejos del agua y la luz de ventanas y foquitos. `LAYERS` fija la
bruma, el relieve y el grano de cada capa. Los programas `.isyvg` conservan los
colores planos. Cada atlas tarda uno o dos minutos en compilarse.

En esas fechas también se encienden foquitos en la línea superior de los marcos,
o en la inferior si no hay otra. Sustituyen algunos guiones del propio marco,
así que no ocupan filas ni columnas. Los marcos de menos de 24 columnas y los
botones no los llevan. Tampoco las ventanas que piden una decisión: solo se
encienden las que figuran en `LIT_SCREENS`, en `src/isycode/festive.py`. Con
movimiento reducido quedan fijos y en modo ASCII no aparecen.

Todos comparten un reloj, que repinta una línea por cada marco a la vista.

Se apagan en Configuración, Preferencias, Luces navideñas. Ese ajuste también
devuelve la portada de todo el año. Para probar fuera de temporada, arranca
con `ISYCODE_SEASON=on`. Con `off` se desactiva aunque sea diciembre.

## Imagen real en kitty

En kitty, la aldea navideña se muestra como una imagen de 1200 × 480 píxeles. Al
arrancar, ISyCode pregunta a la terminal si admite imágenes. Si no responde, usa
las celdas de siempre. Los cuadros están en
`src/isycode/assets/faro_navidad_real.rgbz`, con 256 colores para la noche y otros
256 para el título. Con movimiento reducido se ve la imagen fija.

Dentro de tmux o por SSH se usan celdas. También en el Faro Azul del resto del
año, que no tiene imagen propia. Para ver celdas en kitty, arranca con
`ISYCODE_CELLS=sextants`. Con `ISYCODE_CELLS=image` se pregunta también a otras
terminales, como Ghostty. Solo se ha probado en kitty 0.32.

## Tamaño de los píxeles

Una celda de terminal admite dos colores. Con cuadrantes se reparte en 2 × 2
píxeles. Con sextantes, en 2 × 3, y el dibujo gana un tercio más de detalle
vertical. ISyCode usa sextantes en VTE 0.76 o posterior (GNOME Terminal),
kitty, Ghostty, WezTerm y foot. En las demás terminales conserva los cuadrantes.
Si aparecen recuadros vacíos, arranca con `ISYCODE_CELLS=quadrants`. Para
probar sextantes en otra terminal, usa `ISYCODE_CELLS=sextants`.
