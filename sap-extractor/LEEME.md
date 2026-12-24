# Extractor de movimientos de SAP → D1

Baja los movimientos de materiales de SAP ECC (transacción **MB51**) y los carga en la D1
`naturisa-sap-movimientos`, tabla `sap_movimientos`, a través del worker `naturisa-proxy`
(binding `env.sap`). Desde el 2026-12-11 esta base es **aparte** de `naturisa-db`, donde
viven ciclos, piscinas y lo demás: ver `..\cloudflare-worker\MIGRACION_D1_SAP.md`.

Alcance acordado: **solo las columnas del layout `/NATURISA` de MB51**, y **solo
desde noviembre de 2026 en adelante**.

```
PC con SAP GUI (sesión Windows activa)
   │
   │  vigilante_sap.py  ── arranca con Windows, mira cada minuto
   │       └── ¿SAP abierto y con login? ──► sí, y hoy no ha corrido ──┐
   ▼                                                                   ▼
abre un modo propio de SAP (Ctrl+N), sin tocar la ventana del usuario
   │
   ▼
extractor_mb51.py ──► SAP GUI Scripting ──► MB51 ──► raw/mb51_AAAAMMDD_AAAAMMDD.txt
   │
   │  parseo + normalización + lotes de 500 filas
   ▼
POST /db/sap-movimientos/sync   (header X-Api-Key)
   │
   ▼
worker.js ──► UPSERT ──► D1 sap_movimientos  (+ sello en sap_sync_control)
```

---

## 1. Las columnas

| Columna en MB51 | Campo en D1 | Campo SAP |
|---|---|---|
| Material | `material` | MATNR |
| Descripción del material | `descripcion` | MAKTX |
| Centro | `centro` | WERKS |
| Almacén | `almacen` | LGORT |
| Pedido | `pedido` | EBELN |
| CMv | `clase_movimiento` | BWART |
| Doc.material | `documento_material` | MBLNR |
| Pos. | `posicion` | ZEILE |
| Fe.contab. | `fecha` | BUDAT |
| Registrado el | `fecha_registro` | CPUDT |
| Hora | `hora` | CPUTM |
| Cantidad | `cantidad` | MENGE |
| UMB | `unidad` | MEINS |
| Importe ML | `importe` | DMBTR |
| Usuario | `usuario` | USNAM |
| Txt.cab.doc. | `texto_cabecera` | BKTXT |
| Orden | `orden` | AUFNR |
| Centro coste | `centro_costo` | KOSTL |
| EjMat | `anio_documento` | MJAHR |

`anio_documento` se **lee** de la columna `EjMat` desde el 2026-12-11; antes se deducía
del año de `Fe.contab.` (ver sección 3). También está `cantidad_ume` (`Ctd.UME`, ERFMG),
que es donde los pedidos de servicio traen la cantidad. `centro_costo` es el que cruza con `centro_costo`,
`centro_costo_estructura` y `centro_costo_reparto`, que ya viven en esta misma D1.

**Dos columnas del layout quedan fuera a propósito** (decisión de 2026-12-11): `Aut`
(posición creada automáticamente) e `ImputMúlti` (imputación múltiple). No es un olvido ni
un fallo de mapeo. El log las va a nombrar en cada corrida bajo *"Columnas del layout que
no se cargan"*: ese aviso es esperado, ignóralo.

**Si agregas una columna al layout**, hay que agregarla en cuatro sitios o se carga vacía:
`ENCABEZADOS` y `construir_filas` en `extractor_mb51.py`, el `INSERT` del worker, y
`schema_sap_movimientos.sql`.

---

## 2. Qué hay que habilitar antes (esto depende de Basis)

**En el servidor**, el parámetro de perfil:

```
sapgui/user_scripting = TRUE
```

Sin esto no hay nada que hacer: el script aborta con un mensaje explícito.

**En la PC**, en SAP Logon → *Opciones* → *Accesibilidad y scripting* → *Scripting*:

- ✅ Habilitar scripting
- ❌ **Desmarcar** "Notificar cuando un script se conecte a SAP GUI"
- ❌ **Desmarcar** "Notificar cuando un script abra una conexión"

Esas dos notificaciones son las que dejan la corrida nocturna esperando un clic que nadie
va a dar.

---

## 3. El layout de MB51: `/NATURISA`

El extractor **no usa el layout por omisión**. Usa uno propio, global, llamado
`/NATURISA` ("Extractor MB51 a D1"), creado el 2026-12-11. Está en `config.json` →
`"layout": "/NATURISA"`.

Es un layout aparte a propósito. El usuario tenía el suyo (`JPARRAGA`, "centro de costo");
guardar encima le habría cambiado la pantalla a quien use MB51 a mano, y ese layout no es
nuestro. Además, pinchar el extractor a un layout con nombre lo vuelve reproducible: ya no
depende de cuál sea la disposición por omisión de quien ejecute.

Trae **22 columnas**. Las 21 originales más `EjMat`.

