# Limpieza de tablas D1 — 2026-12-23 / 24

Inventario real de Cloudflare cruzado contra `worker.js` (unico consumidor: los dashboards
pegan al Worker, no a D1 directo). En la cuenta solo hay 2 bases D1 y 1 namespace KV
(`naturisa-data`), asi que no sobraban recursos, solo tablas.

## Resultado

| Base | Antes | Despues |
|---|---|---|
| `naturisa-db` (binding `db`) | 365 MB · 35 tablas | **169.9 MB · 15 tablas** |
| `naturisa-sap-movimientos` (binding `sap`) | 183 MB · 11 tablas | sin cambios |

## 1. Tablas que se usan (quedaron como estan)

**`naturisa-db` (env.db)** — 15 tablas, todas con lecturas/escrituras vivas en el Worker:
`sucursales`, `piscinas`, `ciclos`, `historia_ciclo`, `orden_control`, `plan_cosecha`,
`calibracion_alimento`, `balanceado_tipos`, `coordenadas_piscina`, `bodega_parametros`,
`cambios_registros`, `cambios_usuarios`,
`usuarios_admins`, `usuarios_config`, `usuarios_solicitudes`.

**`naturisa-sap-movimientos` (env.sap)** — las 11 tablas se usan, es la base buena.

### Las dos tablas internas que salen en el dashboard

No son nuestras y no se borran: las crea y las mantiene el motor.

- **`sqlite_sequence`** — la crea SQLite sola en cuanto una tabla declara
  `INTEGER PRIMARY KEY AUTOINCREMENT`, y guarda el id mas alto entregado, para no
  reutilizarlo nunca aunque se borren filas. Hoy tiene **una sola fila**:
  `usuarios_solicitudes = 266`, que es la unica tabla que quedo con AUTOINCREMENT. Las
  filas de las tablas que fuimos borrando (por ejemplo `cambios_notificaciones`)
  desaparecieron solas con ellas. Pesa unos pocos bytes. Si algun dia no queda ninguna
  tabla con AUTOINCREMENT se vacia, pero el objeto sigue existiendo.
- **`_cf_KV`** — interna de Cloudflare D1.

Por eso el dashboard muestra 2 tablas mas que las 15 de la aplicacion.

## 2. BORRADAS — sobras de la migracion del 2026-12-11

Al separar las tablas de SAP se copiaron a `naturisa-sap-movimientos` pero nunca se
borraron del origen. El Worker ya las leia y escribia **solo** por `env.sap`.

| Tabla | Filas que tenia en `naturisa-db` | Filas vivas en `naturisa-sap-movimientos` |
|---|---|---|
| `sap_movimientos` | 188.662 | 234.943 |
| `consumo_balanceado` | 310.726 | 322.046 |
| `consumo_insumos` | 92.205 | 95.957 |
| `consumo_combustible` | 37.428 | 39.302 |
| `centro_costo` | 4.897 | 4.897 |
| `centro_costo_estructura` | 2.648 | 2.648 |
| `centro_costo_reparto` | 0 | 0 |
| `combustible_tipo_equipo` | 1 | 1 |
| `historial_ha` | 292 | 292 |
| `sap_sync_control` | 1 | 1 |

La copia de `naturisa-db` ya se habia quedado atras y seguia quedandose atras: nada la
actualizaba desde el 2026-12-11. Se fueron tambien sus indices (`idx_sap_mov_*`,
`idx_consumo_*`, `idx_ha_*`), que eran el grueso de los 160 MB liberados.

Script ejecutado: `limpieza_naturisa_db_2026-12-23.sql`.

Para revertir (D1 Time Travel, valido hasta el 2027-01-22):

```
wrangler d1 time-travel restore naturisa-db --bookmark=000011c3-00000000-0000514a-f3e23c47ea522f03991a24f9171b6b71
```

Bookmark despues de la limpieza: `000011c4-0000009a-0000514a-01aa2a6bc14fca3e236ee246279ceff7`.

## 3. RETIRADO DEL WORKER — tablas que se consultaban y no existian

