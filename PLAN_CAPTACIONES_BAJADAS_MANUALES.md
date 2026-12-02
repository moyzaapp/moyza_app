# Plan: captaciones y bajadas registradas a mano, como los cierres

Fecha: 2026-12-02. Rama `63-agregar-moes`. Relacionado: `PLAN_CIERRES_MANUALES_Y_DIRECCIONES.md`
(§2.1, origen del mecanismo), `PLAN_CIERRES_DOS_AGENTES.md` (dos agentes), `PLAN_CIERRES_ENTRE_EMPRESAS.md`
(agentes de cualquier empresa).

## 1. Situación actual

| Indicador | Cómo se cuenta hoy | Dónde sale |
|---|---|---|
| Captaciones (`captaciones_crm`) | `properties.market_entry_date` en el período, por `agent_id` y empresa de la propiedad; desglose por `business_type` | Inicio (admin y agente), Rendimiento (tarjeta con objetivo semanal/mensual/anual), Evolución, lupa + CSV, actividad reciente del admin («captada el …»), snapshots |
| Bajadas (`bajadas`) | `property_price_history` con `new_price < old_price`, por agente y empresa de la propiedad | Igual que captaciones |
| Cierres (`cierres`) | Registros manuales de `closings` (admin; uno o dos agentes, de cualquier empresa) | Igual, más la pestaña Cierres de Resultados Comerciales |

Captaciones y bajadas salen del ETL del CRM; el usuario dice que no recogen varias
particularidades y, mientras las levanta, quiere meter el dato a mano como ya hace con los
cierres. Los objetivos (`target_captaciones_crm`, `target_bajadas`) no cambian: lo manual es el
**resultado**.

## 2. Decisiones (usuario, 2026-12-02: «lo recomendado»)

Además: **los contadores se reinician desde esta semana**. Lo que hoy se ve en producción por
el método automático (p. ej. 4 captaciones) no debe verse; solo lo que registre el admin. Como
la semana, el mes y el año en curso son períodos en vivo (no congelados), con D2 pasan a
contar solo lo manual nada más desplegar. Los snapshots ya congelados (semanas y meses
anteriores) conservan la cifra automática hasta que se registre o borre algo de ese período.

- **D1** Un registro por captación y por bajada (fecha, agente, Venta/Alquiler, propiedad
  opcional, nota), como un cierre. No una cifra mensual: así hay desglose venta/alquiler, lupa
  con detalle y snapshots coherentes.
- **D2** Mientras el indicador sea manual, **lo automático deja de contar del todo** (no se suma).
  Un interruptor en código (`MANUAL_INDICATORS`) decide qué indicadores son manuales; quitar
  una clave devuelve el cálculo automático sin migración. Consecuencias, iguales a las de los
  cierres en noviembre:
  - la cifra **en vivo** (semana, mes y año actuales) pasa a ser solo lo registrado a mano: el
    anual de 2026 arranca en lo que se registre;
  - los **snapshots congelados** (semanas y meses pasados) conservan la cifra automática hasta
    que se registre o borre un registro manual de ese período; entonces ese período pasa a
    contar solo lo manual.
- **D3** Pantalla: la pestaña **Cierres** pasa a llamarse **Registros** (`tab=registros`;
  `tab=cierres` sigue valiendo) y lista los tres tipos del año con una columna «Tipo» y chips
  para filtrar (Todos · Captaciones · Bajadas · Cierres). Totales de cabecera por tipo. El botón
  «Registrar» abre el mismo modal con un primer campo «Tipo» (Captación · Bajada de precio ·
  Cierre); el resto igual (Agente 1, Agente 2 opcional, fecha no futura, Venta/Alquiler,
  propiedad opcional de la empresa activa, nota). Borrar igual que hoy.
- **D4** Solo el admin registra y borra. Agente 2 disponible en los tres tipos (co-captación);
  cada agente suma 1, como en cierres.
- **D5** Actividad reciente del Inicio del admin: «Captación · {propiedad o Venta/Alquiler}» y
  «Bajada · …» salen de los registros manuales (fecha de registro), y dejan de salir las
  captaciones y bajadas automáticas del ETL mientras el indicador sea manual.