### Por qué EjMat

`EjMat` es el **ejercicio del documento de material** (MJAHR). Hasta que se agregó, el
extractor deducía el año desde la fecha de contabilización. Acierta siempre que el
ejercicio fiscal sea el año calendario, pero era una suposición, y **la clave primaria en
D1 depende de ella** (`documento-ejercicio-posición`). Ahora se lee.

En el pool de campos de MB51 se llama `Ejerc.documento mat.`; exportado sale como `EjMat`.
El mapeo acepta los dos, además de `Ejercicio` y `Ej.`.

> Medido al cambiar de layout: de 2.554 filas presentes en los dos exports, **ninguna
> cambió de valor ni de huella**. Añadir la columna no provocó un reenvío masivo, y el
> encabezado más corto (`Txt.cab.doc.` en vez de `Texto cab.documento`) **no trunca** los
> datos — SAP ensancha la columna del export para que quepa el contenido.

### Cómo se creó, y cómo repetirlo

`layout_ejercicio.py` lo hace por scripting, sin clics:

```bat
python layout_ejercicio.py --ver                   :: solo reporta, no toca nada
python layout_ejercicio.py --aplicar               :: agrega la columna, NO guarda
python layout_ejercicio.py --aplicar --confirmar   :: agrega y guarda el layout
```

Sin `--confirmar` llega hasta el diálogo de grabación y lo cancela. Ese escalón existe
porque guardar un layout mal es molesto de deshacer a mano.

Intenta grabarlo como global (`/NATURISA`); si Basis no da permiso sobre layouts globales,
cae solo a uno de usuario (`MB51EXTR`) y te dice cuál quedó. Nunca marca *"Param.previa"*:
eso lo convertiría en el layout por omisión de MB51 para todo el mundo.

Un dato que costó encontrar: en este sistema **MB51 no sale como ALV grid sino como lista
clásica** (`buscar_grid` devuelve *NO ENCONTRADO*). Por eso `Ctrl+F8` no abre nada y hay
que ir por *Opciones → Variante de visualización → Actuales…*, y grabar desde
*Opciones → Variante de visualización → Grabar…*, no con el botón "Guardar como" del
propio diálogo, que ahí no responde.

### Si cambias el layout

`prueba_parseo.py` lleva el export real como fixture, así que **es el contrato**: si
alguien quita una columna o la renombra, la prueba falla ahí y no en silencio dentro de
D1. Corre `python prueba_parseo.py` después de tocarlo.

**Lo único innegociable** es que traiga **Doc.mat.**, **Pos** y **EjMat**: de ahí sale la
clave primaria. Sin los dos primeros el script se niega a correr, a propósito — sin clave
estable cada corrida duplicaría todo.

### Columnas angostas

SAP exporta el encabezado tal como se ve. Si una columna está tan estrecha que el título
sale recortado a una letra, el mapeo no lo puede adivinar. La válvula de escape está en
`config.json`:

```json
"columnas": { "posicion": "P", "importe": "Importe" }
```

También acepta número de columna (base 0): `"columnas": { "posicion": 8 }`.

Hoy no hace falta: las 22 columnas de `/NATURISA` mapean solas, y las dos que quedan fuera
—`Aut` e `ImputMúlti`— están excluidas a propósito (sección 6-bis).

### Lista plana, no jerárquica

MB51 tiene en "Opciones de visualización" dos modos: **Lista jerárquica** (filas agrupadas
bajo cabeceras intermedias) y **Lista plana** (tabla ALV corriente). El parser espera la
plana; con la jerárquica el export sale agrupado y el parseo devolvería basura sin dar un
error claro.

Como la variante de usuario puede traer cualquiera de las dos, el extractor **fuerza lista
plana en cada corrida** (`forzar_lista_plana`), y también se asegura de que "Base de datos"
quede marcado en "Fuente de datos" (`forzar_base_datos`) — si queda desmarcado, MB51
devuelve cero filas, que desde fuera se ve idéntico a "no hubo movimientos".

Los IDs de la pantalla están confirmados contra el MB51 de aquí con `--inspeccionar`
(2026-12-11): `ctxtBUDAT-LOW`, `ctxtBUDAT-HIGH`, `ctxtWERKS-LOW`, `ctxtBWART-LOW`,
`ctxtALV_DEF`, `radRFLAT_L`, `chkDATABASE`.

---

## 4. Instalación

```bat
pip install pywin32
copy config.ejemplo.json config.json
setx DB_API_KEY "la-misma-key-que-usa-el-worker"
```

Después del `setx`, **abre una terminal nueva**: no afecta a la que ya está abierta.

`SAP_PASS` solo hace falta si usas `"modo_conexion": "abrir"`. Con `"adjuntar"` (el valor
por defecto) el script se cuelga de la sesión de SAP que ya tengas abierta, y así no hay
que guardar tu clave en ningún lado.

### Crear las tablas en D1

