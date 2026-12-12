# Separación de las tablas de SAP a su propia D1

**Fecha:** 2026-12-11

## Qué se hizo

Cinco tablas salieron de `naturisa-db` y viven ahora en una base D1 propia,
**`naturisa-sap-movimientos`** (`6f307942-86a4-4904-a8c5-b956b223ea96`), expuesta en el
Worker como el binding **`env.sap`**.

| Tabla | Filas al migrar |
|---|---|
| `consumo_balanceado` | 310.726 |
| `sap_movimientos` | 188.662 |
| `consumo_insumos` | 92.205 |
| `consumo_combustible` | 37.428 |
| `sap_sync_control` | 1 |

### Segunda tanda, el mismo día

Horas después se movieron cinco tablas más, las que alimentan los dashboards de consumos
de insumos y combustible. La idea es que **todo lo que da de comer a esas dos pantallas
viva en la misma base**, que es la única forma de poder cruzarlas por SQL si algún día
hace falta.

| Tabla | Filas al migrar | Quién la usa |
|---|---|---|
| `centro_costo` | 4.897 | dashboard combustible; la escribe el cron liviano desde Data Maestra |
| `centro_costo_estructura` | 2.648 | dashboard combustible (KS13) |
| `centro_costo_reparto` | 0 | dashboard combustible |
| `combustible_tipo_equipo` | 1 | dashboard combustible |
| `historial_ha` | 292 | dashboard insumos y `/db/tendencias`; la escribe `snapshotHaMensual` |

Se comprobó con una búsqueda en todo `C:\Scripts` que **ninguna otra cosa las consume**:
cada ruta aparece en exactamente un dashboard y en `worker.js`, y en ningún sitio más.

También se añadió `orden_ciclo`, espejo local de `orden_control` (que se queda en
`naturisa-db`). Hace falta porque la derivación de `consumo_insumos` necesita el
`id_ciclo` dentro de la misma base; ver `schema_orden_ciclo.sql`.

De paso: `handleDbHaManual` (`/db/ha-manual`) **no tiene ruta registrada** — es código
muerto, y la tabla `ha_manual` ni siquiera existe en D1. Se dejó apuntando a `env.sap`
por coherencia, pero nadie la llama.

Todo lo demás —ciclos, piscinas, sucursales, orden_control, layers, usuarios, clima,
mareas…— se queda en `naturisa-db` con el binding `env.db`.

## Por qué se pudo separar

Porque **ninguna consulta las cruzaba**. Las 14 sentencias que tocaban estas tablas eran
todas de una sola tabla: ni un `JOIN`, ni un `batch` que mezclara tablas de los dos
grupos. Eso es lo que hacía la separación viable, y es la condición que hay que volver a
comprobar antes de mover cualquier otra tabla.

## La regla que no se puede romper

**D1 no permite `JOIN` entre bases distintas.** Si algún día hace falta cruzar
movimientos de SAP con ciclos o piscinas, hay que traer las dos partes al Worker y
unirlas en JavaScript. Ya hay dos sitios que lo hacen y sirven de ejemplo:

- `handleDbTendencias` — lee `ciclos` de `env.db`, `historial_ha` y `consumo_insumos` de
  `env.sap`, y los cruza con el mapa `cicloInfo`.
- `refrescarConsumoBalanceado` — lee `sucursales`, `ciclos` y `piscinas` de `env.db`,
  y escribe en `consumo_balanceado` de `env.sap`.
- `snapshotHaMensual` — lee `piscinas` y `sucursales` de `env.db`, escribe `historial_ha`
  en `env.sap`.
- `completarOrdenCiclo` — lee `orden_control` de `env.db` y lo espeja en `orden_ciclo`
  de `env.sap`, que es lo que permite que la derivación de consumos sea SQL puro.

## Lo que NO cambió

Las URLs. `/db/sap-movimientos`, `/db/consumo-insumos`, `/db/tendencias` y todas las
demás responden igual que antes. Ningún cliente —el extractor, los dashboards, los
scripts— necesitó tocarse. El cambio es interno al Worker.

## Cómo se hizo

