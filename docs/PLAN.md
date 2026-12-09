# Plan de implementación: café y salud

Vamos a cargar el CSV en Postgres sin perder ninguna fila y a servir los datos con una API que permita filtrarlos y recorrerlos por páginas.

- **Estado:** aprobado. T1 a T10 terminadas.
- **Referencia principal:** el [ejercicio del README](../README.md#ejercicio-español). Si este plan lo contradice preguntas al usuario para decidir que hacer y muestras las opciones del README.
- **Documento que se entrega:** `NOTES.md`, breve. Este archivo es la guía de trabajo.

## Cómo usar este plan

1. Seguir las tareas en orden, de T1 a T10.
2. Para cada comportamiento: escribir una prueba que falle, el código mínimo que la haga pasar y después mejorarlo.
3. Marcar un criterio solo después de comprobar el resultado.
4. Terminar cuando se cumpla la [definición de terminado](#definición-de-terminado).

## Términos que conviene conocer

| Término | Qué significa aquí |
| --- | --- |
| **Loader** | El script de Python que lee el CSV y lo guarda en Postgres |
| **Auditoría** | Tabla que guarda las filas no cargadas y los valores originales |
| **Transacción** | Grupo de cambios que se guarda completo o no se guarda |
| **`COPY`** | La forma rápida de Postgres para recibir muchas filas |
| **Upsert** | Insertar un registro o, si ya existe, actualizarlo |
| **Hash** | Huella que identifica el contenido exacto de un archivo |
| **Cursor** | Forma de paginar: «dame los siguientes registros después de este ID» |
| **Índice** | Estructura que acelera búsquedas, pero hace más lenta la escritura |

## Resultado esperado de la carga

Estos números salen de simular las reglas del plan sobre `data/coffee_health_raw.csv`.

| Resultado | Filas | Dónde queda |
| --- | ---: | --- |
| Cargadas | 9.975 | `coffee_records` (56 con el formato corregido) |
| Inválidas | 25 | `ingest_audit` |
| Reemplazadas: mismo ID, distintos valores | 4 | `ingest_audit` |
| Duplicados exactos | 8 | `ingest_audit` |
| En blanco | 3 | `ingest_audit` (solo el número de línea) |
| **Total de líneas después del encabezado** | **10.015** | |

Motivos de las 25 inválidas: edad (7), horas de sueño (4), género (3), IMC (3), pulso (3), cantidad de columnas (3) y tabaquismo (2).

## Qué pide el README y dónde lo resolvemos

Los números de línea corresponden a la versión en inglés del README.

| Req. | Qué pide | Línea | Tarea |
| --- | --- | ---: | --- |
| R1 | Esquema, restricciones e índices bien pensados | 135 | T1, T8 |
| R2 | Loader en Python que valida antes de insertar | 137–138 | T2, T3 |
| R3 | Continuar ante filas inválidas e informar línea y motivo | 139 | T2, T3, T4 |
| R4 | Poder ejecutarlo dos veces sin duplicar | 140 | T4 |
| R5 | Resumen final que coincida con la base de datos | 141, 149 | T4 |
| R6 | Decidir y documentar los casos ambiguos | 151 | D2, T9 |
| R7 | Filtros útiles | 157 | T5 |
| R8 | Paginación obligatoria | 158 | T5 |
| R9 | Respuestas con Pydantic y errores `422` claros | 159 | T5 |
| R10 | Endpoint de resumen (opcional) | 160 | T6 |
| R11 | Pruebas de validación sin base de datos | 166 | T2 |
| R12 | Prueba de la API contra la base real | 167 | T5 |
| R13 | Anotaciones de tipo y `make lint` en verde | 168 | Todas, T10 |
| R14 | Razonamiento sobre la escala | 174–177 | T7, T8, T9 |
| R15 | Que funcionen `db-reset`, `load` y `dev`, y pase `make test` | 189–190 | T10 |
| R16 | `NOTES.md` breve | 191 | T9 |

**Lo que agregamos:** la tabla de auditoría (D1), para no perder datos, y la respuesta `503` (T7), para que la API soporte fallos de la base de datos.

## Decisiones

| ID | Decisión | Por qué | Qué cuesta |
| --- | --- | --- | --- |
| D1 | Guardar en `ingest_audit` toda fila no cargada, tal como llegó | No se pierden datos y los valores erróneos no distorsionan los resultados | Más almacenamiento, solo para excepciones |
| D2 | Si un ID tiene valores contradictorios, gana la última versión cargada; la anterior queda en auditoría | No hay fecha que indique cuál es más reciente; la misma regla sirve para repetidos y recargas | Cargar un archivo viejo reemplaza valores nuevos |
| D3 | Corregir solo el formato, nunca adivinar (`4O` no se convierte en `40`) | Adivinar sería inventar datos de salud | 25 filas deben revisarse en el origen |
| D4 | Leer una línea a la vez, en bytes | Una comilla sin cerrar o un byte dañado afecta solo a esa línea | Los campos no pueden contener saltos de línea; en este CSV no los hay |
| D5 | Una transacción por carga | Un fallo nunca deja datos a medias | Una carga grande que falla empieza de nuevo |
| D6 | Paginar con cursor por `id` | Las páginas lejanas evitan el costo de `OFFSET` | No se puede saltar a una página cualquiera |
| D7 | Usar `numeric` sin escala fija para los decimales | Evita redondeos silenciosos | Un poco más de almacenamiento |
| D8 | Sin ORM, colas, caché ni dependencias nuevas | Hoy no hacen falta (KISS, YAGNI) | El SQL se escribe a mano |
| D9 | Mantener el loader en Python y no usar Polars; comparación en [NOTES.md](../NOTES.md#por-qué-no-usamos-polars) | El CSV carga en 0,6 s y Polars complica no perder filas dañadas | La limpieza es unas 4 veces más lenta con millones de filas |
| D10 | Cada endpoint pide su conexión, en vez de recibirla de la plantilla | Con 300 peticiones a la vez, el diseño original perdía 120 y se bloqueaba 30 s | Dos líneas más por endpoint |

### Rangos aceptados

Los límites están incluidos. Se comprueban en Python y también en la base de datos.

| Campo | Rango | Campo | Rango |
| --- | --- | --- | --- |
| Edad | 18–110 años | Café | 0–20 tazas/día |
| Sueño | 1–20 horas | Cafeína | 0–2.000 mg/día |
| IMC | 10–80 | Actividad | 0–80 horas/semana |
| Pulso | 25–200 ppm | | |

### Correcciones de formato aceptadas

Espacios y tabulaciones sobrantes, mayúsculas y minúsculas, y los booleanos `yes`, `no`, `y`, `n`, `true` y `false`.

## Tareas

### T1. Esquema

**Objetivo:** que la base de datos solo acepte datos válidos.

**Archivos:** `db/init/001_coffee_records.sql` (reemplaza el ejemplo), `tests/test_schema.py`, `tests/conftest.py`. También se retiran el endpoint, la prueba y las menciones de `notes`.

- [x] `coffee_records` usa `id` como clave primaria y guarda el hash del archivo y la línea de origen.
- [x] `ingest_audit` guarda hash, línea, evento, motivo y los datos originales o anteriores; su clave es `(hash, línea, evento)`.
- [x] Postgres acepta los dos límites de cada rango y rechaza los valores que los superan.
- [x] Las pruebas usan un esquema propio: las tablas reales tienen las mismas filas antes y después.
- [x] Después de `make db-reset` existen las dos tablas.

### T2. Reglas de limpieza

**Objetivo:** decidir si cada fila se carga, se corrige o se rechaza.

**Archivos:** `app/domain.py`, `app/ingest/cleaning.py`, `tests/test_cleaning.py`.

- [x] Cada columna tiene al menos una prueba válida y una inválida.
- [x] Cada corrección de formato tiene una prueba.
- [x] Una fila con varios errores los informa todos.
- [x] Columnas de más o de menos, comillas sin cerrar, bytes nulos y texto que no es UTF-8 producen un rechazo, no un fallo del programa.
- [x] Las pruebas pasan con Postgres detenido.

### T3. Loader: lectura

**Objetivo:** llevar todas las líneas del CSV a una tabla temporal.

**Archivos:** `app/ingest/loader.py`, `tests/test_loader.py`. **Requiere:** T1 y T2.

- [x] Todas las líneas después del encabezado llegan a la tabla temporal mediante `COPY`.
- [x] Si hay una línea dañada en medio del archivo, las siguientes se cargan.
- [x] Si el archivo no existe o el encabezado es incorrecto, el programa termina con error y no cambia nada.

### T4. Loader: carga, auditoría y resumen

**Objetivo:** guardar los datos, conservar las excepciones y demostrar que no falta nada.

**Archivos:** `app/ingest/loader.py`, `scripts/load_data.py`, `tests/test_loader.py`. **Requiere:** T3.

- [x] `make load` muestra los números del [resultado esperado](#resultado-esperado-de-la-carga).
- [x] `select count(*)` devuelve 9.975 en `coffee_records`.
- [x] Cada fila no cargada tiene su línea y motivo en `ingest_audit`.
- [x] Una segunda ejecución no cambia la cantidad de filas de ninguna tabla.
- [x] Si otro archivo modifica un registro, los valores anteriores quedan en `ingest_audit`.
- [x] Si los resultados no suman las líneas leídas, se cancela todo y el programa termina con error.
- [x] Dos cargas simultáneas se ejecutan una después de la otra.

### T5. API: lista de registros

**Objetivo:** consultar los registros con filtros y paginación.

**Archivos:** `app/records/{schemas,repository,router}.py`, `app/main.py`, `tests/test_records_api.py`. **Requiere:** T1.

`GET /records` acepta `after_id`, `limit` (de 1 a 200) y estos filtros:

- **Selección múltiple:** país, género, calidad del sueño, estrés, problemas de salud y ocupación.
- **Sí o no:** tabaco y alcohol.
- **Mínimo y máximo:** edad, café, horas de sueño e IMC.

- [x] Cada filtro tiene una prueba, y combinarlos reduce el resultado.
- [x] Recorrer todas las páginas devuelve cada registro exactamente una vez.
- [x] Rangos invertidos, parámetros desconocidos, categorías inválidas y un `limit` fuera de rango devuelven `422`.
- [x] Los valores se envían a SQL como parámetros, nunca pegados al texto de la consulta.

### T6. API: resumen

**Objetivo:** obtener promedios por grupo.

**Archivos:** los mismos de T5. **Requiere:** T5.

- [x] `GET /records/summary` devuelve conteo y promedios por país, consumo de café u otra categoría.
- [x] Acepta los mismos filtros que `/records`.
- [x] La suma de los grupos coincide con el total de registros filtrados.

### T7. Resiliencia

**Objetivo:** que la API responda con claridad y se recupere si falla Postgres.

**Archivos:** `app/config.py`, `app/db.py`, `app/main.py`, `app/records/router.py`, `tests/test_resilience.py`. **Requiere:** T5.

- [x] Si no hay conexiones libres o una consulta tarda demasiado, responde `503`, no `500`.
- [x] Al detener Postgres responde `503`; al iniciarlo vuelve a `200` sin reiniciar la API (prueba manual).
- [x] 100 peticiones simultáneas a `/records` terminan sin ningún `500`.

### T8. Escala

**Objetivo:** tomar decisiones de rendimiento con mediciones.

**Archivos:** `db/init/001_coffee_records.sql` (índices), `NOTES.md`. **Requiere:** T4 y T6. Se usa una base de datos temporal.

- [x] Están medidos el tiempo de carga y la memoria máxima con 1 millón de filas.
- [x] La memoria máxima con 1 millón de filas no supera 1,5 veces la de 100.000.
- [x] Está medida la página 1 frente a la 50.000, y un filtro amplio frente a uno muy selectivo.
- [x] Está medido el resumen y se indica cuándo superaría el límite de tiempo.
- [x] La comparación con Polars, con sus mediciones, está en `NOTES.md`.
- [x] Cada índice tiene registrados su mejora en `EXPLAIN` y su costo de escritura; los que no ayudan se eliminan.

### T9. NOTES.md

**Objetivo:** explicar la solución a quien la revise.

**Archivos:** `NOTES.md`. **Requiere:** T8.

- [x] Explica el esquema, la limpieza y los rechazos, los filtros y la paginación, y la escala.
- [x] Declara los supuestos de D2 y de los rangos aceptados.
- [x] Se lee en menos de cinco minutos (unas 1.000 palabras como máximo).

### T10. Comprobación final

**Objetivo:** confirmar que todo funciona desde cero.

**Requiere:** T1 a T9.

- [x] `make db-reset && make load && make dev` funciona con una base de datos limpia.
- [x] `make test` y `make lint` pasan.

## Riesgos conocidos

| Riesgo | Qué haremos |
| --- | --- |
| `make db-reset` también borra la auditoría | Conservar los CSV originales |
| Una carga muy grande falla cerca del final | Medirla en T8 y documentar la carga por lotes |
| La API no tiene autenticación | Es aceptable solo para uso local con datos sintéticos |

## Definición de terminado

- [x] Los requisitos R1 a R16 tienen su tarea completada.
- [x] Todas las líneas del archivo original están contabilizadas.