```bat
cd ..\cloudflare-worker
wrangler d1 execute naturisa-sap-movimientos --remote --file=migracion_sap_movimientos_v2.sql
wrangler d1 execute naturisa-sap-movimientos --remote --file=schema_sap_movimientos.sql
wrangler deploy
```

La migración **borra** `sap_movimientos`. Solo se puede correr porque la tabla está vacía;
el propio archivo lo explica. Si alguna vez hay datos cargados, no la corras.

---

## 5. Uso

```bat
python extractor_mb51.py --diario                   tarea diaria: ayer y hoy
python extractor_mb51.py --mes-anterior             tarea de cierre: el mes pasado completo
python extractor_mb51.py --mes 2026-11              un mes concreto
python extractor_mb51.py --inicial --desde 2026-11-01   carga histórica, por tramos
python extractor_mb51.py --forzar --mes 2026-11     reenvía todo, ignorando las huellas
python extractor_mb51.py --sin-enviar --dias 2      prueba: descarga pero no sube
python extractor_mb51.py --inspeccionar             vuelca los IDs de la pantalla
python extractor_mb51.py --dias 30                  ventana móvil arbitraria
python extractor_mb51.py --refrescar-solo --mes 2026-11    rederiva los consumos sin tocar SAP
python extractor_mb51.py --sin-refrescar --diario   sube los movimientos y no rederiva nada
```

`--inspeccionar` y `--sin-enviar` no tocan D1, así que no te piden `DB_API_KEY`.
`--refrescar-solo` sí la pide, pero **no abre SAP**: trabaja sobre lo que ya está en D1.

### Primera puesta en marcha, en orden