Estas 4 tablas nunca llegaron a crearse en D1 (o se perdieron), asi que sus endpoints
venian fallando. Como ya no se usan, se saco el codigo en vez de crear las tablas.

| Tabla | Codigo retirado de `worker.js` |
|---|---|
| `tiempo_recorrido_muelles` | funcion `handleDbTiempoRecorridoMuelles` + ruta `GET /db/tiempo-recorrido-muelles` |
| `recursos_sucursal` | funcion `handleRecursosSucursal` + ruta `/d1/recursos-sucursal` (GET y PUT) |
| `activos_movimientos` | rutas `/d1/activos-fijos/movimientos` y `/d1/activos-fijos/movimiento` |
| `activos_ordenes` | rutas `/d1/activos-fijos/ordenes` y `/d1/activos-fijos/orden` |

Los schemas de las dos primeras quedan en el repo por si alguna vez hay que revivir algo:
`schema_tiempo_recorrido_muelles.sql` y `schema_recursos_sucursal.sql`.

`ha_manual` tampoco existe, pero esa no se toca: el Worker la crea sola con
`CREATE TABLE IF NOT EXISTS` sobre `env.sap` la primera vez que se llama al endpoint.

## 4. BAJA COMPLETA de Activos Fijos (2026-12-24)

La app ya no se usa, asi que se dio de baja entera:

- **Tabla `activos_fijos`** borrada de `naturisa-db` con sus indices (`idx_af_finca`,
  `idx_af_clase`, `idx_af_estado`). Tenia 23.989 filas; la base bajo de 204.7 a 197.9 MB.
  Script: `limpieza_activos_fijos_2026-12-24.sql`.
- **Worker**: se retiro `handleActivosFijos` completo y la ruta
  `/d1/activos-fijos*` (listado, resumen, detalle, import, editar). `worker.js` paso de
  5.430 a 5.281 lineas.
- **App**: se elimino la carpeta `Naturisa/activos-fijos/`
  (`activos-fijos.html`, `AF.ico`, `crear_icono.py`, `iniciar-activos-fijos.bat`).
  Ninguna otra pagina la enlazaba.

Todo quedo respaldado en `respaldo_activos_fijos/`:

| Archivo | Que es |
|---|---|
| `activos_fijos_2026-12-24.sql` | schema + las 23.989 filas (11 MB), exportado antes de borrar |
| `app/` | copia de la carpeta de la app |
| `schema_activos_fijos.sql` | schema original de las 3 tablas |

Si ya no lo querés ni de respaldo, se puede borrar esa carpeta entera.

## 5. Revision de las tablas `cambios_*` (2026-12-24)

| Tabla | Filas | Estado |
|---|---|---|
| `cambios_registros` | 98 | **Viva.** Es el nucleo. Todas de 2026, la ultima del 2026-11-29. |
| `cambios_usuarios` | 1 | **Viva.** Login y cambio de clave; se relee en cada request. |
| `cambios_notificaciones` | 2 (ambas activas) | **BORRADA** el 2026-12-24. Ver abajo. |
| `cambios_emails` | 429 (solo 1 vinculada) | **BORRADA** el 2026-12-24. Ver abajo. |
| `cambios_config` | 0 | **BORRADA** el 2026-12-24. |

### `cambios_emails` — borrada, nadie la consumia

Tenia 429 filas (426 correos distintos, ninguno vacio) pero solo 1 con `vinculado=1`.
Las unicas sentencias que la tocaban en todo `worker.js` eran el GET/POST/DELETE de su
propia ruta `/d1/cambios-emails`, y esa ruta no la llamaba ninguna pagina del workspace.
Ningun otro punto del Worker la leia: no participaba en el envio de correos ni en el
login. Era un CRUD sin pantalla y sin lector.

Se borro la tabla y se retiro la ruta del Worker. Respaldo de las 429 filas con su
schema: `respaldo_cambios/cambios_emails_2026-12-24.sql` (48 KB). Si el rehacer de
Control de Cambios necesita el directorio usuario -> correo, sale de ahi.