- **D6** La lupa de Rendimiento y el CSV listan los registros manuales (fecha, tipo, propiedad,
  nota, «con {Agente 2}»), y la explicación de la regla dice «registradas por el administrador».
- **D7** Objetivos, anillos, Evolución y cumplimiento del equipo: sin cambios de lógica.

## 3. Diseño

### 3.1 Modelo y migración

- `closings` gana `kind` (`String`, NOT NULL, default `'cierre'`): `cierre` | `captacion` |
  `bajada`. Índice `(company_id, kind, agent_id, closed_on)` sustituye al actual
  `(company_id, agent_id, closed_on)`. Migración tras la cabeza actual de la rama
  (`u7v8w9x0y1z2`); solo añade columna e índice, sin datos que migrar.
- El modelo `Closing` mantiene nombre y tabla (es la historia del mecanismo); docstring y
  `app/core/constants.py` con `ManualResultKind` (valores, etiqueta y clave de indicador).

### 3.2 Servicio y métrica

- `closing_service.create_closing(..., kind)` valida `kind`; `delete_closing` igual (por id).
  `_refresh_snapshots` pasa a `(kind, company_id, agent_id, day)`.
- `performance_report_service`:
  - `MANUAL_INDICATORS = {"captaciones_crm": "captacion", "bajadas": "bajada", "cierres": "cierre"}`.
  - `_indicator_spec(indicator)`: si está en `MANUAL_INDICATORS`, `Closing` filtrado por
    `kind`; si no, la spec automática de hoy (se conserva tal cual para poder volver).
  - `indicator_rows` / `_row_dict`: fila manual común a los tres (hoy solo cierres).
  - `refresh_closings_snapshot(agent_id, closed_on)` → `refresh_manual_snapshot(indicator,
    agent_id, day)`: recalcula las tres columnas del indicador en los snapshots congelados que
    contienen la fecha. Cierres sigue tocando mes y año; captaciones y bajadas tocan **también
    la semana** (tienen objetivo semanal).
  - Explicación de la regla por indicador manual.
- `dashboard_service`: actividad reciente lee `closings` por `kind` para los indicadores
  manuales; las ramas automáticas de captaciones y bajadas quedan detrás del mismo interruptor.

### 3.3 Pantalla (skill `moyza-ui-ux-pro`; clases ya en `static/css/tailwind.css`)

- `routes/commercial_results.py`: `TAB_RECORDS = "registros"` (alias `cierres`); `closings_context`
  acepta `kind` (filtro de chips) y devuelve totales por tipo; `create_closing` recibe `kind`;
  URL de retorno conserva año y chip. CSV de la lupa con «Fecha» y «Tipo» según indicador.
- `_closings.html` (renombrar a `_records.html`): chips, columna «Tipo» con badge por tono
  (captación verde, bajada amber, cierre blue, según `tokens.md`), modal con «Tipo».
- `home.html`: pestaña «Registros»; subtítulo «Objetivos, resultados, compradores y registros».
- `_metric_detail.html`: rama manual común. `dashboard/_admin.html`: iconos/tonos de los dos
  eventos nuevos. `activity_log_view.py`: «Registró una captación / bajada / cierre».

### 3.4 Tests

- Adaptar: `test_performance_service` (captaciones y bajadas ya no cuentan propiedades ni
  histórico), `test_dashboard_service` (actividad), `test_closings*` (kind, pestaña), lupa y CSV.
- Nuevos: alta y borrado de captación y bajada (uno y dos agentes, entre empresas); refresco de
  snapshot semanal; interruptor (indicador fuera de `MANUAL_INDICATORS` vuelve a lo automático);
  chips de la pestaña; 375 px (listado, modal).

### 3.5 Despliegue

`alembic upgrade head` + reinicio. Sin migración de datos: captaciones y bajadas en vivo
arrancan en 0 hasta que el admin registre.

## 4. Fases

1. Modelo, migración, servicio, métrica, snapshots, actividad, tests (un agente).
2. Pestaña Registros, modal, lupa, CSV, tests de ruta y móvil (un agente).
3. Revisión del diff y suite completa.

### Estado