1. Abre SAP y entra al sistema.
2. `--inspeccionar` → confirma que los IDs de `CAMPOS` coinciden con tu MB51.
3. `--sin-enviar --dias 2` → revisa `raw\` y el log; nada toca D1 todavía.
   - **Revisa a ojo que un 201 o un 261 salga en negativo.** Ver sección 7.
4. `--dias 2` → sube dos días y verifica en D1.
5. `--inicial --desde 2026-11-01` → carga desde noviembre.
6. Instala el vigilante (sección 9). Desde ahí se actualiza solo cada vez que abras SAP.

---

## 6. El piso de noviembre 2026

`config.json` → `"fecha_minima": "2026-11-01"`. Es un **piso duro**: no se extrae nada
anterior, da igual lo que pidan los argumentos. Si corres `--dias 400`, el rango se
recorta a noviembre y el log lo dice.

Está para que un `--desde` mal tecleado no se traiga años de historia que nadie pidió y
engorde la D1 sin querer. Para mover el piso, cambia esa fecha.

---

## 6-bis. Qué NO se carga

**Movimientos sin almacén.** Son compras de servicio (alquileres, honorarios,
afiliaciones, fletes) contra pedido de servicio: traen importe, orden y centro de costo,
pero no tocan bodega. Decisión del 2026-12-11: no van a D1.

Son del orden del **15% de las filas** (1.658 de 11.117 en la muestra de 2 días), así que
si algún día un total no te cuadra contra SAP, empieza por aquí.

Es reversible sin tocar código:

```json
"omitir_sin_almacen": false
```

y después `--forzar` sobre el periodo que quieras recuperar, porque las filas omitidas no
tienen huella y de otro modo no se reenviarían.

---

## 7. Signos y anulaciones

`cantidad` e `importe` se guardan **tal como los da MB51, con su signo**: el ALV muestra
las salidas en negativo. Así un `SUM()` directo da el neto.

Tu layout **no trae la columna D/H**, así que si alguna vez MB51 exportara las cantidades
sin signo, el script no tendría con qué corregirlo. Por eso el paso 3 de la puesta en
marcha dice que revises un consumo a ojo. Es una comprobación de treinta segundos que se
hace una sola vez.

**No hay columna `anulado`, y no hace falta.** SAP contabiliza la anulación como un
movimiento más con signo contrario (102 anula 101, 262 anula 261), así que se netean solas
en cualquier suma. Está verificado en `prueba_parseo.py`.

---

## 8. La cadencia: diario liviano + barrido de cierre

Dos tareas, con propósitos distintos:

```
DIARIA        --diario        ayer y hoy             ~11.000 filas    ~40 s
CIERRE DE MES --mes-anterior  el mes completo        ~165.000 filas   ~10 min
```

**Por qué hacen falta las dos.** MB51 selecciona por *fecha de contabilización*, no por
fecha de registro. Un documento que alguien graba hoy con fecha retroactiva al día 3 **no
aparece** en la consulta de hoy: aparecería en una consulta del día 3, que ya pasó. Lo
mismo con anulaciones y reimputaciones de centro de costo.

Si solo existiera la tarea diaria, esas correcciones no llegarían nunca y D1 quedaría
mintiendo en silencio — el peor modo de fallar, porque nadie lo nota hasta que alguien
cuadra contra SAP tres meses después. El barrido de cierre es lo que cierra ese agujero.

**Cuándo correr el cierre.** No el último día del mes: el día **3 o 4 del mes siguiente**,
con `--mes-anterior`. Un documento del 30 contabilizado el día 2 no existe todavía si el
barrido corre el 31.

### Por qué el barrido no es caro

El barrido relee 165.000 filas de SAP, pero **no las reenvía todas**. El extractor guarda
en `estado\huellas.sqlite` una huella (hash) de cada fila ya enviada, y solo manda las que
no tienen huella (nuevas) o cuya huella cambió (corregidas). Un cierre típico envía
decenas de filas, no cientos de miles.

Eso ahorra tiempo, pero sobre todo escrituras de D1, que es lo que Cloudflare factura.

Las huellas se guardan **lote a lote**, no al final: si la corrida se corta a la mitad, lo
ya enviado queda registrado y la siguiente no lo repite.

### La red de seguridad

Todo caché puede desincronizarse de su fuente. Si alguien borra filas en D1, o el
extractor se copia a otra PC con huellas distintas, el incremental dejaría de enviar filas
que D1 no tiene — otra vez, en silencio.

Por eso antes de filtrar, el extractor le pregunta a D1 cuántas filas tiene en ese rango
(`/db/sap-movimientos/conteo`) y lo compara con sus huellas. **Si no cuadran, manda todo.**
Prefiere trabajar de más antes que perder datos.

Para forzar un reenvío completo a mano:

```bat
python extractor_mb51.py --mes 2026-11 --forzar
```

---

## 9. El vigilante: se dispara cuando abres SAP

No hay tarea a las 05:00. SAP GUI Scripting **necesita una sesión de SAP abierta**, así
que una hora fija falla siempre que esa mañana nadie entró todavía. El disparador real
no es la hora: es que SAP esté arriba.

`vigilante_sap.py` arranca al iniciar sesión en Windows y se queda mirando. Cada minuto
comprueba tres cosas por separado, porque son distintas:

1. ¿Está corriendo SAP Logon? (existe el motor de scripting)
2. ¿Hay conexión a un sistema?
3. ¿Hay **login hecho**, o está parada en la pantalla de acceso?

Solo con las tres dispara. Si alguna falla, no hace nada y vuelve a mirar en un minuto.

### Qué corre, y cuándo

| Qué | Cuándo |
|---|---|
| `--diario` | La primera vez que ve SAP abierto cada día |
| `--mes-anterior` | La primera vez que ve SAP abierto a partir del día 3 del mes |

Lo que ya corrió queda anotado en `estado/vigilante.json`. Si dejas SAP abierto tres
días seguidos, dispara una vez por día, no tres veces el primero.

El cierre va el **día 3** y no el 1: un documento contabilizado el día 30 que alguien
graba el día 2 no existe todavía si el barrido corre el 31.

### No te quita la pantalla

Esto es lo que hace que un disparador automático sea soportable. Con `sesion_nueva: true`
(el valor por omisión) el extractor **abre su propio modo de SAP**, el equivalente a
Ctrl+N, trabaja ahí y lo cierra al terminar. Tu ventana no se toca.

Si no consigue un modo propio —porque ya tienes los 6 abiertos, o porque SAP está ocupado
en una transacción larga— el vigilante **cancela y reintenta más tarde** en vez de
secuestrarte la pantalla. Eso es el `--requiere-modo-propio` que le pasa al extractor:
código de salida 3 significa "ahora no, luego".

Lanzado a mano, sin ese flag, el extractor sí usa tu ventana si no hay modo libre.

### La tarea

Se crea una sola vez:

| | |
|---|---|
| Nombre | `\Naturisa\SAP MB51 vigilante` |
| Programa | `pythonw.exe "C:\Scripts\Naturisa\sap-extractor\vigilante_sap.py"` |
| Disparadores | Al iniciar sesión + diario 09:00 (resurrección) |
| Seguridad | **Ejecutar solo cuando el usuario haya iniciado sesión** ← obligatorio |
| Instancias | `IgnoreNew` |
| Límite de ejecución | sin límite (`PT0S`) — es un proceso que vive todo el día |

El segundo disparador, el de las 09:00, existe por si el vigilante se murió: lo vuelve a
levantar. Si ya estaba vivo, la segunda instancia se suicida sola gracias al mutex
`NaturisaSapVigilante`. Dos vigilantes a la vez abrirían dos modos de SAP y se pisarían
las huellas del envío incremental.

Usa `pythonw.exe`, no `python.exe`, para que no quede una ventana negra abierta todo el
día.

### Manejarlo a mano

```bat
python vigilante_sap.py --estado     :: qué corrió ya y qué falta hoy
correr_vigilante.bat                 :: arrancarlo
detener_vigilante.bat                :: pararlo
```

`--estado` no toca nada: lee el archivo de estado y comprueba si SAP está listo ahora.
Es lo primero que hay que mirar cuando "no se actualizó".

Su log es `logs\vigilante_AAAAMM.log`, aparte del log del extractor.

### Si falla, no insiste

Tras un error, el vigilante se calla **30 minutos** antes de reintentar. Sin ese freno,
un error permanente —la key mal puesta, el layout borrado— reintentaría cada minuto y
llenaría el log de ruido hasta tapar la causa real.

> SAP GUI Scripting necesita un escritorio activo. Con *"Ejecutar aunque el usuario no
> haya iniciado sesión"* no funciona: el vigilante arrancaría pero nunca vería una sesión
> de SAP. Si algún día esto tiene que correr sin nadie delante, la salida es una PC o VM
> dedicada con inicio de sesión automático y `modo_conexion: "abrir"` + `SAP_PASS`.

---

## 10. Verificar que está corriendo

El propio `/sync` deja un sello en `sap_sync_control` **después** de que las filas
entraron, nunca antes. Si la carga revienta a mitad, el sello no avanza y la siguiente
corrida vuelve a cubrir el rango.

```bat
curl -H "X-Api-Key: %DB_API_KEY%" https://naturisa-proxy.parragajonathan965.workers.dev/db/sap-movimientos/control
```

Devuelve `ultima_corrida`, `desde`, `hasta`, `filas`, `estado` y `mensaje`. Con eso se
puede armar una alerta de "hace N días que no corre" en el cron del worker, sin entrar a
la PC del extractor.

---

## 10-bis. De dónde comen los dashboards de consumos

`sap_movimientos` es el dato crudo. Los dashboards **no lo leen**: leen
`consumo_insumos` y `consumo_combustible`, dos tablas más chicas y ya filtradas.

Hasta el 2026-12-11 esas dos tablas se llenaban a mano: alguien exportaba MB51 a Excel y
lo subía desde el dashboard. Ahora las **rederiva el worker** a partir de
`sap_movimientos`, y el botón de subir Excel ya no existe.

```
MB51  →  extractor  →  sap_movimientos  →  POST /db/sap-movimientos/refrescar
                                                 ↓
                                   consumo_insumos + consumo_combustible
                                                 ↓
                                   consumos-insumos.html / consumos-combustible.html