### `cambios_notificaciones` — borrada, su unico consumidor estaba muerto

Su unico lector era `/d1/cambios/email`, que armaba la lista de destinatarios con
`WHERE activo=1`. Pero esa ruta no la llamaba nadie: `control-cambios.html` solo usa
`/d1/cambios`, `/d1/cambios/login` y `/d1/cambios/clave`. Su ruta de administracion
(`/d1/cambios-notificaciones`) tampoco tenia pantalla. La notificacion por correo de un
registro nuevo estaba cableada pero no se disparaba desde ningun lado.

Y aun si se hubiera disparado, no habria servido: **`sendCambioEmail` ignora el parametro
`destinatarios`**. Tiene el `to` fijo a un gmail personal porque Resend no tiene dominio
verificado. O sea que la tabla no decidia nada.

Se borraron la tabla y las dos rutas. Respaldo:
`respaldo_cambios/cambios_notificaciones_2026-12-24.sql`.

`sendCambioEmail` se dejo en el Worker aunque ya no tiene llamador: contiene la plantilla
HTML del correo y sirve para el rehacer. Queda marcada con un comentario. Antes de volver
a enchufarla hay que verificar el dominio en Resend y hacer que respete los destinatarios.

### `cambios_usuarios` — sana, no se toca

1 sola fila: `jparraga`, rol `admin`. La clave esta hasheada (`pass_hash` + `pass_sal`) y
la columna vieja `password` en texto plano quedo vacia, asi que la migracion de hashing
del 06-dic-2026 se completo bien. La columna `email` esta vacia y no se usa.
El Worker la relee en cada request, asi que borrar la fila corta el acceso al instante.

Vestigios menores que podrian limpiarse en el rehacer: las columnas `password` y `email`
ya no aportan nada.

### Dato aparte: el namespace KV esta vacio

`naturisa-data` (binding `data`) no tiene **ninguna** clave. La ruta `/kv/` sigue
aceptando `excel`, `ciclos`, `cambios`, `cambios-dev`, `cambios-config`,
`cambios-config-dev`, `cambios-usuarios`, `hc:<id>` y `hc-index:<sub>`, pero no hay nada
guardado. Las claves `cambios-config*` y `cambios-usuarios` son del almacenamiento viejo
en KV, anterior a la migracion a D1.

## 6. BAJA COMPLETA de Capacitaciones (2026-12-24)

Se dio de baja el tema entero: tablas, rutas del Worker y las **dos** pantallas que
usaban los mismos datos.

- **Tablas** borradas de `naturisa-db`: `capacitaciones_plan` (209 filas) y
  `capacitaciones_asistentes` (39 filas), con sus indices.
- **Worker**: se retiraron `handleCapacitaciones`, `asegurarTablasCapacitaciones` y la
  ruta `/d1/capacitaciones*` (GET, PUT plan, DELETE plan, POST asistentes,
  DELETE asistentes). `worker.js` paso de 5.237 a 5.120 lineas.
- **Apps** eliminadas: `capacitaciones-naturisa/` (app propia con su `server.py`,
  `index.html` de 146 KB y repo git) y `Naturisa/capacitaciones-gantt/` (el cronograma,
  que pegaba a las mismas rutas). Ninguna otra pagina las enlazaba.
- Se borro tambien `schema_capacitaciones.sql` del worker.

Todo respaldado en `respaldo_capacitaciones/` (1.2 MB):

| Archivo | Que es |
|---|---|
| `capacitaciones_plan_2026-12-24.sql` | schema + las 209 filas |
| `capacitaciones_asistentes_2026-12-24.sql` | schema + las 39 filas |
| `app-capacitaciones-naturisa/` | la app completa, **con su carpeta `.git`** |
| `app-capacitaciones-gantt/` | la pantalla del cronograma |

**Ojo con el repo remoto.** `capacitaciones-naturisa` tenia su propio repositorio en
GitHub (`jparraga-naturisa/capacitaciones-naturisa`) y el local estaba **1 commit
adelante** del remoto: `4f4d993 Cronograma: fuera la aplicacion General`. Ese commit solo
existe dentro del `.git` respaldado. El repositorio de GitHub sigue publicado y no se
toco desde aqui: si tambien se quiere dar de baja, hay que borrarlo en GitHub.

