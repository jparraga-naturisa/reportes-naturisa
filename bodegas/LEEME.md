# Control de bodegas de producción

Saldo de SAP contra lo que AP1 dice que hay en el muro y la tolva, y lo que se consumió
por voleo. Una fila por finca y material de balanceado:

| Columna | De dónde sale |
|---|---|
| **SAP** | saldo **en vivo** de la bodega de producción (`XX09`) en el portal de SAP |
| **MURO** | `Saldo Muro` del reporte general de AP1, del día pedido |
| **TOLVA** | `Saldo Tolva`, ídem |
| **VOLEO** | `Consumo Voleo`, ídem |
| **CONSUMO AP1 dd/mm** | lo alimentado el **día anterior** según AP1 (`businessType=Consumption`) |
| **CONSUMO SAP dd/mm** | lo que SAP descargó ese mismo día: 261 menos 262 de `sap_movimientos` en D1 |
| **DIF. CONSUMO** | `CONSUMO SAP − CONSUMO AP1`. El faltante de posteo |
| **DIFERENCIA** | `SAP − (MURO + TOLVA + VOLEO + CONSUMO AP1)` |

El consumo del día anterior entra en la resta porque, cuando se mira el saldo, **SAP
todavía no lo ha dado de baja**: ese alimento ya se repartió, pero sigue contado como
existencia en la bodega. Sin esa columna no cuadra ninguna finca; con ella, el 2026-12-21
cerraron en cero exacto **20 de las 30**, y en las que cierran la cuenta da cero
**línea por línea**, no solo en el total.

## Dos formas de usarlo

**Con botón de actualizar** (para corregir algo en AP1 o SAP y volver a mirar):

```bat
python servidor_bodegas.py --abrir        :: queda en http://localhost:8787/
```

Se levanta una vez y se deja abierto. La página trae **Actualizar**, que vuelve a
preguntarle a AP1 y al portal sin salir del navegador, y un selector de **fecha** que hace
lo mismo.

**Si la página queda abierta y cambia el día, al actualizar salta sola al día nuevo** y lo
avisa. Pero solo cuando se está mirando «hoy»: si la fecha se eligió a mano para ver un día
pasado, actualizar la respeta y no la mueve. La regla es que la fecha en pantalla coincida
con el día que el servidor llamaba hoy al dibujar la página; si coinciden, la petición va
sin fecha y el servidor contesta con el suyo. Cada consulta tarda unos 20 segundos; mientras tanto la tabla se atenúa y el
botón dice «Consultando…». Solo escucha en `localhost`: no queda expuesto en la red y las
credenciales nunca llegan al navegador.

**Como archivo suelto** (para enviar o archivar):

```bat
python control_bodegas.py                      :: hoy, las 30 fincas
python control_bodegas.py --fecha 2026-12-20
python control_bodegas.py --finca A1,A2,BF --abrir
```