```

El extractor llama a `/refrescar` solo, al final de cada corrida que haya enviado algo.
Si ese paso falla, **no se pierde nada**: los movimientos ya están en D1 y el siguiente
refresco (o el cierre de mes) reconstruye igual. Por eso un fallo ahí queda como
`warning`, no mata la corrida.

### Qué entra en cada tabla

| | `consumo_insumos` | `consumo_combustible` |
|---|---|---|
| Clases de movimiento | 261 y 262 | 201 y 261 (las anulaciones 202/262 no entran) |
| Filtro | almacén termina en `02`; también `09` si el material también sale de un `02`. Fuera los de laboratorio `L1`–`L4` | los cinco materiales de diésel (`12000030`–`12000034`) |
| Signo | 261 positivo, 262 negativo | siempre positivo |
| `id_ciclo` | de `orden_control` (base `naturisa-db`), vía el espejo `orden_ciclo` | — |

Las reglas no son invento: son las que aplicaban los dashboards al leer el Excel,
trasladadas a SQL. Se comprobaron contra **noviembre completo**, el último mes cerrado
antes de automatizar:

| | derivado | lo que había subido el Excel |
|---|---|---|
| insumos | 7.863 | 7.863, sin sobrantes ni faltantes |
| combustible | 3.602 | 3.602, con **una** fila distinta (ver abajo) |

En diciembre la derivación saca **más** filas que el Excel (216 de insumos hasta el día 7,
y 973 más del 8 al 11, que el Excel nunca llegó a tener). Eso no es un error: son
movimientos contabilizados después de la última subida manual. Es justo el agujero que
esto viene a tapar.

### Dos cosas que conviene saber

**El refresco borra y reconstruye la ventana.** No hace upsert: `DELETE` del rango y
`INSERT` de nuevo desde `sap_movimientos`. Por eso hay dos guardas:

- un rango anterior a `fecha_minima` se **rechaza** (borraría el histórico de enero a
  octubre, que solo existe en esas tablas y no en `sap_movimientos`);
- si `sap_movimientos` no tiene filas en el rango, **no se toca nada** y responde 409.

Y por lo mismo: **no vuelvas a subir filas a mano a esas tablas.** El siguiente refresco
las borra sin avisar. Si hace falta corregir algo, se corrige en SAP.

**La ventana del refresco es más ancha que la de la bajada.** `refrescar_dias_atras` (45
por defecto) la ensancha hacia atrás. Hace falta porque una anulación puede dejar sin
efecto un consumo de semanas antes — visto en los datos: un consumo del 9 de noviembre
anulado el 4 de diciembre. Si solo rederiváramos los días recién bajados, ese consumo
seguiría contado para siempre.

### El límite del neteo de combustible

SAP **no dice qué documento anula una anulación**. Hay que cruzarlas por orden +
descripción + almacén + centro de costo + cantidad. Cuando varios consumos son idénticos
en todo eso, cuál se excluye es ambiguo: aquí se descarta el más reciente.

En noviembre eso eligió una fila distinta de la que había elegido el Excel — misma fecha,
mismo total, otro número de documento. Es un límite de los datos, no del código.

---

## 11. La API

Todas exigen `X-Api-Key`, **el GET también**. Es una excepción deliberada al criterio del
resto de rutas `/db/*`: estas filas llevan importes y pedidos de compra, y hoy no las
consume ningún dashboard de navegador. Si mañana se arma una pantalla pública, lo correcto
es exponer una vista agregada, no abrir esta tabla al detalle.

| Ruta | Qué hace |
|------|----------|
| `GET /db/sap-movimientos` | filtros: `desde`, `hasta`, `centro`, `almacen`, `centroCosto`, `material`, `claseMovimiento`, `orden`, `pedido`, `limite`, `offset` |
| `GET /db/sap-movimientos/control` | estado de la última corrida |
| `POST /db/sap-movimientos/sync` | upsert por lotes + sello |
| `GET /db/sap-movimientos/conteo` | filas en un rango; lo usa la red de seguridad del incremental |
| `POST /db/sap-movimientos/refrescar` | rederiva `consumo_insumos` y `consumo_combustible`. Body `{desde, hasta, destinos?}` |

---

## 12. Probar sin SAP

```bat
python prueba_parseo.py
```

Verifica toda la mitad del script que no necesita SAP, usando un export de ejemplo con
**tus encabezados reales**: mapeo de las 22 columnas, números en formato europeo, fechas,
la válvula de escape de `columnas`, y que consumo + anulación netee a cero.

**Córrelo después de tocar `ENCABEZADOS` o el layout.** Ya cazó un caso real en que
"Centro coste" se robaba la columna de "Centro".

### Las otras dos herramientas

```bat
python analisis_raw.py raw\mb51_20261209_20261211.txt
```

Analiza un export que ya está en `raw\` sin tocar SAP ni D1: qué columna fue a qué campo,
qué porcentaje de cada campo llega vacío, el signo de la cantidad por clase de movimiento,
claves duplicadas, y qué filas se descartan. **Es la forma de auditar una carga antes de
confiar en ella.** Un campo al 100% vacío es casi siempre un mapeo malo, no un dato que
falte — así se encontraron los dos bugs del 2026-12-11.

```bat
python diagnostico_grid.py
```

Con un resultado de MB51 en pantalla, reporta qué objeto es la lista, qué métodos expone y
por dónde se puede exportar. Útil solo si la exportación deja de funcionar.

### Lo que los encabezados de pantalla NO te dicen

El archivo exportado trae encabezados **distintos** a los que se ven en la GUI. Comprobado:

| En pantalla | En el archivo |
|---|---|
| `Centro` | `Ce.` |
| `Almacén` | `Alm.` |
| `Doc.material` | `Doc.mat.` |
| `Registrado el` | `FechaEntr` |
| `Txt.cab.doc.` | `Texto cab.documento` |
| `Centro coste` | `Ce.coste` |

Por eso los sinónimos de `ENCABEZADOS` están tomados del **archivo**, no de la pantalla, y
el export de ejemplo de `prueba_parseo.py` también. Si alguna vez copias un encabezado
desde la GUI para agregar un sinónimo, no va a funcionar.

---

## 12-bis. La extracción incompleta de diciembre 2026, y las tres defensas

El 12 y el 14 de diciembre de 2026 el extractor subió 22 y 11 movimientos a rangos
donde había más de 4.000. No falló nada: MB51 se ejecutó, exportó un archivo bien
formado —con subtotales por fecha y total general— y el extractor lo procesó tan
tranquilo. El agujero solo se notó porque los tableros se vaciaron.

**Qué pasaba.** Los exports rotos traían solo materiales entre 10000015 y 10000096. Un
día normal mueve 1.309 materiales distintos, de 10000015 a 20000302. Eso es la firma de
un rango de material puesto en la pantalla de selección.

De dónde salía ese rango: el vigilante no abre SAP, se cuelga del que ya está abierto y
pide un modo nuevo. **Un modo nuevo hereda la memoria de parámetros del usuario** (los
valores SET/GET y los «datos fijos»). Si quien estaba en esa sesión había consultado
MB51 con un filtro de material, el filtro reaparecía solo en la pantalla del extractor.
Y `llenar_seleccion` escribía las fechas encima pero no tocaba ningún otro campo, así
que el filtro heredado sobrevivía al F8.

Por eso cuesta tanto verlo: no hay error, no hay popup, el archivo está bien formado y
el resultado es indistinguible de un día flojo.

**Las tres defensas, en orden de cuándo actúan:**

| | Qué hace | Dónde |
|---|---|---|
| 1. Limpiar | Vacía **todo** campo `-LOW`/`-HIGH` de la pantalla antes de escribir nada | `limpiar_seleccion()` |
| 2. Dejar constancia | Registra con qué criterios se ejecutó MB51, cuánto tardó y qué dijo la barra de estado | `volcar_restricciones()`, `ejecutar()` |
| 3. No dar por buena una extracción pobre | Si MB51 devuelve menos de la mitad de lo que D1 ya tiene del mismo rango, corta sin enviar ni rederivar | `extraccion_creible()` |

La tercera es la que de verdad protege, porque no depende de haber acertado con la
causa: **cualquier** extracción incompleta, venga de donde venga, la detiene.

Se apoya en un hecho de SAP: un documento de material no se borra nunca —una anulación
es un documento nuevo—, así que para un rango de fechas el número de movimientos solo
puede crecer. Que baje no es un día flojo, es una extracción rota.

Cuando salta, el extractor termina con código distinto de cero, así que **el vigilante
no marca el día como hecho y lo vuelve a intentar**. Antes, una corrida pobre se daba
por buena y ese día quedaba incompleto para siempre.

Se gradúa en `config.json`:

```json
"umbral_merma": 0.5,          // 0 la desactiva
"minimo_para_comparar": 50,   // por debajo de esto D1 no es base suficiente
"dias_diario": 3              // la corrida diaria barre 3 días hacia atrás
```

`dias_diario` es la cuarta defensa, la más barata: con el envío incremental repetir un
día ya cargado no cuesta casi nada, y en cambio un día que salió pobre se vuelve a
barrer solo en las corridas siguientes. Antes la ventana era de un día y un día malo no
se revisaba nunca más.

**Si vuelve a pasar**, el log ya trae la evidencia: busca la línea
`MB51 se ejecuta con:` de esa corrida. Si aparece un filtro que no pusiste tú, era
memoria de parámetros heredada. Y si aparece `Hay selecciones múltiples con entradas`,
el filtro entró por la ventanita de selección múltiple, que es el único caso que la
limpieza de campos no alcanza a borrar.

---

## 12-ter. Cuadrar el balanceado contra AP1: validadores y dashboard

Tres herramientas, que se apoyan una en otra. Todas leen **D1**, no SAP: comprueban que lo
que está cargado cuadra, no vuelven a extraer.

```bat
python validar_d1_vs_ap1.py --desde 2026-11-01
```

Compara `sap_movimientos`, `consumo_insumos` y `consumo_combustible` de D1 contra los
export de MB51, fila a fila por `documento + ejercicio + posición` y los 17 campos del
layout. Lo que de verdad vale: **rederiva los consumos por su cuenta**, reimplementando
las reglas del worker en vez de preguntárselas. Si las dos implementaciones dan el mismo
número, el error tendría que estar en las dos a la vez. Con `--extraer` baja de MB51 en el
momento y compara contra SAP en vivo, sin escribir en D1.

```bat
python validar_balanceado_sap.py --desde 2026-11-01
python validar_balanceado_sap.py --desde 2026-11-01 --solo-diferencias
```

El cruce del consumo de alimento. AP1 lo registra por **ciclo**; SAP lo descarga contra una
**orden de control**; el puente es la tabla `orden_control`:

```
consumo_balanceado (AP1)   id_ciclo + fecha + id_producto  ->  kilogramos
orden_control (puente)     orden_control -> id_ciclo, sucursal, piscina
balanceado_tipos (puente)  id_producto   -> codigo_sap
sap_movimientos (SAP)      orden + material + fecha        ->  cantidad
```

**La fecha que se compara no es la contable.** Es la del texto de cabecera
`AP1 Bal dd/mm/aaaa`, que es el día en que de verdad se alimentó. Comprobado: los 43.920
movimientos 261/262 la traen, y por fecha contable salían 69 descuadres que no existían.

Separa cuatro cosas que no se arreglan en el mismo sitio, y por eso **no deben sumarse**:

| Estado | Qué es | Dónde se arregla |
|---|---|---|
| `FALTA EN SAP` | AP1 alimentó, SAP no tiene nada | reproceso del posteo AP1→SAP |
| `DIFIERE` | los dos lo tienen, distinta cantidad | reproceso del posteo |
| `SIN ORDEN DE CONTROL` | el ciclo no tiene orden: no se puede cruzar | completar `orden_control` |
| `DIA SIN BAJAR A D1` | ese día no se extrajo de SAP | volver a correr el extractor |

El último estado existe por una razón concreta, y es la trampa de todo esto: SAP contabiliza
el consumo del día D a las **23:40 del D+1**, mientras la bajada corre a mediodía con una
ventana de `dias_diario` días. Si ningún barrido vuelve a leer esa fecha contable, el día
entero se queda fuera de D1 **para siempre**, y aparece como miles de faltantes que tapan
los de verdad. Pasó con el 10 y el 16 de diciembre de 2026: 1.114.575 kg que parecían
alimento sin contabilizar y solo eran datos sin bajar.

```bat
python dashboard_balanceado.py --cache --abrir
```

Genera `validaciones\dashboard_balanceado.html`: **un solo archivo, con los datos dentro**.
No necesita red ni servidor, se puede copiar por correo y se abre con doble clic. Cinco
vistas, y una barra de filtros única que las alcanza a todas:

- **Cuadre** — kilos de AP1 contra kilos de SAP, y el reparto de la diferencia por motivo.
- **Por finca** — ordenado de peor a mejor; marca la finca *cortada*, la que dejó de recibir
  posteo antes que el resto.
- **Finca × día** — un cuadro por finca y día. Es la vista que delata las noches sin posteo.
  El color dice **lo peor** que pasó ese día en esa finca: un cuadro rojo significa que al
  menos una piscina quedó sin contabilizar, no que la finca entera lo esté.
- **Por piscina** — el detalle día-piscina, ordenado por tamaño de la diferencia, con CSV.
- **Qué reclamar** — las listas ya cocinadas para pedir el reproceso.

`--cache` reusa lo descargado en `estado\cache_balanceado\`; sin él vuelve a bajar las
1.508 piscinas de AP1 (unos minutos). El HTML es plantilla aparte, `plantilla_dashboard.html`:
el `.py` solo le inyecta el JSON. **No se toca el HTML generado**, se toca la plantilla.

Una advertencia sobre el *último día*: el dashboard muestra el **último día ya contabilizado
en SAP** en la cabecera, y es contra ese día —no contra hoy— contra el que hay que leer
cualquier faltante. Los uno o dos días más recientes están vacíos para **todas** las fincas
y no significan nada.

## 13. Cuando se rompa

Va a romperse alguna vez; GUI Scripting es así. Por orden de probabilidad:

| Síntoma | Causa típica |
|---------|--------------|
| "No hay una sesión de SAP GUI abierta" | nadie dejó SAP abierto, o la VM se reinició |
| "SAP GUI no expone scripting" | Basis revirtió el parámetro, o se reinstaló el SAP GUI |
| "No encontré el campo ... en la pantalla de MB51" | cambió la pantalla → `--inspeccionar` y ajusta `CAMPOS` |
| "El layout de MB51 no trae ..." | alguien editó la variante y le quitó Doc.material o Pos. |
| Una columna llega vacía | el log dice `Columnas del layout que no se cargan: ...` → añade el sinónimo, o fuérzala con `columnas` |
| La corrida se queda colgada | volvieron a marcar las notificaciones de scripting |
| "Extracción sospechosamente pobre" | MB51 devolvió una fracción de los datos: ver §12-bis |

Tres scripts de diagnóstico, todos de solo lectura: abren SAP, miran y no tocan nada.

```bat
python extractor_mb51.py --inspeccionar   :: IDs de los controles de la pantalla
python diagnostico_seleccion.py           :: QUE filtros hay puestos ahora mismo
python diagnostico_grid.py                :: tipo real del objeto de la lista
python diagnostico_layout.py              :: estructura del diálogo de disposición
```

`diagnostico_seleccion.py` es el primero que hay que correr si una extracción sale
corta: vuelca todo campo con valor de la pantalla de selección de MB51.

Los archivos crudos quedan en `raw\` 90 días (`conservar_raw_dias`). Son lo que permite
responder "¿por qué cambió este número?" sin volver a entrar a SAP.

---

## 14. Hacia dónde debería evolucionar esto

GUI Scripting funciona, pero es frágil por naturaleza: depende de que las pantallas no
cambien. Vale la pena pedirle a Basis, en paralelo:

1. **Acceso RFC** (usuario de comunicación + SAP NetWeaver RFC SDK). Con PyRFC el extractor
   se vuelve una llamada a función: sin GUI, sin PC dedicada, corre como servicio. Se
   cambia solo la parte de extracción; el parseo, los lotes y el worker quedan igual.
2. **O un job de fondo** que deje un CSV en un recurso compartido de red. Es la opción más
   aburrida y la que menos mantenimiento deja.

---

## 15. Sobre el tamaño

D1 es SQLite. `naturisa-sap-movimientos` arrancó en 159 MB con 629.022 filas de las cinco
tablas de SAP. Una fila de movimiento ronda los 250-350 bytes, o sea que cada millón de
movimientos suma unos 300 MB. El límite es 5 GB por base.

Tener esto en base propia es justamente lo que permite que crezca sin arrastrar a la base
de la aplicación: `naturisa-db` ya no engorda con cada carga de SAP.

Empezar en noviembre de 2026 ayuda justo con esto. Antes de mover `fecha_minima` hacia
atrás, mide: carga un mes, mira cuánto creció la base, y recién ahí decide. El índice
`idx_sap_mov_fecha` está puesto para que archivar salga barato cuando toque — dejar en D1
los últimos 12-24 meses y mandar el resto a R2, o resumirlo agregado por mes-material-centro
de costo.