- [x] Fase 1 (2026-12-02)
- [x] Fase 2 (2026-12-02)
- [x] Fase 3 (2026-12-02): diff de las dos fases revisado (modelo, migración, servicio, métrica,
  actividad, ruta y pestaña). Suite completa sin `test_scheduler`: 1634 passed, 7 skipped,
  1 deselected (`test_agente_no_puede_elegir_agente`, ajeno), 2 failed en
  `tests/test_property_review_service.py` por las `property_reviews` reales de la base local
  (ajeno). El árbol lleva mezclados los cambios de `PLAN_RESERVA_COMPRADORES.md` (otra sesión)
  en varios de los mismos archivos (`constants.py`, `dashboard_service.py`,
  `commercial_results.py`, `ui_macros.html`); su migración `w9x0y1z2a3b4` cuelga de
  `v8w9x0y1z2a3`. Pendientes de la Fase 2: tonos del badge «Tipo» en `tokens.md` y `gap-2` en
  `ui.tabs` para volver a usar el macro en `home.html`.

Fase 1, hecho:

- **Modelo y migración**: `models/closing.py` con `kind` (`String`, NOT NULL, `server_default
  'cierre'`) e índice `ix_closings_company_kind_agent_closed_on (company_id, kind, agent_id,
  closed_on)` en lugar de `ix_closings_company_agent_closed_on`. Migración
  `v8w9x0y1z2a3_closings_kind.py` (sobre `u7v8w9x0y1z2`). `core/constants.py`: clase
  `ManualResultKind` (`CAPTACION`/`BAJADA`/`CIERRE`, `values()` en orden captación, bajada,
  cierre; `is_valid()`, `label()` «Captación»/«Bajada de precio»/«Cierre», `indicator()` →
  `captaciones_crm`/`bajadas`/`cierres`).
- **Servicio** (`closing_service.py`): `create_closing(db, company_id, agent_ids, business_type,
  closed_on, property_id=None, notes=None, created_by=None, kind="cierre")` valida el tipo
  (`ClosingError("Indica el tipo de registro")`) y lo guarda en los dos registros;
  `_refresh_snapshots` recibe `(kind, company_id, agent_id, day)`; `DeletedClosing` gana `kind`.
- **Métrica** (`performance_report_service.py`): `MANUAL_INDICATORS` (interruptor) y
  `MANUAL_SNAPSHOT_PERIODS`; `_indicator_spec` mira primero el interruptor (`Closing` filtrado
  por `kind`) y conserva las specs automáticas de captaciones y bajadas. Fila manual común en
  `_row_dict` (`id, manual=True, record_kind, record_label, date, kind, notes, shared_with` +
  campos de la propiedad). `refresh_closings_snapshot` → `refresh_manual_snapshot(indicator,
  agent_id, day)` (renombrado en todos los usos; sin alias): cierres mes y año; captaciones y
  bajadas semana, mes y año; un indicador fuera del interruptor no se recalcula. Frase de la
  regla «captaciones registradas por el administrador» / «bajadas de precio registradas por el
  administrador» si el indicador es manual.
- **Actividad del Inicio del admin** (`dashboard_service.activity_feed`): `MANUAL_FEED_EVENTS`
  por tipo; una consulta a `closings` de los tipos manuales (un evento por `pair_key`):
  «Captación · …» (`kind="captacion"`, icono `home`, tono `gray`, «captada el …»), «Bajada · …»
  (`kind="bajada"`, `trending_down`, `amber`, «bajada el …»), cierre sin cambios. Las ramas del
  CRM (`market_entry_date`, `PropertyPriceHistory`) solo corren si su indicador no está en el
  interruptor. `feed_item.html` no usa `kind`: sin cambios de plantilla.
- **Ruta** (`commercial_results.py`): `create_closing` acepta `kind` (`Form`, por defecto
  `cierre`); flashes «Captación de X registrada (fecha)», «Bajada de X registrada (fecha)»,
  «Cierre de X registrado (fecha)» y «Captación/Bajada/Cierre eliminad@[ a los dos agentes]».
  `activity_log_view.py` sin cambios.
- Migración probada en local (la base tiene la fila ajena `q3c4p5t6a7b8`, así que SQL offline):
  `alembic upgrade u7v8w9x0y1z2:v8w9x0y1z2a3 --sql | psql`, `downgrade
  v8w9x0y1z2a3:u7v8w9x0y1z2 --sql | psql` y upgrade otra vez, sin errores. La base queda en
  `v8w9x0y1z2a3`; los 6 cierres existentes quedan con `kind='cierre'`.
