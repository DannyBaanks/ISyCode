# El faro y la aldea del IDE

Son las escenas propias de ISyCode, las mismas de la terminal. Salen de los programas
vectoriales `scripts/faro_azul.py` y `scripts/faro_navidad.py`, con la luz de
`scripts/faro_luz.py`. No usan imágenes de terceros.

- `bahia-*.webp`: la portada, sin nada de lo que se mueve. `-frente` es lo que tapa el haz.
- `faro-*.webp` y `casa-*.webp`: las piezas de la bahía del proyecto. `-apagada` tiene las ventanas oscuras.
- `navidad` se usa del 1 de diciembre al 6 de enero y `azul` el resto del año.

Para volver a generarlas hacen falta NumPy y SciPy:

```bash
cd ide
QT_QPA_PLATFORM=offscreen python packaging/render_scenery.py /tmp/escena
```