## 7. BAJA de Clima (2026-12-24)

La tabla `clima` tenia 63.476 filas de 28 sucursales, con datos desde 2025-01-01 hasta
2027-01-08 (incluye pronostico). Estaba **viva en escritura y muerta en lectura**: el cron
la refrescaba cada 6 horas con 5 pasadas distintas, pero ninguna pantalla la consultaba.
Ningun `/db/clima*` aparece en el workspace fuera del propio Worker.

Lo retirado:

- **Tabla** `clima` borrada. La base bajo de 197.7 a 186.2 MB.
- **5 funciones de refresco** que corrian en cada vuelta del cron: `refrescarClima` y
  `refrescarClimaHoraria` (pronostico Open-Meteo), `refrescarClimaReal` y
  `refrescarClimaHorariaReal` (observado, que reintentaba 10 dias hacia atras en cada
  corrida) y `refrescarClimaInamhi`. Eso es trabajo y escrituras D1 que el cron deja de
  gastar cuatro veces al dia.
- **5 rutas**: `/db/clima`, `/db/clima/refrescar`, `/db/clima/inamhi`, `/db/clima/real`
  y `/db/clima/horaria/real`, con sus handlers.

`coordenadasPorSucursal` se conservo: la usa `refrescarMarea`. La tabla
`coordenadas_piscina` tampoco se toco.

Respaldo: `respaldo_clima/clima_2026-12-24.sql` (29 MB).

## 8. BAJA COMPLETA de Mareas-Gabarras (2026-12-24)

A diferencia de `clima`, estas tablas **si tenian lector**: `mareas-gabarras.html` leia
`/db/muelles`, `/db/marea-muelle` y `/db/marea`. Se dieron de baja porque se retiro la
aplicacion entera, no porque estuvieran huerfanas.

- **Tablas** borradas: `marea` (98.760 filas), `marea_muelle` (46.080) y `muelles` (8).
  La base bajo de 186.2 a 169.9 MB.
- **Worker**: se retiraron `refrescarMarea`, `refrescarMareaMuelle`,
  `recalcularMareaExtremos`, `recalcularMareaMuelleExtremos`, `handleDbMuelles` y las 8
  rutas `/db/marea*` con sus handlers. Del cron salieron los 2 refrescos de marea y sus
  2 recalculos de extremos.
- **`coordenadasPorSucursal` tambien se fue**: sus unicos llamadores eran los refrescos
  de clima y de marea. `coordenadas_piscina` sigue en pie, con su propia ruta.
- **App** eliminada: `Naturisa/mareas-gabarras/`. No estaba enlazada desde ninguna otra
  pagina; se abria sola con su `iniciar.bat`.
- **Schemas** borrados: `schema_marea.sql`, `schema_marea_muelle.sql`,
  `schema_muelles.sql`, `schema_tiempo_recorrido_muelles.sql` y `schema_clima.sql`.

Respaldo en `respaldo_mareas/` (28 MB): los tres exports SQL y la app completa.

## 9. BAJA de Recursos por Sucursal (2026-12-24)

Caso aparte: aca no habia tabla que borrar. `recursos_sucursal` nunca llego a existir en
D1, asi que la pantalla venia fallando desde siempre. La ruta `/d1/recursos-sucursal` se
habia retirado el 2026-12-23 y ahora se elimino tambien la app, que era su unica
consumidora: `Naturisa/recursos-sucursal/` (`recursos-sucursal.html`, `RS.ico`,
`crear_icono.py`, `iniciar.bat`). No estaba enlazada desde ninguna otra pagina.

Respaldo en `respaldo_recursos_sucursal/`: la app completa y
`schema_recursos_sucursal.sql`, que se movio ahi.

## 10. Pendiente: desplegar

Los cambios de `worker.js` (2026-12-23 y 2026-12-24) todavia no estan en produccion:

```
wrangler deploy
```