- Tests: nuevo `tests/test_manual_results.py` (21: tipos y etiquetas, frase de la regla manual y
  automática, alta y borrado de captación y de bajada con uno y dos agentes y entre empresas,
  tipo no válido, por defecto cierre, lo automático no suma, interruptor sin la clave, refresco
  del snapshot semanal/mensual/anual de captaciones y semanal de bajadas, cierres sin semana,
  filas de la lupa y CSV, actividad del admin, actividad con el interruptor, ruta con tipo y
  flashes, ruta con tipo no válido). Adaptados: `test_performance_service`, `test_dashboard_service`,
  `test_unified_view_dashboard`, `test_unified_view_results`, `test_metric_detail`,
  `test_commercial_results`, `test_dashboard_routes` (las captaciones pasan a registros manuales),
  `test_indicator_rows` (fixture autouse que deja captaciones y bajadas automáticas para seguir
  cubriendo sus specs), `test_closings_metric` (nombre nuevo). Los archivos del plan y vecinos:
  465 passed; suite completa sin `test_scheduler`: 1610 passed, solo los 3 fallos ajenos
  conocidos (`test_agente_no_puede_elegir_agente` y 2 de `test_property_review_service`).
  `test_admin_home_kpis_equipo_cumplimiento_y_atencion` pasa.
- Nota: al terminar apareció en el árbol el trabajo en curso de PLAN_RESERVA_COMPRADORES.md
  (`property_alerts.reserved_at`, migración `w9x0y1z2a3b4` sobre `v8w9x0y1z2a3`, sin aplicar en
  la base local). Mientras no se aplique, los tests que crean alertas fallan con
  `UndefinedColumn reserved_at`; no es de esta fase. Esa interrupción dejó restos de
  `test_metric_detail` (2 agentes, 1 usuario, 53 propiedades y sus captaciones `PYTEST-TRAZA-RUTA`),
  borrados a mano.

Desviaciones:

- Puente hasta la Fase 2 para no dejar la lupa rota: `_metric_detail.html` usa la rama de
  cierres cuando `manual` es verdadero (la ruta pasa `manual` al contexto; captaciones y bajadas
  automáticas quedan con `and not manual`), y el CSV de un indicador manual usa las columnas de
  cierres con «Fecha» en vez de «Fecha de cierre» (`_metric_csv_columns`). La Fase 2 añade la
  columna «Tipo» y lo que haga falta.
- `closings_context` (pestaña Cierres) filtra `kind == 'cierre'` hasta que la Fase 2 la convierta
  en Registros con chips.
- El downgrade borra los registros que no son cierres antes de quitar la columna (sin ella
  contarían como cierres).

Fase 2, hecho:

- **Ruta** (`routes/commercial_results.py`): `TAB_RECORDS = "registros"` y `TAB_ALIASES = {"cierres":
  "registros"}` (el alias pinta la misma pestaña, sin redirección). Parámetro `?kind=` (chip;
  `_records_kind` lo valida, uno desconocido = Todos). `closings_context(db, company_id, year,
  today, kind=None)`: lista los tres tipos del año, filtra por el chip y devuelve
  `records_totals` (por tipo, en el orden de `ManualResultKind.values()`: total, venta, alquiler y
  compartidos, por operación con `pair_key`; siempre del año entero, con o sin chip),
  `records_kind`, `record_kinds`, `record_labels`. `_closings_url` → `_records_url(year, kind)`.
  Alta y borrado reciben `return_kind` (el chip): el borrado y los errores vuelven a ese chip; el
  alta, si había chip, va al chip del tipo registrado (para ver la fila nueva) y, sin chip, a
  Todos; año del registro como antes. Mensajes genéricos: «Indica la fecha», «La fecha no puede
  ser futura», «No se pudo guardar el registro», permisos «…captaciones, bajadas y cierres».
- **Servicio** (`closing_service.py`): mensajes sin «cierre» («Un registro puede ser de dos agentes
  como máximo», «Los dos agentes deben ser distintos», «Indica si es de Venta o de Alquiler»,
  «Registro no encontrado en la empresa activa»).