Deja en `reportes\` un **Excel** con el formato de la hoja de siempre y un **HTML** con la
misma tabla. Ahí el botón de actualizar **no aparece**: un archivo guardado no tiene a
quién preguntarle, y un botón que no hace nada es peor que ninguno.

Quedan fuera **Naturisa Biofina, Naturisa Biosuper y Coaque NC**: existen en AP1 y tienen
bodega 09, pero no operan balanceado propio y salían siempre en cero, que es ruido en una
hoja que se mira buscando diferencias. Nombrarlas en `--finca` las vuelve a traer, y
`--incluir-todas` las trae todas.

Al final de la tabla va el **TOTAL GENERAL**, la suma de todas las columnas. En el HTML se
recalcula con lo que esté filtrado, para que el pie no diga una cosa y la tabla otra.

## Lo que hay que saber para no leerlo mal

**El saldo de SAP no tiene fecha: es el de este instante.** Las otras tres columnas sí son
del día que se pida. Por eso:

- Pedir un **día pasado** compara el stock de ahora contra los movimientos de entonces, y
  la diferencia no significa nada. El reporte lo avisa, arriba y en el log.
- Una diferencia positiva significa *alimento que SAP tiene en la bodega y que AP1 no
  explica ni como saldo, ni como voleo, ni como consumo del día anterior*. Es el faltante
  de verdad: o no se está posteando el consumo, o hay alimento sin registrar.
- Una diferencia negativa es lo contrario: AP1 da por repartido alimento que SAP ya no
  tiene en esa bodega.

## El consumo de SAP: de dónde sale y qué no hay que leer mal

Es la única pieza que **no** viene de AP1: los movimientos de SAP solo están en la tabla
`sap_movimientos` de D1, que es donde los deja el extractor de MB51. Se atan a la bodega
por el campo **`almacen`**, que es literalmente el código `XX09`, así que no hace falta
pasar por `orden_control` ni por el ciclo.

El día con el que se compara **no es la fecha contable** sino la del texto de cabecera
`AP1 Bal dd/mm/aaaa`, que es cuando se alimentó. SAP contabiliza el consumo del día D a
las 23:40 del D+1: por fecha contable, todo corre un día y aparecen descuadres inventados.

**Un cero en CONSUMO SAP puede significar dos cosas muy distintas**, y conviene no
confundirlas:

- que ese consumo **no se posteó** en SAP — el hallazgo que se busca;
- que **todavía no se bajó** a D1. El dato existe en SAP pero el extractor aún no pasó.

Por eso el reporte muestra, en las notas, **hasta qué día alcanza D1**. Pedir una fecha más
reciente que esa deja la columna entera en cero y no significa nada. El 2026-12-22, por
ejemplo, D1 llegaba al consumo del 19/12: el del 20 se contabiliza a las 23:40 del 21 y
hace falta que el extractor corra después.

Contrastado el 19/12: **18 de las 27 fincas dan CONSUMO AP1 = CONSUMO SAP al kilo**, y las
8 que no, lo tienen en cero entero. Son las mismas que arrastran la diferencia de saldo.

## Las trampas con las que me topé

**Hay dos bodegas con el mismo código.** `A109` es a la vez «AL1 Producción»
(`warehouseTypeId` 10) y «BM Acualit 1» (tipo 31). La de tipo 31 contesta **stock 0 para
todo**, sin error ni aviso: si se toma esa, el reporte sale entero en cero y parece que la
finca no tiene nada. La buena es siempre la de **tipo 10**.

**`businessTypes` tampoco avisa cuando no lo conoce.** `Consumption` es el bueno para el
consumo del día; `FeedConsumption`, `Feeding`, `Consumed` y `TotalConsumption` devuelven
**cero filas sin error**, que es indistinguible de «ese día no se alimentó».

**`groupBy` no valida lo que se le manda.** El reporte general de AP1 acepta
`groupBy=product`, `pool` y `subsidiary`. Cualquier otra cosa —`item`, `warehouse`,
`productType`— **no da error**: devuelve un único total con `groupType: "Total"`. Un dedazo
ahí no se nota, solo salen números más chicos.

## Cómo se conecta

Todo va **directo a AP1 y al portal**, sin pasar por el worker de Cloudflare ni por D1.
Las credenciales se leen de `..\cloudflare-worker\.dev.vars` (`AP1_USER`, `AP1_PASS`); si
están como variables de entorno, esas mandan. Nunca se escriben en disco ni en el log.

| Para qué | Endpoint |
|---|---|
| Login | `POST /bff/web/ap1/security/api/auth` |
| Fincas | `GET /bff/web/ap1/backoffice/api/subsidiaries` |
| Bodegas | `GET /bff/web/portal/backoffice/api/warehouse` |
| Catálogo | `GET /bff/web/portal/backoffice/api/item?companyId=1` (ítems de `itemTypeId` 1) |
| Muro/tolva/voleo | `GET /bff/mobile/feedcontrol/balanceado/api/report/feeding_general` |
| Saldo SAP | `POST /bff/web/portal/backoffice/api/item/stock` |

El `groupKey` que devuelve el reporte general **es el `idItem` del portal**: ese es el
puente para llegar al código SAP.

El servidor guarda en memoria la última consulta de cada (fecha, finca), para que moverse
por la página no vuelva a pedir las ~90 llamadas; **Actualizar** es lo único que fuerza una
consulta nueva. Si la sesión de AP1 caduca, reintenta una vez con un login nuevo.

Fincas, bodegas y catálogo se guardan en `cache\` por 24 horas; el saldo y el reporte del
día se piden siempre frescos. Para rehacer los catálogos, basta borrar esa carpeta.

## Comprobado contra el reporte a mano

Contra la hoja del **20-DEC-2026**, las tres columnas de AP1 salen **idénticas**, material
por material, en Acualit 1, Acualit 2 y Biofina (totales 20.775 / 14.525 / 4.725 en
Acualit 1). La columna SAP difiere en lo que se haya movido desde entonces, que es
justamente lo que se espera de un saldo en vivo.

Y la prueba que importa de la columna de consumo: el 2026-12-21, Acualit 1 cerró en cero
en sus siete materiales, uno por uno. Que 20 fincas den cero exacto con la misma fórmula
no es algo que salga por casualidad.


## Segunda pantalla: consumo por piscina

La página tiene dos pestañas. **Saldos por bodega** es la de siempre. **Consumo por
piscina** desglosa, piscina por piscina, lo que AP1 dice que se alimentó contra lo que
SAP descargó.

### El puente es la orden de control

Los dos sistemas no comparten ninguna clave directa. El camino es:

```
AP1  /report/consumptions  -> cycleCode             "RN-0011-0049"
AP1  /cycles               -> controlOrderDocument  "200000000859"
SAP (D1) sap_movimientos   -> orden                 "200000000859"
```

La orden la da **el propio ciclo**, en `controlOrderDocument`. Es justo lo que la ficha
del ciclo enseña en pantalla bajo «Control». La traen los 45.179 ciclos, sin uno solo
vacío.

**Dos caminos que parecen servir y no sirven:**

1. El reporte de consumos de AP1 trae un campo llamado `order`, y NO es esto. Vale
   `454` para la piscina `A1-0454`: es el número de piscina.
2. El catálogo `control_order` de Data Maestra **va por detrás de la realidad**. El
   22/12/2026 le faltaba la orden `200000000859` del ciclo `RN-0011-0049`, que AP1 ya
   enseñaba y que SAP llevaba usando desde el 19. Con él salían **149 filas «sin orden
   de control» que sí la tenían**. `ordenes_control()` sigue en el código para
   consultarlo, con el aviso puesto, pero el cruce no lo usa.

Los ciclos se guardan 4 h en `cache/ciclos` porque pedirlos cuesta ~30 s. Si algún
ciclo del día no está en lo guardado, el cruce **los vuelve a pedir enteros** antes de
darlo por «sin orden»: es lo que evita que se repita el fallo de arriba.

### Los cuatro estados de una fila

| Estado | Qué significa | Dónde se arregla |
|---|---|---|
| **Cuadra** | AP1 y SAP dicen lo mismo | — |
| **SAP no lo descargó** | hay orden, pero ningún movimiento 261 | reproceso del posteo AP1→SAP |
| **Sin orden de control** | el ciclo no tiene orden ni pidiéndolos de nuevo | revisar el ciclo en AP1 |
| **Solo en SAP** | SAP descargó y AP1 no reporta | revisar el movimiento |

Con la fuente correcta este estado debería quedar en **cero**, y el 19/12/2026 queda
en cero. Si alguna vez sube, es un ciclo real sin orden asignada, no un fallo de
lectura.

### Las dos fechas no son la misma

La pestaña de bodegas mira el **saldo de ahora** contra el **consumo del día anterior**,
porque SAP todavía no ha dado de baja ese consumo. La de piscinas desglosa **ese mismo
día anterior**. Por eso el título dice 20-DIC y la pantalla de piscinas dice
«Consumo alimentado el 19-DIC-2026»: no es un error, es el mismo día que las columnas
CONSUMO de la otra pantalla.

El día de un movimiento de SAP se saca del texto «AP1 Bal dd/mm/aaaa», no de la fecha
contable: SAP contabiliza el consumo del día D a las 23:40 del día D+1.

### Un cero de SAP tiene dos causas

O no se posteó, o **todavía no se ha bajado a D1**. La pantalla avisa en rojo cuando
pides un día al que D1 no llega. Mira siempre ese aviso antes de reclamar nada.

### Órdenes huérfanas

Hay movimientos de SAP cuya orden no pertenece a ningún ciclo de piscina (65 órdenes,
69 kg el 19/12). Son tanques de **laboratorio y maduración** (`LQ3-T015-2611-01`,
almacén `L309`). No son faltantes, y por eso van en una nota al pie y no en los
totales.


## La columna DÍAS SIN POSTEAR

La DIFERENCIA dice **cuánto** sobra en el saldo de SAP; esta columna dice **de qué día
viene**. Son los días, hasta 30 atrás, en que AP1 alimentó y SAP no descargó.

Para que no sea un generador de falsas alarmas hay que separar dos cosas que se
parecen mucho:

| Lo que se ve | Qué es | Ejemplo real |
|---|---|---|
| falta el día D y sobra lo mismo el día D+1 | **un posteo mal fechado**, no falta nada | Roblemar: −13.725 el 24/11 y +13.675 el 25/11 |
| falta el día D y no sobra en ningún día cercano | **un día sin postear**, hay que reclamarlo | Roblemar del 13/12 en adelante, SAP en cero |

Por eso cada faltante se cancela contra los sobrantes de los **5 días de alrededor**,
empezando por el día siguiente, que es donde cae un posteo fechado tarde. Sin esa
compensación, el 22/12/2026 salían con «días sin postear» bodegas que cuadraban en
cero (Marchena, Mahaquito). Los restos de menos de un saco (25 kg) se ignoran.

Si los días no suman la diferencia, la columna lo dice (`quedan N kg sin explicar`) en
vez de dar por explicado lo que no lo está. Y los días que D1 todavía no ha bajado van
aparte, porque de ésos no se sabe nada aún.

**Las dos fechas del reporte.** El saldo de bodegas es **siempre el de ahora** y no se
puede pedir de otro día: el stock que devuelve SAP no tiene fecha. Por eso no hay
selector de fecha en esa pantalla. El selector que aparece en la de piscinas elige el
**día alimentado** que allí se desglosa.

**Comparar peras con peras.** El consumo diario de AP1 se pide acotado a los 85
materiales de balanceado (`ids_item`). Sin acotar, AP1 suma todo lo alimentado y SAP
sólo el balanceado, y la resta inventa huecos: Inducam salía con 6.675 kg de faltante
teniendo el saldo cuadrado.