```bat
wrangler d1 create naturisa-sap-movimientos
wrangler d1 export naturisa-db --remote --table <tabla> --output respaldo_migracion/<tabla>.sql
wrangler d1 execute naturisa-sap-movimientos --remote --yes --file=respaldo_migracion/<tabla>.sql
wrangler d1 execute naturisa-sap-movimientos --remote --yes --file=respaldo_migracion/indices.sql
```

> **`wrangler d1 export` NO exporta los índices.** Solo saca `CREATE TABLE` e `INSERT`.
> Sin `indices.sql` las tablas llegan completas pero sin un solo índice, y toda consulta
> por fecha o por orden pasa a ser un barrido de la tabla entera. Es el tipo de fallo que
> no da error: solo se vuelve lento, y meses después.

## Verificación

No basta con contar filas: se compararon agregados en las dos bases y salieron idénticos
hasta el último decimal.

| | Origen | Destino |
|---|---|---|
| claves distintas en `sap_movimientos` | 188.662 | 188.662 |
| `SUM(importe)` de `sap_movimientos` | 960.911,69 | 960.911,69 |
| `SUM(cantidad)` de `sap_movimientos` | 1.137.009,649 | 1.137.009,649 |
| `SUM(kilogramos)` de `consumo_balanceado` | 205.700.400 | 205.700.400 |
| `SUM(importe)` de `consumo_insumos` | 6.952.473,68 | 6.952.473,68 |
| `SUM(cantidad)` de `consumo_combustible` | 7.611.453,471 | 7.611.453,471 |
| índices | 13 | 13 |

Después del despliegue se comprobó que las escrituras van a la base nueva: una corrida del
extractor subió 16 filas y la base nueva pasó a 188.678 mientras la vieja se quedó
congelada en 188.662.

### Verificación de la segunda tanda

Conteos y agregados idénticos en origen y destino:

| | Origen | Destino |
|---|---|---|
| `centro_costo` | 4.897 | 4.897 |
| `centro_costo_estructura` | 2.648 | 2.648 |
| `centro_costo_reparto` | 0 | 0 |
| `combustible_tipo_equipo` | 1 | 1 |
| `historial_ha` filas / `SUM(ha)` | 292 / 95.911 | 292 / 95.911 |

Las once rutas afectadas responden 200 con los mismos conteos que antes, incluida
`/db/tendencias`, que ahora cruza `ciclos` de una base con `historial_ha` y
`consumo_insumos` de la otra y devuelve **los mismos valores hasta el último decimal**.

Las dos escrituras que cambiaron de base se probaron de verdad corriendo
`POST /db/refrescar-liviano`: devolvió `centrosCosto: 4897` y el sello de `historial_ha`
pasó de las 19:00 a las 21:46. Las dos escriben ya en la base nueva.

## Pendiente

Las diez tablas **siguen existiendo en `naturisa-db`** como copia inerte: nadie las lee
ni las escribe. Borrarlas es el último paso y está sin hacer a propósito, para tener a
dónde volver si aparece algo que todavía las usaba.

Los `.sql` exportados están en `respaldo_migracion/` (259 MB, primera tanda) y
`respaldo_migracion2/` (2,4 MB, segunda). Son el respaldo de verdad: una vez que se
borren las tablas, eso es lo único que queda del estado previo.

```sql
-- Cuando se confirme que todo funciona:
DROP TABLE IF EXISTS sap_movimientos;
DROP TABLE IF EXISTS sap_sync_control;
DROP TABLE IF EXISTS consumo_balanceado;
DROP TABLE IF EXISTS consumo_insumos;
DROP TABLE IF EXISTS consumo_combustible;
-- segunda tanda
DROP TABLE IF EXISTS centro_costo;
DROP TABLE IF EXISTS centro_costo_estructura;
DROP TABLE IF EXISTS centro_costo_reparto;
DROP TABLE IF EXISTS combustible_tipo_equipo;
DROP TABLE IF EXISTS historial_ha;
```

> `centro_costo` e `historial_ha` las escriben crons. Mientras sigan en `naturisa-db` sin
> borrar, **no se actualizan**: el worker ya escribe solo en la base nueva. Si algún día
> se vuelve atrás, esas dos copias estarán desfasadas desde el 2026-12-11.