- **Plantilla**: `_closings.html` → `_records.html` (con `mv`). Cabecera «Registros» con año
  (conserva el chip) y botón «Registrar»; totales por tipo en tres tarjetas (`dl`; en móvil, una
  línea por tipo); chips Todos · Captaciones · Bajadas · Cierres (estilo de los chips de período de
  Actividad Usuarios, `aria-current`); columna «Tipo» con `ui.badge` y punto (captación green,
  bajada amber, cierre blue). Modal «Registrar» con primer campo «Tipo» (select requerido; sin
  chip, «Elige el tipo»; con chip, preseleccionado), etiqueta «Fecha» y textos sin «cierre».
  Borrado: título y textos por tipo («¿Eliminar la captación?», «Se eliminará la captación de … del
  … (Venta).», «Dejará de contar en la métrica Captaciones…»). Vacíos «Aún no hay registros en
  {año}» y con chip «No hay captaciones / bajadas de precio / cierres en {año}».
  `home.html`: pestaña «Registros» y subtítulo «Objetivos, resultados, compradores y registros
  del equipo».
- **Lupa y CSV**: revisados, sin cambios (la lupa es por indicador y la rama manual no dice
  «cierre»; el CSV de captaciones y bajadas ya lleva «Fecha»).
- **Actividad**: `activity_log_view.py` «Registró una captación, bajada o cierre» / «Eliminó una
  captación, bajada o cierre» (el log solo ve la ruta, no el formulario). El enlace de la
  actividad reciente del Inicio (`dashboard_service`) va a `?tab=registros&year=…&kind=<tipo>`.
- **Tests**: nuevo `tests/test_records_tab.py` (8: alta de captación compartida, bajada y cierre
  desde el formulario con sus flashes; listado con los tres tipos, badge y orden; totales por tipo
  con y sin chip; chip que filtra, conserva el año y preselecciona el tipo del modal; vacíos con y
  sin chip; alias `tab=cierres`; alta y borrado desde un chip vuelven al chip; agente sin pestaña
  ni alta). Adaptados: `test_closings_routes`, `test_closings_shared_routes` (redirecciones a
  `tab=registros`, totales por tipo, textos del modal), `test_commercial_results` (pestaña,
  chip, chip desconocido y alias renderizan), `test_closings_metric` y `test_manual_results` (enlace
  de la actividad). Archivos del plan y vecinos: 240 passed. Suite completa sin `test_scheduler`
  (antes de los últimos retoques de plantilla): 1633 passed, 4 fallos ajenos
  (`test_agente_no_puede_elegir_agente`, 2 de `test_property_review_service` y
  `test_alerts_pagination::test_ruta_vista_por_defecto_solo_abiertas`, que espera un texto de
  `alerts/list.html` que cambió el trabajo de PLAN_RESERVA_COMPRADORES.md). Ninguno bloqueado
  por `reserved_at` (la columna ya existía en la base al ejecutar).
- **Móvil 375 px** (Chromium headless por CDP, admin MOYZA, con una captación compartida y una
  bajada `@demo-registros` creadas con `closing_service` y borradas al final): pestaña Registros,
  chip Captaciones, alias `tab=cierres`, modal de alta (con chip Bajadas) y modal de borrado:
  `scrollWidth` 375 y ningún elemento desbordado fuera de un contenedor con scroll.

Desviaciones:

- Pestañas a 375 px: con «Registros» (más larga que «Cierres») las cuatro no caben con el `gap-3`
  móvil de `ui.tabs` y la activa se cortaba 8 px. `components/ui_macros.html` es de otro trabajo
  en curso, así que `home.html` pinta el mismo HTML que el macro con `gap-2 sm:gap-6` (las cuatro
  acaban en 355 px de 359). Cuando se pueda, cambiar el macro a `gap-2` (y su comentario) y volver
  a `{{ ui.tabs(...) }}`.
- El tono del badge «Tipo» no está en `references/tokens.md` (archivo con cambios de otro trabajo
  en curso): añadir al mapa de estados «Registro manual: captación green, bajada amber, cierre
  blue». Coincide en color con Operación (Venta blue, Alquiler amber); el badge de tipo lleva punto
  y el de operación no.
- Tras un alta desde un chip se vuelve al chip del tipo registrado, no al chip de origen.
