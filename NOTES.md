# Notas de la solución

El loader guarda en Postgres los datos válidos y conserva aparte todo lo que no cargó: **ninguna fila se pierde**. La API los sirve con filtros, paginación y promedios.

```bash
make setup && make db-reset && make load && make dev   # http://localhost:8000/docs
make test && make lint                                 # con la base encendida
```

| Resultado de `make load` | Líneas |
| --- | ---: |
| Cargadas (56 con el formato corregido) | 9.975 |
| Inválidas | 25 |
| Mismo ID con otros valores | 4 |
| Duplicados exactos | 8 |
| En blanco | 3 |
| **Total** | **10.015** |

## Esquema

- **`coffee_records`:** un registro válido por persona, con `id` como clave primaria. Restricciones `CHECK` repiten las reglas de Python como última defensa. Los decimales son `numeric` sin escala, para no redondear.
- **`ingest_audit`:** las líneas no cargadas o corregidas, tal como llegaron, con su número y motivo. También los valores que otra carga reemplaza.

## Limpieza

**Se corrige solo el formato:** espacios, mayúsculas y booleanos (`yes`, `no`, `Y`). Nunca se adivina: `4O` no se convierte en `40`.

**Se rechaza** lo demás. Las 25 inválidas son por edad (7), sueño (4), género (3), IMC (3), pulso (3), número de columnas (3) y tabaquismo (2). `make load` muestra cada línea con su motivo.

Rangos aceptados, con límites incluidos. Son un supuesto: amplios a propósito, para rechazar solo lo inverosímil.

| Campo | Rango | Campo | Rango |
| --- | --- | --- | --- |
| Edad | 18–110 | Café | 0–20 tazas/día |
| Sueño | 1–20 h | Cafeína | 0–2.000 mg/día |
| IMC | 10–80 | Actividad | 0–80 h/semana |
| Pulso | 25–200 | | |

**IDs contradictorios (4):** se carga la última versión y la otra queda en la auditoría. Es un supuesto, porque ninguna fecha indica cuál es la correcta.

## Revisión humana

**Lo que no se carga no se borra:** queda en `ingest_audit`, separado de los datos válidos, para que una persona lo revise. Se guarda la línea original, su número y el motivo.

La revisión no está implementada. Se haría desde un front end, donde la persona vería cada caso y decidiría:

| Decisión | Ejemplo | Efecto |
| --- | --- | --- |
| **Rechazar** | Edad de 212, sin dato real | No se carga; el original se conserva |
| **Actualizar** | Dos filas con el mismo ID | Corrige el registro existente |
| **Crear** | Edad `4O`, confirmada como 40 | Añade el registro, con las mismas validaciones |

Habría que guardar quién decidió, cuándo y por qué, y evitar que una carga posterior deshaga la decisión.

## Garantías de la carga

- **Todo o nada:** una sola transacción. Si las cuentas no cuadran al final, se cancela.
- **Repetible:** cargar dos veces no cambia nada. Dos cargas simultáneas se ejecutan por turnos.
- **Una línea dañada no afecta a otras:** cada una se interpreta por separado. A cambio, un campo no puede contener saltos de línea.

## API

| Endpoint | Función |
| --- | --- |
| `GET /records` | Registros, paginados |
| `GET /records/summary` | Conteo y promedios por grupo |

- **Filtros:** varios valores de un filtro suman opciones; filtros distintos se combinan. Un parámetro mal escrito devuelve `422`, en vez de ignorarse.
- **Paginación por cursor:** `next_after_id` se envía como `after_id`. No se puede saltar a una página ni se informa el total en cada una; el total está en el resumen.
- **Conexiones:** hasta 10. Si la base falla, no hay conexiones o una consulta supera 5 s, responde `503`, y se recupera sola.
- **Carga concurrente:** la plantilla entregaba la conexión como dependencia y podía bloquearse: cada petición necesitaba un hilo para pedirla y otro para usarla. Ahora usa uno solo. Con 300 peticiones a la vez pasó de 120 errores en 30 s a ninguno en 2 s.

## Escala

Medido con 1 millón de filas (el CSV repetido con IDs nuevos) en un Apple M1 Pro, con los datos ya en memoria.

**Carga:** 27 s y 52 MB de memoria, la misma que con 100.000 filas, porque lee línea a línea. Para 10 millones estimamos unos 4 a 5 minutos.

**Paginación:** la consulta de la página 50.000 tarda 0,03 ms, igual que la primera. Con `OFFSET` tardaría 102 ms.

**Índices:** de cinco probados quedaron dos. Ocupan 26 MB y alargan la carga de 24 a 27 s; con los cinco serían 31 s.

| Índice | Búsqueda | Sin índice | Con índice | Decisión |
| --- | --- | ---: | ---: | --- |
| `age` | 78 años o más | 28 ms | 0,2 ms | **Se conserva** |
| `coffee_intake` | 8 tazas o más | 90 ms | 0,3 ms | **Se conserva** |
| `country, id` | Alemania | 0,1 ms | Sin mejora útil | Se descarta |
| `bmi` | IMC de 38 o más | 54 ms | 55 ms | Se descarta |
| `sleep_hours` | 3 horas o menos | 4 ms | Sin mejora | Se descarta |

## Por qué no usamos Polars

Era unas 4 veces más rápido limpiando (3 s frente a 12,5 s por millón), pero la mitad del tiempo se gasta en Postgres: el total solo bajaba un 37 % (estimado). Además, su lector CSV descartaba columnas sobrantes en modo tolerante, rellenaba las faltantes sin avisar y cancelaba el archivo ante un byte dañado. Este CSV ya carga en 0,6 s.

## Límites conocidos

- **Resumen:** lee todos los registros filtrados (131 ms por millón). Llegaría al límite de 5 s hacia los 38 millones, o antes si la tabla no cabe en memoria. Solución: una vista materializada.
- **Cargas enormes** (por ejemplo, 100 millones de filas): la memoria no crece, pero un fallo al final obliga a repetirlas. Solución: cargar por lotes, aunque se perdería el «todo o nada» del archivo completo.
- **Archivos antiguos:** recargar uno reemplaza valores más nuevos, aunque guarda copia.
- **Cambios de reglas:** si se endurecen, los registros ya cargados no se revisan.
- **Países:** se valida la forma del nombre, no que exista.
- **`make db-reset`** borra también la auditoría: hay que conservar los CSV.
- **Sin autenticación:** solo para uso local.
