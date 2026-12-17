# Noche de vinilo

Abre una nueva sesión con `isycode`. El gato está a la izquierda del cuadro de ideas. Para ver todo el cuarto usa una terminal con color real y caracteres Unicode. Con 190 columnas y 41 filas se ven la lámpara, el gato y la ventana.

## Probar la animación sin usar un modelo

Desde la raíz de ISyCode, con las dependencias del proyecto instaladas, ejecuta

```sh
PYTHONPATH=src python3 scripts/lofi_cat.py --preview
```

La demo reproduce un ciclo y termina sola. No abre un chat ni llama a herramientas.

| Actividad del chat visible | Reacción |
| --- | --- |
| En reposo | Se acurruca y duerme. |
| Esperando al proveedor o pensando | Pasea junto a la ventana. |
| Comandos, MCP y otras herramientas | Empuja el ovillo rosa. |
| Lectura, búsqueda, estado o diferencias de Git | Sigue una luciérnaga. |
| Edición o respuesta que llega por partes | Teclea en el portátil. |

Una llamada breve conserva su gesto durante casi un segundo si sigue el turno. La siguiente llamada puede cambiarlo antes. El gesto indica actividad, sin afirmar que la operación haya tenido éxito.

## Si se ve el gato pequeño

La habitación usa cinco filas a partir de 112 columnas y 36 filas, siempre que el indicador tenga al menos 20 columnas útiles. En terminales estrechas o con el modo ASCII se conserva la vista compacta. Los avisos largos tienen prioridad sobre el dibujo. Con movimiento reducido el gato permanece quieto.

## Regenerar el arte

La terminal usa el archivo incluido en `src/isycode/assets/lofi_cat.rgbz`. Solo para regenerarlo hacen falta el módulo Python de ISyVG, PyGObject y librsvg. Desde la raíz del proyecto ajusta la ruta al módulo. Usa nombres de salida libres.

```sh
export PYTHONPATH="src:/ruta/a/ISyVG"
python3 scripts/lofi_cat.py --clip yarn --tick 3 ovillo.isyvg
python3 scripts/lofi_cat.py cuarto.rgbz
cmp cuarto.rgbz src/isycode/assets/lofi_cat.rgbz
```

El primer comando de Python guarda un fotograma editable. El segundo compila todas las poses. Si ambos archivos de animación coinciden, `cmp` termina sin imprimir nada.
