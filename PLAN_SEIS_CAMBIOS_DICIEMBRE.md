# Plan: seis cambios de diciembre (semana viernes 14:00, perfil económico, avisos de inmueble nuevo, resaltado, borradores de visita, gráfico del Inicio)

Fecha: 2026-12-09. El usuario pidió los seis cambios y aceptó «lo recomendado» en
todas las preguntas. Se ejecutan en este orden, uno detrás de otro, con agentes
Opus en esfuerzo alto, tests y comprobación en móvil, sin commitear:

1. Semana de viernes 14:00 a viernes 14:00 (hora de Madrid) — §A
2. Perfil económico del comprador — §B
3. Aviso de inmueble nuevo a todos los agentes — §C
4. Resaltar los avisos de propiedades por revisar — §D
5. Hojas de visita en borrador — §E
6. Gráfico del Inicio con selector de métrica y de comercial — §F

Reglas comunes:

- Skill de diseño `.claude/skills/moyza-ui-ux-pro` (tokens, macros `ui.*`, linter
  `scripts/ui_lint.py`). CSS compilado: `bash backend/scripts/build_css.sh` y
  `docker restart moyza_backend` (después `docker exec moyza_backend pip install pytest`).
- Tests: `docker exec moyza_backend python -m pytest tests -q -p no:cacheprovider -W ignore`.
  Fallos conocidos previos: `test_check_automatic_reports_con_propiedad_activa`,
  `test_agente_no_puede_elegir_agente`, `test_admin_home_kpis_equipo_cumplimiento_y_atencion`
  y los dependientes de datos de `test_property_review_service` mientras haya una
  revisión pendiente de demo.
- Migraciones: encadenar desde la cabeza actual (`w9x0y1z2a3b4` al empezar). Aplicar
  en local con `alembic upgrade --sql` por `psql` (hay dos filas en `alembic_version`).
- Cada plan deja al final su «Estado» con lo hecho y lo que quedó fuera.

---

## A. Semana comercial de viernes 14:00 a viernes 14:00 (hora de Madrid)

### A.1 Situación

- `PerformanceReportService.current_week_start` / `week_bounds` / `normalize_start` /
  `period_label` definen la semana como lunes 00:00 → domingo 23:59:59 en UTC naive.
- El Inicio (`dashboard_service.current_periods`, `trend_weeks`, `_weekly_contacts`,
  `_weekly_visits` con `date_trunc('week')`), Resultados comerciales, los objetivos
  y los informes congelados usan esas funciones. La congelación semanal corre el
  lunes a las 00:01 sin zona horaria (`jobs/scheduler.py`).
- `app/core/business_calendar.py` ya tiene `MADRID`, `to_madrid`, `to_utc`.

### A.2 Decisiones

| # | Pregunta | Decisión |
|---|----------|----------|
| 1 | ¿Solo visitas y contactos o toda la semana? | **Toda la semana comercial**: contactos, visitas, cierres, captaciones, bajadas, objetivos semanales, «Esta semana» del Inicio, Resultados comerciales, tendencias e informes congelados cuentan el mismo tramo. |
| 2 | Tramo | De **viernes 14:00 a viernes 14:00, hora de Madrid** (con cambio de hora incluido: los límites se calculan en Europe/Madrid y se convierten a UTC naive, que es como guarda la base de datos). |
| 3 | Congelación | El job semanal pasa a **viernes 14:01 hora de Madrid** (`timezone="Europe/Madrid"` en el `cron`). Congela la semana que acaba de terminar. |
| 4 | Informes ya congelados | **Quedan como están** (su `period_start` es un lunes 00:00). La etiqueta reconoce los inicios antiguos y los muestra como antes (lun–dom). Los nuevos salen con el tramo nuevo desde el despliegue. |
| 5 | Mes y año | Sin cambios. |
| 6 | Configurable | `WEEK_START_WEEKDAY=4` (viernes) y `WEEK_START_HOUR=14` en `config.py`, por si hubiera que ajustarlo; la zona es siempre Madrid. |

### A.3 Diseño

- Nuevo módulo `app/core/business_week.py` (o dentro de `business_calendar`): 
  - `week_start_containing(moment_utc: datetime) -> datetime` (naive UTC): último
    viernes 14:00 Madrid ≤ `moment_utc`.
  - `week_start_for_date(day: date) -> datetime`: viernes 14:00 Madrid del viernes
    más reciente ≤ `day` (`day - ((day.weekday() - 4) % 7)` días). La semana «del»
    viernes D es la que empieza en D 14:00; sábado, domingo… jueves siguientes caen
    en esa misma semana. Se usa al leer `period_start=YYYY-MM-DD` de la URL: el
    parámetro es la fecha del viernes de inicio (los enlaces anterior/siguiente
    escriben esa fecha).
  - `week_end(start_utc) -> datetime`: `start + 7 días - 1 s` (en UTC; coincide con
    viernes 13:59:59 Madrid salvo en la semana del cambio de hora, donde el tramo
    dura 167 o 169 horas; es correcto).
  - `is_legacy_week_start(value)`: lunes 00:00:00 (informes antiguos).
  - `week_label(start_utc)`: «vie 4 dic 14:00 – vie 11 dic 14:00 2026» en hora de
    Madrid; para inicios antiguos, la etiqueta previa (lun–dom).
- `PerformanceReportService`: `current_week_start(now)` → `week_start_containing`;
  `week_bounds` → `(start, week_end(start))`; `normalize_start(WEEKLY, value)` →
  `week_start_containing(value)` salvo si `is_legacy_week_start(value)` (devuelve
  el mismo valor, para que los informes antiguos se identifiquen a sí mismos);
  `period()` con cadena de fecha → `week_start_for_date`; `shift_period` semanal
  sigue sumando 7 días **en Madrid** (recalcular: `week_start_containing(start + 7d + 1h)`
  para absorber el cambio de hora, o convertir a Madrid, sumar días y volver);
  `period_label` → `week_label`. `MONTH_ABBR`, `is_current_period` sin cambios de API.
- `dashboard_service`: `trend_weeks` devuelve inicios de semana nuevos;
  `_weekly_contacts` / `_weekly_visits` dejan de usar `date_trunc('week')`: traen
  `(agent_id, created_at)` del rango y agrupan en Python con `week_start_containing`
  (volumen pequeño: 8–12 semanas), o `CASE` por tramo. `week_label(start)` → «4 dic».
- `jobs/scheduler.py`: `day_of_week="fri", hour=14, minute=1, timezone="Europe/Madrid"`.
  Revisar los demás cron sin zona que dependan del día (solo el semanal cambia).
- Textos: donde diga «esta semana (lunes a domingo)» o similar, actualizar
  («semana comercial: de viernes 14:00 a viernes 14:00»). Buscar en plantillas y en
  los informes/PDF. En Resultados comerciales el selector de semana sigue siendo
  por fecha: mostrar la etiqueta nueva.
- Tests: actualizar los que fijan lunes (`test_performance_service.py`,
  `test_dashboard_service.py`, `test_scheduler.py`, `test_commercial_results.py`) y
  añadir `tests/test_business_week.py`: jueves 23:59 Madrid pertenece a la semana
  anterior; viernes 14:00 abre semana; viernes 13:59 no; semana de cambio de hora
  (último domingo de octubre / marzo) dura 169/167 horas; `week_start_for_date` del
  viernes y del sábado dan el mismo inicio; etiqueta de inicio antiguo.

---

## B. Perfil económico del comprador

### B.1 Situación

- `BuyerSearchCriteria` (una por comprador) guarda los criterios de cruce; el
  formulario es la macro `search_profile_fields` en
  `components/search_profile_form.html`, con JS `static/js/search-profile.js`. Se
  guarda desde `POST /alerts/{id}/search-profile`, desde el seguimiento
  «Contactado» (`alerts.py`, `_store_alert_profile`) y desde la ruta antigua
  `POST /buyers/{id}/search-criteria`.
- `Buyer` solo tiene nombre, teléfono, email, notas y empresa. No existe la pareja
  ni datos económicos. El Excel de compradores (`buyer_export_service.py`) saca
  `Notas` = `buyer.notes`.

### B.2 Decisiones

| # | Pregunta | Decisión |
|---|----------|----------|
| 1 | ¿Dónde se guardan? | En el **comprador** (datos de la persona), tabla nueva 1:1 `buyer_finances`. **No afectan al cruce** de propiedades. |
| 2 | Campos (todos opcionales) | Otro comprador (nombre, teléfono); ahorro disponible (€); contrato del comprador y contrato del otro comprador: indefinido / temporal / en paro; financiación: en estudio / no ha comenzado; préstamos: no tiene / sí tiene + texto libre (varios, uno por línea); al contado (€): importe que puede pagar sin hipoteca; notas. |
| 3 | ¿Dónde se rellena? | En el mismo formulario del perfil, bloque plegado «Situación económica (opcional)» debajo de «Imprescindibles», en los tres sitios donde se usa la macro. Se guarda en el mismo POST. |
| 4 | ¿Dónde se ve? | Resumen corto en la tarjeta del comprador de la alerta y en la ficha del comprador (solo con datos); columnas nuevas en el Excel. En el listado, no. |
| 5 | Visibilidad | Como el resto de la ficha: el agente de la alerta y el admin. |

### B.3 Diseño

- Modelo `BuyerFinance` (`app/models/buyer_finance.py`), tabla `buyer_finances`:
  `id`, `buyer_id` (FK `buyers.id` ON DELETE CASCADE, único), `co_buyer_name`
  (String), `co_buyer_phone` (String), `savings` (Numeric), `contract` (String:
  `indefinido|temporal|en_paro`), `co_buyer_contract` (idem), `financing` (String:
  `en_estudio|no_ha_comenzado`), `has_loans` (Boolean nullable: None = sin indicar),
  `loans_detail` (Text), `cash_amount` (Numeric), `notes` (Text), `created_at`,
  `updated_at`. Relación `Buyer.finance` (uselist=False). Migración nueva.
- Constantes en `constants.py`: `ContractType`, `FinancingStatus` con `choices()`
  y etiquetas en español.
- Servicio `buyer_finance_service.py`: `values_from_form(form) -> dict | None`
  (None si todo vacío), `store(db, buyer, values)` (crea/actualiza; si todo vacío y
  existe, lo vacía), `summary(finance) -> list[(etiqueta, valor)]` para las vistas y
  `export_columns()` para el Excel. Importes con separador de miles y «€».
- Formulario: en la macro, tras «Imprescindibles», `<details>` «Situación económica
  (opcional)» abierto si ya hay datos. Campos con `ui.field` / `ui.select`, prefijo
  `fin_` en los `name` para no chocar con los del perfil. Préstamos: select «Sin
  indicar / No tiene / Sí tiene» y textarea que se muestra solo con «Sí tiene» (JS
  pequeño en `search-profile.js`). Contrato del otro comprador solo si hay nombre
  del otro comprador (JS: mostrar al escribir).
- Guardado: en `_store_alert_profile` y en la ruta antigua de compradores, tras
  guardar los criterios, `buyer_finance_service.store`. El seguimiento «Contactado»
  usa el mismo camino.
- Vistas: `alerts/detail.html` (tarjeta del comprador: bloque «Situación económica»
  con la lista de pares) y `buyers/detail.html` (ídem). Reutilizar un `include`
  `components/buyer_finance_summary.html`.
- Excel (`buyer_export_service.py`): columnas «Otro comprador», «Tel. otro comprador»,
  «Ahorro», «Contrato», «Contrato otro comprador», «Financiación», «Préstamos»,
  «Detalle préstamos», «Al contado», «Notas económicas», tras las de criterios.
- Tests `tests/test_buyer_finance.py`: guardar desde el perfil de la alerta y leer en
  la ficha; vacío no crea fila; actualizar vacía; el cruce de propiedades no cambia
  (`criteria_matches_property` ignora la tabla); Excel incluye las columnas.

---

## C. Aviso de inmueble nuevo a todos los agentes

### C.1 Situación

- `property_review_service.register_new_properties` detecta las propiedades nuevas
  (activas con captador, no históricas) y `notify_pending` avisa **solo al captador**
  (`property_review_pending`). El Inicio separa esos avisos en el cuadro
  «Propiedades nuevas» (`NotificationKind.PROPERTY_KINDS`).
- Las notificaciones se ven por `company_match(Notification.company_id, ids del usuario)`:
  un agente solo de MOES no ve una notificación creada en la empresa MOYZA.

### C.2 Decisiones

| # | Pregunta | Decisión |
|---|----------|----------|
| 1 | ¿Cuándo? | **Al detectarla** (misma pasada que el aviso de revisión), sin esperar al OK del captador. |
| 2 | ¿A quién? | A **todos los usuarios agente activos de las dos empresas**, salvo el captador (ya recibe el de revisión). Sin filtrar por ciudad ni empresa. |
| 3 | ¿Dónde? | En el mismo cuadro «Propiedades nuevas» del Inicio, la campana y `/notifications`, tono violeta, icono `home`. |
| 4 | Volumen | Un aviso por propiedad y agente (lo acordado). Las históricas del CRM y las no activas no avisan. Interruptor `PROPERTY_NEW_NOTIFY_ENABLED` (true). |
| 5 | Empresa del aviso | El aviso se crea en **una empresa del destinatario** (la primera activa de sus empresas) para que lo vea; el título lleva la empresa de la propiedad: «Inmueble nuevo en MOES PREMIUM · {título}». |

### C.3 Diseño

- `NotificationKind.PROPERTY_NEW = "property_new"`, en `PROPERTY_KINDS`, estilo
  `("home", "violet")`.
- `property_review_service.notify_pending`: tras avisar al captador, llamar a
  `notify_new_property_to_all(db, prop, review, now)`: destinatarios = usuarios
  activos con rol agente de cualquier empresa activa (helper nuevo en
  `user_scope` o `notification_service`: `active_agent_users(db) -> list[(user, company_id)]`),
  excluyendo los usuarios del captador; agrupar por `company_id` del destinatario y
  llamar a `notify(...)` una vez por grupo con `entity=("property", prop.id)`.
  Título «Inmueble nuevo en {empresa} · {título}», cuerpo `property_summary(prop)`
  (ciudad, tipo, precio), URL a la ficha de la propiedad.
- Se marca `review.notified_at` igual que hoy; la deduplicación de 24 h por
  entidad evita repetir si la pasada se ejecuta dos veces.
- Pantalla de seguimiento `/properties/seguimiento-nuevas`: columna «Avisados» con
  el número de agentes avisados (consulta por `kind=property_new` y entidad).
- Tests en `tests/test_property_review_service.py`: avisa a agentes de las dos
  empresas, no al captador, no a usuarios de baja ni admin; histórica no avisa;
  interruptor apagado no avisa; el agente de MOES lo ve en su `recent`.

---

## D. Resaltar los avisos de propiedades por revisar

### D.1 Situación

- `dashboard/components/notification_item.html` solo cambia el fondo por leído / no
  leído (azul suave). Los avisos de revisión (`property_review_pending`,
  `property_review_fixed`), de compradores compatibles (`property_match`) y, tras
  §C, de inmueble nuevo (`property_new`) se distinguen solo por el icono.

### D.2 Decisiones

| # | Pregunta | Decisión |
|---|----------|----------|
| 1 | Color | **Violeta claro** (`bg-violet-50`, borde izquierdo `border-l-4 border-violet-400`) para los avisos que exigen revisar la ficha; sin leer, un punto violeta. Los demás avisos de propiedades siguen sin fondo (azul suave si no leídos). |
| 2 | Etiqueta | Chip «Revisar ficha» (violeta) en los de revisión; «Compradores» en los de cruce; «Inmueble nuevo» en los de §C. |
| 3 | Dónde | Inicio del agente y del admin, campana, `/notifications`. |

### D.3 Diseño

- `notification_service.serialize` añade `emphasis` (`"review"` para
  `PROPERTY_REVIEW_PENDING` / `PROPERTY_REVIEW_FIXED`, `None` en el resto) y
  `label` (texto del chip por kind, solo para `PROPERTY_KINDS`).
- `notification_item.html`: clases de fondo según `n.emphasis` y `n.read`; chip con
  `ui.badge` tras el título. Campana (`notifications.js`, plantilla del desplegable):
  mismas clases.
- Tokens: anotar en `tokens.md` «violeta de fondo = ficha por revisar».
- Linter de UI y captura móvil a 375 px del Inicio con las tres clases de aviso.
- Tests: `serialize` devuelve `emphasis`/`label`; el Inicio pinta `bg-violet-50` solo
  para la revisión.

---

## E. Hojas de visita en borrador

### E.1 Situación

- `PropertyVisit.visit_status`: `draft` (al crear), `preview` (tras aceptar
  términos), `signed`, `completed`. El alta (`_save_new_visit`) siempre redirige a
  la vista previa y avisa al captador en ese momento (`notify_visit_created`).
- El listado de visitas no muestra el estado; no hay filtro. La edición ya existe y
  vuelve a `preview` si no está firmada; `visit_agents_locked` solo con
  `signed`/`completed`.
- Las métricas (`performance_report_service._visits_query`, `dashboard_service`
  `_weekly_visits`, `_visit_counts`) cuentan todas las visitas por `created_at`,
  cualquier estado.

### E.2 Decisiones

| # | Pregunta | Decisión |
|---|----------|----------|
| 1 | Cómo se deja en borrador | Botón secundario **«Guardar y firmar después»** en el formulario de alta (inventario y externa). Guarda, vuelve al listado con flash «Hoja guardada como borrador». «Guardar y firmar» sigue como hoy. |
| 2 | Cómo se ve | En el listado, badge **«Borrador»** (ámbar) en `draft`/`preview`, acción «Continuar» (lleva a la vista previa y firma) y «Editar». Filtro «Estado: Todas / Borradores / Firmadas». KPI «Borradores» en el listado del agente si hay alguno. |
| 3 | Quién edita | El agente de la visita, su acompañante y el admin, hasta que se firme (como hoy). |
| 4 | Métricas | **Solo cuentan las firmadas** (`signed`, `completed`) en contadores, objetivos, tendencias, Resultados comerciales y snapshots nuevos. Fecha: sigue siendo `created_at` de la visita (la fecha de la visita), no la de firma. |
| 5 | Aviso al captador | «Visita en tu propiedad» pasa de **crear** a **firmar** (al guardar la firma). El aviso al acompañante también al firmar. |
| 6 | Borradores olvidados | Sin recordatorio automático por ahora; el filtro y el KPI bastan. |

### E.3 Diseño

- Constantes: `VisitStatus` en `constants.py` con `DRAFT`, `PREVIEW`, `SIGNED`,
  `COMPLETED`, `UNSIGNED = (DRAFT, PREVIEW)`, `COUNTED = (SIGNED, COMPLETED)` y
  etiquetas; `visit_agents.LOCKED_VISIT_STATUSES` pasa a usarla.
- Alta: `create_visit` / externa leen `action=draft` del formulario (`name="action"`
  en los botones); `_save_new_visit(..., stay_draft=True)` no redirige a la vista
  previa ni avisa. Evento de auditoría `draft_saved`.
- Firma: en el API que guarda la firma (estado → `signed`), llamar a
  `notify_visit_created` (renombrar a `notify_visit_signed` manteniendo el texto) si
  no se avisó antes. Guardar en auditoría que se avisó. `notify_visit_created` deja de
  llamarse al crear.
- Listado `visits/table.html` y filtros: parámetro `estado` (`todas|borrador|firmada`);
  badge con `ui.badge`; acciones según estado. Vista unificada del agente igual.
- Métricas: helper `counted_visits_filter()` (`PropertyVisit.visit_status.in_(COUNTED)`)
  aplicado en `_visits_query`, `_weekly_visits`, `_visit_counts` y en cualquier
  recuento de visitas del admin (hojas por agente, KPI equipo). Documentar en
  `PLAN_HOJAS_VISITA_POR_AGENTE.md` una nota.
- Detalle de visita en borrador: aviso «Sin firmar: el cliente aún no ha firmado»
  con botón «Continuar y firmar».
- Tests `tests/test_visit_drafts.py`: alta con `action=draft` → `draft`, no notifica,
  redirige al listado; firmar notifica una vez; filtro de borradores; el contador
  semanal ignora `draft`/`preview` y cuenta `signed`/`completed`; el borrador se
  puede editar y el firmado no cambia de agentes (ya cubierto).

---

## F. Gráfico del Inicio con selector de métrica y de comercial

### F.1 Situación

- Macro `dashboard/components/trend_chart.html`, JS `dashboard.js` (`mountTrend`).
  Admin: barras apiladas de visitas por agente (top 5 + Otros) y línea de contactos,
  12 semanas (`team_trend`). Agente: líneas de visitas y contactos, 8 semanas
  (`agent_trend`). Sin selectores. Las series semanales salen de `_weekly_*`.
- Cierres, captaciones y bajadas viven en `closings` (`kind`: cierre, captacion,
  bajada; fecha `closed_on`; `agent_id`; `MANUAL_INDICATORS`), ya usados por los KPI
  de Resultados comerciales.

### F.2 Decisiones

| # | Pregunta | Decisión |
|---|----------|----------|
| 1 | Métricas | Selector **Visitas / Contactos / Cierres / Captaciones / Bajadas / Todo**. |
| 2 | Comercial | En el Inicio del admin, selector **Todos / cada comercial activo de la empresa**. En el del agente, solo la métrica (sus datos). |
| 3 | Forma | Una métrica: barras por semana (admin con «Todos»: apiladas por comercial, top 5 + Otros, como hoy; un comercial: barras simples). «Todo»: cinco líneas de la selección. |
| 4 | Periodo | **12 semanas comerciales** (§A) hasta la actual, fijo. |
| 5 | Datos | Todo precalculado en el servidor en un JSON (`weeks`, `agents`, `series[metric][agent_id]`); el JS cambia de serie sin llamadas. Los valores coinciden con los KPI (mismas consultas y filtros que Resultados comerciales, incluidas visitas firmadas de §E). |
| 6 | Memoria | La selección se guarda en `localStorage` por usuario (`moyza.trend.metric`, `moyza.trend.agent`). |

### F.3 Diseño

- `dashboard_service`: `_weekly_closings(agent_ids, start, end) -> {(agent_id, kind, week_start): n}`
  por `closed_on`; `trend_dataset(agents, period, now)` devuelve el JSON descrito con
  las cinco métricas (`hojas_visita`, `contactos`, `cierres`, `captaciones`, `bajadas`)
  y etiquetas `KPI_LABELS`. `team_trend` / `agent_trend` se sustituyen o quedan como
  caso particular.
- Macro `trend_chart.html`: dos `select` (`ui.select`) encima del gráfico, `data-trend`
  con el JSON, leyenda generada por JS. Colores `CATEGORICAL` del skill (dataviz: una
  métrica → un color por comercial; «Todo» → un color por métrica).
- `dashboard.js`: `mountTrend` lee el dataset, construye el `Chart` según selección,
  `update()` al cambiar; sin recrear el canvas; mantiene accesibilidad (`aria-label`
  con resumen de la serie mostrada).
- Tests `tests/test_dashboard_service.py`: `trend_dataset` devuelve 12 semanas, las
  cinco métricas, suma «Todos» = suma de agentes; cierres por `closed_on` en la semana
  comercial correcta. Captura móvil a 375 px con los selectores apilados.

---

## Estado

(Se rellena al ejecutar cada bloque.)

### A

**2026-12-09 — implementado** (sin commitear, sin migración).

Hecho:

- `backend/app/core/business_week.py` (nuevo, puro): `week_start_containing`,
  `week_start_for_date`, `shift_week` (suma días en hora de Madrid), `week_end` /
  `week_bounds` (fin = inicio de la siguiente − 1 s: 167/169 h en el cambio de hora),
  `is_legacy_week_start`, `day_bounds`, `start_param`, `week_label`,
  `week_short_label`, `week_range_text`.
- `backend/app/core/config.py`: `WEEK_START_WEEKDAY=4`, `WEEK_START_HOUR=14` (env).
- `backend/app/services/performance_report_service.py`: `current_week_start`,
  `week_bounds`, `normalize_start`, `shift_period`, `period_label` delegan en
  `business_week`; nuevo `parse_period_start` para la fecha de la URL;
  `Period.start_str/prev_str/next_str` escriben el viernes en Madrid;
  `_scoped_indicator_query` usa `day_bounds` con `closed_on`;
  `refresh_manual_snapshot` busca la semana comercial del día y la semana
  antigua (lunes) por si el snapshot es anterior al cambio; la regla del
  indicador (lupa) dice el tramo con horas o, en los registros manuales, los
  días de viernes a jueves. APIs públicas con los mismos nombres.
- `backend/app/services/dashboard_service.py`: `trend_weeks` con inicios
  comerciales (retrocede en Madrid), `_weekly_contacts` / `_weekly_visits` sin
  `date_trunc`: traen `(agente, created_at)` y agrupan en Python;
  `week_label` = «4 dic» del viernes en Madrid.
- `backend/app/jobs/scheduler.py`: `weekly_freeze_cron()` → viernes 14:01
  `timezone="Europe/Madrid"` (lee la config).
- Plantillas: Resultados comerciales cambia el `<input type="week">` (ISO, lunes)
  por `<input type="date">` con el viernes de inicio y una línea «Semana
  comercial: de viernes 14:00 a viernes 14:00 (hora de Madrid)…»; Inicio
  (agente y admin) añade la regla a las notas de la semana y de las tendencias.
  Sin clases Tailwind nuevas; linter igual que antes; 375 px sin desbordamiento.
- Tests: `tests/test_business_week.py` (nuevo, 23) y actualizados
  `test_performance_service.py`, `test_dashboard_service.py` (+ tendencia en el
  límite del viernes y captación del viernes/jueves), `test_scheduler.py`
  (cron, freeze en verano/invierno/cambio de hora; `test_freeze_semanal_real_por_empresa`,
  que ya fallaba por las captaciones manuales, ahora usa `closings`),
  `test_manual_results.py` (+ refresco de snapshot de semana comercial; el
  existente queda como cobertura de semana antigua). Suite: 1716 pasados,
  5 fallos, todos previos.

Decisiones de implementación no obvias:

- **Fechas sin hora (`closings.closed_on`)**: el día D cuenta en la semana de
  `week_start_for_date(D)`; un viernes cuenta en la semana que **empieza** ese
  viernes a las 14:00 (de viernes a jueves, sin solapes). Una captación con fecha
  del viernes por la mañana sale, por tanto, en la semana nueva.
- **Fin de semana** = inicio de la siguiente − 1 s (no `inicio + 7 d − 1 s` en UTC),
  para que dos semanas seguidas nunca dejen hueco ni se solapen en el cambio de hora.
- **Inicio antiguo**: solo si es lunes 00:00:00 exacto y no es a la vez un inicio
  comercial. `normalize_start`, `week_bounds`, `shift_week` y la etiqueta lo
  respetan. La URL ya no puede abrir una semana antigua: cualquier fecha abre la
  semana comercial que la contiene (sin snapshot → se calcula en vivo).
- El selector de semana pasa a ser de **día** (`type="date"`): con `type="week"`
  (ISO, lunes) ida y vuelta no cuadraba con semanas que empiezan el viernes.

Fuera / riesgos:

- Los snapshots y objetivos semanales antiguos (lunes) siguen en la base pero no
  se alcanzan navegando: las semanas pasadas anteriores al despliegue se ven en
  vivo con el tramo nuevo. Los objetivos semanales puestos para la semana del
  lunes en curso no se aplican a la semana comercial en curso: hay que volver a
  ponerlos (son por semana concreta).
- El encabezado de la columna «Semana» de la tabla de tendencias sigue diciendo
  «Semana» (la fila es el viernes de inicio).

Despliegue: el job `freeze_weekly_reports` pasa de lunes 00:01 a **viernes 14:01
hora de Madrid**. El primer viernes tras desplegar congela la semana comercial
que acaba de terminar (aunque empezara antes del despliegue). No hay migración.
Opcional en `.env`: `WEEK_START_WEEKDAY`, `WEEK_START_HOUR`.

### B

**2026-12-09 — implementado** (sin commitear). Migración nueva `x0y1z2a3b4c5`
(`down_revision = w9x0y1z2a3b4`), aplicada en local por SQL.

Hecho:

- Modelo `backend/app/models/buyer_finance.py` (`BuyerFinance`, tabla
  `buyer_finances`, FK `buyers.id` ON DELETE CASCADE y única), relación
  `Buyer.finance` (uselist=False, `passive_deletes`), registrado en `app/db/base.py`.
  Migración `backend/alembic/versions/x0y1z2a3b4c5_buyer_finances.py`.
- Constantes en `core/constants.py`: `ContractType` (indefinido / temporal / en_paro),
  `FinancingStatus` (en_estudio / no_ha_comenzado) y `LoansPreference` (select
  «Sin indicar / No tiene / Sí tiene» → `has_loans` None / False / True); globales
  de plantilla en `web/template_env.py` y filtro `finance_summary`.
- Servicio `backend/app/services/buyer_finance_service.py`: `values_from_form`
  (None si todo vacío), `store`, `store_from_form`, `has_data`, `summary`,
  `EXPORT_COLUMNS` / `export_values`.
- Formulario: macro `search_profile_fields` con parámetro `finance` y bloque
  `<details data-finance>` «Situación económica · opcional» tras «Imprescindibles»
  (abierto si hay datos, con «· N datos»), campos `fin_*` con ids prefijados (en
  la alerta conviven `sp` y `fu`). Pasan `finance` los tres usos:
  `alerts/_search_steps.html` (paso Perfil), modal de seguimiento de
  `alerts/detail.html` («Contactado») y `buyers/detail.html` (con alerta abierta).
  JS en `static/js/search-profile.js`: contrato del otro comprador visible con
  nombre (o valor guardado), detalle de préstamos visible con «Sí tiene» (o texto
  guardado; «No tiene» lo oculta).
- Guardado en el mismo POST: `POST /alerts/{id}/search-profile`, seguimiento
  «Contactado» (`add_follow_up`) y la ruta antigua `POST /buyers/{id}/search-criteria`.
- Vistas: include `components/buyer_finance_summary.html` (`dl` compacta, solo con
  datos) en la tarjeta «Información del Interesado» de la alerta y en la cabecera
  de la ficha del comprador (se ve en todas las pestañas).
- Excel (`buyer_export_service.py`): diez columnas al final, tras «Notas»
  («Otro comprador» … «Notas económicas»), importes como número con `#,##0`;
  `tests/test_buyer_export.py` actualiza la lista de cabeceras.
- Tests `backend/tests/test_buyer_finance.py` (20): limpieza del formulario,
  resumen, guardar desde el perfil y leer en ficha y alerta, vacío no crea fila,
  actualizar y vaciar, formulario sin bloque no toca nada, «Contactado», otra
  etapa no guarda, perfil opcional vacío guarda solo lo económico, ruta antigua,
  ids de los dos formularios, cruce sin cambios (y `buyer_matching` no menciona la
  tabla), Excel con y sin datos, migración encadenada. Suite: 1737 pasados,
  4 fallos, todos previos (`test_agente_no_puede_elegir_agente`,
  `test_check_automatic_reports_con_propiedad_activa` y dos de
  `test_property_review_service`). Linter de UI igual (170 avisos). 375 px sin
  desbordamiento en `/alerts/27343`, su paso Perfil y `/buyers/5577`. Sin clases
  Tailwind nuevas (no hace falta recompilar el CSS).

Decisiones de implementación no obvias:

- **Marcador `fin_form`**: el bloque lleva un oculto `fin_form=1`; sin él no se
  toca la situación económica. Así un formulario que no pinte el bloque, o el
  fieldset del modal desactivado (cualquier etapa que no sea «Contactado»), no
  vacía datos guardados.
- **Vaciar**: todo vacío con fila existente vacía los campos y **conserva la fila**
  (con su `created_at`); sin fila no se crea. Las vistas miran `has_data`.
- **Normalización**: importes enteros ≥ 0 (decimales se redondean; negativos o
  absurdos se descartan); «No tiene» borra el detalle; sin nombre del otro
  comprador se descarta su contrato; el teléfono del otro comprador se guarda en el
  formato canónico si es utilizable (`storage_phone`) y si no, tal cual; se muestra
  con `phone_display`.
- **Perfil opcional sin datos** (alerta sin operación): antes respondía «No se ha
  guardado nada»; si llega solo la parte económica, ahora se guarda sola, sin
  seguimiento, con el aviso «Situación económica de X guardada; el perfil sigue
  vacío».
- No va en la nota del seguimiento «Contactado» / «Perfil guardado» (el
  historial no cambia) ni cuenta como dato del perfil para los mínimos (ni en el
  servidor ni en el JS).
- Si el envío del perfil falla por mínimos, no se guarda nada (tampoco lo
  económico), igual que el resto del formulario.

Fuera / riesgos:

- **Alquiler**: el formulario del perfil no se pinta en alertas de Alquiler
  (`profile_applies`), así que en un comprador solo de alquiler no se puede
  rellenar la situación económica. El resumen sí se ve si ya tiene datos.
- La ficha del comprador sin alerta abierta es de consulta: muestra el resumen,
  pero se edita desde la alerta.
- Sin historial de cambios de la situación económica (solo `updated_at`).
- En el listado de compradores no sale (decisión 4).
- Datos de prueba: el comprador de la alerta demo 27343 (Alberto Jiménez, id 5577)
  quedó con una situación económica de ejemplo en local.

Despliegue: migración nueva `x0y1z2a3b4c5` (crea `buyer_finances`; sin cambios
en tablas existentes). En producción, si sigue pendiente el `alembic merge` con la
rama de captaciones (dos cabezas / dos filas en `alembic_version`), hacerlo antes
o aplicar esta migración desde `w9x0y1z2a3b4`. Sin variables de entorno nuevas ni
CSS que recompilar.

### C

**2026-12-09 — implementado** (sin commitear, sin migración).

Hecho:

- `backend/app/core/config.py`: interruptor `PROPERTY_NEW_NOTIFY_ENABLED` (true por
  defecto, env). Depende también de `PROPERTY_REVIEW_ENABLED` (sin registro no hay aviso).
- `backend/app/services/notification_service.py`: `NotificationKind.PROPERTY_NEW =
  "property_new"`, en `PROPERTY_KINDS` (cuadro «Propiedades nuevas» del Inicio), estilo
  `("home", "violet")` (el icono ya existía en `icons.html` y en `notifications.js`).
  Helper `active_agent_users(db) -> [(usuario, [ids de empresa])]`: usuarios activos con
  rol `agent` y las empresas activas que ven en la app (`get_allowed_companies`, las
  mismas que usan la campana y el Inicio), con la principal primero.
- `backend/app/services/property_review_service.py`: `notify_pending`, tras el aviso al
  captador de cada revisión, llama a `notify_new_property_to_all(db, prop, now, actor)`
  dentro de un `begin_nested()` con `try/except` y log (un fallo de uno no tumba el otro;
  `notified_at` se marca igual). Nuevos `new_property_url`, `notify_new_property_to_all`,
  `new_property_notice_counts` y la constante `NEW_ENTITY = "property"`. Título
  «Inmueble nuevo en {empresa de la propiedad} · {título}», cuerpo `property_summary`,
  entidad `("property", id)`; se agrupa por (empresa del aviso, URL) y se llama a
  `notify` una vez por grupo. Excluye a los usuarios del captador
  (`users_for_agent`), admins y bajas; solo propiedades activas (las históricas y no
  activas son `skipped` y no pasan por aquí).
- Seguimiento `/properties/seguimiento-nuevas`: `property_review_audit_service` añade
  `new_notified` / `new_read` a cada fila y, en el detalle, `new_notifications` con la
  lista. Listado: «Avisados: N agentes» (y leídos) al principio de la columna «Avisos»;
  detalle: «Avisados (inmueble nuevo)» en «Revisión y avisos» y bloque «Avisos de
  inmueble nuevo a los agentes» con usuario, empresa del aviso y leído/sin leer.
- Inicio del agente: el texto del cuadro «Propiedades nuevas» menciona los inmuebles
  que acaban de entrar. Sin clases Tailwind nuevas; linter igual (170 avisos).
- Nota en `PLAN_REVISION_PROPIEDADES_NUEVAS.md` remitiendo aquí.
- Tests: `backend/tests/test_property_new_notice.py` (nuevo, 9): destinatarios
  (activos, rol agente, principal primero), avisa a MOYZA y MOES salvo captadora, admin
  y baja, empresa y URL por destinatario, sin duplicados en una segunda pasada, agente
  de las dos empresas lo recibe en la de la propiedad, el de MOES lo ve en `recent` y
  fuera de «Novedades», histórica y no activa no avisan, interruptor apagado (el
  captador sí), fallo del aviso masivo sin romper el del captador, captador sin usuario,
  recuento para el seguimiento. `test_property_review_audit.py`: «Avisados» en fila,
  detalle y HTML. `test_property_review_routes.py`: el cuadro del Inicio de Bea (no
  captadora) ahora sale con el «Inmueble nuevo»; sin avisos sigue sin salir.
  `test_property_review_service.py`: el fixture pasa a `skipped` (dentro de la
  transacción) las revisiones abiertas que ya hubiera; así dejan de fallar
  `test_recordatorio_a_las_48h_habiles_y_solo_uno` y
  `test_pending_for_agent_y_counts_for_admin_por_empresa` con la revisión pendiente de
  demo. Suite: 1748 pasados, 2 fallos previos (`test_agente_no_puede_elegir_agente`,
  `test_check_automatic_reports_con_propiedad_activa`).

Decisiones de implementación no obvias:

- **Empresa del aviso**: la de la propiedad si el destinatario la ve; si no, su empresa
  principal (`primary_company_id` o la primera activa). Con dos empresas, quien ve las
  dos siempre lo recibe en la de la propiedad, así el distintivo de empresa que añade
  `serialize` en la vista unificada coincide con la del inmueble; el agente de una sola
  empresa no tiene distintivo y el título dice la empresa. No hizo falta tocar `serialize`.
- **Enlace**: la ficha (`/properties/{id}`) solo se abre en las empresas del usuario.
  Para quien no ve la empresa de la propiedad, el aviso lleva a la pestaña de solo
  lectura «Propiedades de {empresa}» con la referencia (o el título si no tiene) en el
  buscador: `/properties?tab=other_company&company_id=…&search=…`.
- **Rol**: solo `Role.name = "agent"` (los usuarios `admin` nunca); baja = `User.is_active`
  falso. Un usuario agente sin ficha de agente también lo recibe.
- `notify_pending` sigue devolviendo solo los avisos de revisión (contrato del job y
  de los tests); el número de «Inmueble nuevo» va al log («avisados N agentes»).
- Dedupe: `notify` ya no repite en 24 h por usuario + empresa + kind + entidad; y la
  pasada solo corre una vez por revisión (`notified_at`).

Fuera / riesgos:

- Chip «Inmueble nuevo» y resaltado: bloque D (el kind ya está en `PROPERTY_KINDS`).
- El cuadro «Propiedades nuevas» enseña `NEWS_LIMIT` avisos (no leídos primero): con
  muchos inmuebles nuevos sin leer, un aviso de revisión antiguo puede quedar fuera del
  cuadro (sigue en la campana, en `/notifications`, en la ventana al entrar y en el bloque
  de revisiones pendientes del Inicio). D puede priorizar los de revisión si hace falta.
- Sin aviso por email ni WhatsApp; sin filtro por ciudad ni empresa (decisión 2).
- El admin no recibe el aviso (no es agente); lo ve en el seguimiento.
- Datos de prueba en local: propiedad **65697** `DEMO-MOY-NEW-07` (MOYZA, captadora
  Marta 38993, revisión pendiente) con 9 avisos `property_new` sin leer (los agentes de
  MOES apuntan a la pestaña «Propiedades de MOYZA»).

Despliegue: sin migración ni CSS. Variable opcional `PROPERTY_NEW_NOTIFY_ENABLED`
(true por defecto). Volumen esperado: un aviso por propiedad nueva no histórica y por
agente activo (hoy ~10 agentes en local, menos el captador), solo en la pasada del job
`register_property_reviews` (cada `PROPERTY_REVIEW_POLL_MINUTES`) o en el alta del admin.
Las propiedades ya registradas antes del despliegue no se avisan (ya tienen `notified_at`).

### D

**2026-12-09 — implementado** (sin commitear, sin migración).

Hecho:

- `backend/app/services/notification_service.py`: `NotificationKind.REVIEW_KINDS`
  (`property_review_pending`, `property_review_fixed`) y `LABELS` (chip por kind, solo
  `PROPERTY_KINDS`: «Revisar ficha», «Compradores», «Inmueble nuevo»), con
  `NotificationKind.emphasis(kind)` / `label(kind)`. `serialize` añade `emphasis`
  (`"review"` o None) y `label` (texto o None). `recent` acepta `priority_kinds`: entre las
  no leídas, esos tipos van primero; las leídas siguen por fecha.
- `backend/app/web/routes/dashboard.py`: el cuadro «Propiedades nuevas» pide `recent` con
  `priority_kinds=REVIEW_KINDS`. «Novedades», la campana y `/notifications` mantienen su orden.
- `dashboard/components/notification_item.html` (Inicio y `/notifications`): revisión →
  `border-l-4 border-violet-400 bg-violet-100 hover:bg-violet-200` (leída o no) y punto
  `bg-violet-600` sin leer; icono tono `review` y chip «Revisar ficha» en blanco con
  anillo violeta para que no se fundan con el fondo; chip `ui.badge(n.label, "gray")`
  en el resto. El resto de avisos no cambia. (Ajuste 2026-12-10: el usuario pidió la
  fila entera con un fondo violeta más visible; al principio era `bg-violet-50`.)
- Ajuste 2026-12-10, listado de propiedades (`properties/table.html`, pestaña de la
  empresa): la fila entera va en `bg-violet-100 hover:bg-violet-200` cuando la ficha
  está `pending` o `fixed` y la propiedad activa (las mismas que llevan badge violeta).
  «Con observaciones» mantiene solo su badge ámbar. La pestaña de la otra empresa no
  muestra la revisión y no cambia. No satura: solo las pendientes llevan fondo.
- `static/js/notifications.js` (campana): mismas clases y chip (`labelChip`, `rowClass`),
  con los campos que ya devuelve `/api/notifications/recent` vía `serialize`.
- Skill: `tokens.md` («violeta de fondo en una fila = ficha por revisar», y la fila de
  `violet` menciona el inmueble nuevo) y `components.md` (nota de la lista de
  notificaciones bajo «Tabla»; no había apartado propio).
- CSS recompilado en local (clases nuevas: `border-violet-400`, `bg-violet-600`,
  `hover:bg-violet-100`, `sm:pl-5`…).
- Tests: `tests/test_notification_service.py` (+10: `emphasis`/`label` por kind,
  `LABELS` = `PROPERTY_KINDS`, prioridad de `recent` con y sin `priority_kinds` y con
  límite corto); `tests/test_property_review_routes.py` (+3: el Inicio pinta violeta,
  borde y punto violeta solo en la revisión, chips de los tres tipos, «Novedades» igual;
  con más «Inmueble nuevo» sin leer que `NEWS_LIMIT` la revisión sale la primera; el JSON
  de la campana trae `emphasis`/`label`). Suite: 1761 pasados, 2 fallos previos
  (`test_agente_no_puede_elegir_agente`, `test_check_automatic_reports_con_propiedad_activa`).
  Linter de UI igual (170).
  375 px sin desbordamiento en el Inicio de Marta (revisión, inmueble nuevo y
  compradores), campana abierta y `/notifications`.

Decisiones de implementación no obvias:

- **Violeta también leído**: el fondo y el borde marcan el tipo (ficha por revisar), no el
  estado; leído/no leído se distingue por la negrita y el punto, como en el resto.
- **Chips no violetas en compradores e inmueble nuevo**: gris neutro. El icono ya es
  violeta (propiedades nuevas); si el chip también lo fuera, «Revisar ficha» dejaría de
  destacar. Anotado en `tokens.md`.
- **Alineación**: la fila resaltada usa `pl-3 sm:pl-5` (4 px menos) para que el borde
  no desplace el icono respecto a las demás filas. En la campana, chip de `text-xs`
  `px-2` y `whitespace-nowrap` (salta de línea entero si no cabe).
- **Prioridad solo en el cuadro**: se hace en SQL (`CASE` sobre no leída + kind) en
  `recent`, no en Python, para que el `LIMIT` ya la respete. La campana enseña las 8
  últimas sin prioridad (no se pidió y su orden es el mismo que `/notifications`).

Fuera / riesgos:

- El Inicio del admin no pinta listas de notificaciones (el admin no tiene campana ni
  «Novedades», ni recibe estos kinds): no cambia. Si las ve en `/notifications`, el
  macro es el mismo.
- La campana no prioriza la revisión: con 8 o más avisos sin leer más recientes, la
  revisión puede quedar fuera del desplegable (sigue en el cuadro del Inicio, la ventana
  al entrar y `/notifications`).
- **Fuga de datos de tests (previa, desde §C)**: `tests/test_company_isolation.py` y
  `tests/test_alert_duplicates.py` confirman en la base real; tras §C, cada pasada de la
  suite deja avisos «Inmueble nuevo en MOES PREMIUM · PYTEST-MOES PROP / PYTEST-DUP PROP»
  sin leer a los ~10 agentes de local (y ya antes `alert_assigned` a Javier). No se tocó;
  conviene limpiar en esos tests o borrar en local
  `DELETE FROM notifications WHERE title LIKE '%PYTEST-%'`.

Despliegue: sin migración ni variables. Clases Tailwind nuevas: el CSS
(`backend/app/static/css/tailwind.css`, ignorado en git) lo compila la etapa `css` del
`backend/Dockerfile` al construir la imagen, así que basta el despliegue habitual
(reconstruir la imagen). En local: `bash backend/scripts/build_css.sh` + reinicio.

### E

**2026-12-09 — implementado** (sin commitear, sin migración: no cambia el esquema).

Hecho:

- `backend/app/core/constants.py`: `VisitStatus` (`DRAFT`, `PREVIEW`, `SIGNED`, `COMPLETED`,
  `UNSIGNED`, `COUNTED`, `LOCKED = COUNTED`, `LABELS`, badge «Borrador» ámbar, filtro
  `todas|borrador|firmada` con `normalize_filter`). Global de plantilla en `web/template_env.py`.
  `visit_agents.LOCKED_VISIT_STATUSES`, `UNSIGNED_VISIT_STATUSES` de `routes/visits.py`,
  `VISIT_STATUS_LABELS` de Resultados comerciales, el `default` del modelo y todos los literales
  `'draft'`, `'signed'`… de `app/` (rutas web, API, `dashboard_service`,
  `visit_audit_service`) usan la constante. `PropertyVisit.is_unsigned`.
- Alta (`routes/visits.py`): los dos botones llevan `name="action"`; `wants_draft(form)` →
  `_save_new_visit(..., stay_draft=True)`: queda en `draft`, evento `draft_saved`, vuelve a
  `/visits` con «Hoja guardada como borrador». Igual en la externa. `_save_new_visit` ya no
  avisa; el alta antigua (`generate_sheet` falso → `completed`) avisa al completar.
- Aviso al firmar: `notify_visit_created` → `notify_visit_signed` (mismos textos) y
  `notify_visit_signed_once` (evento de auditoría `signed_notified`; si existe no se repite). Lo
  llama `_after_signature` en `POST /api/v1/visits/{id}/save-signature` tras pasar a `signed`,
  que además recalcula los snapshots congelados que contienen el `created_at` de la visita.
- Métricas: `company_scope.counted_visits_filter()` en `PerformanceReportService._visits_query`
  (contador, objetivos, Resultados comerciales, lupa, snapshots nuevos y
  `refresh_visits_snapshot`), `DashboardService._visit_counts`, `_weekly_visits`,
  `_company_visit_count` (KPI de equipo), «propiedades sin visitas recientes» del agente y el
  feed del Inicio (`activity_feed`). Nota en `PLAN_HOJAS_VISITA_POR_AGENTE.md`.
- Listado `/visits` (también la vista unificada, misma ruta): parámetro `estado`, select
  «Estado» (`ui.select`, se envía al cambiar; `noscript` con «Filtrar»), las pestañas
  Todas/Externas conservan el estado y cuentan dentro de él; badge «Borrador» (`ui.badge`
  ámbar con punto) bajo la fecha; acción «Continuar» (ámbar suave, a `/visits/preview/{id}`)
  en lugar de «Generar PDF» en los borradores; estado vacío propio del filtro. KPI
  «Borradores» (`ui.kpi_card` ámbar, enlaza al filtro) solo para el agente con alguna hoja
  propia sin firmar. Historial de visitas de la ficha de la propiedad: mismo badge y
  «Continuar».
- Formulario de alta (`properties/visit_form.html`): «Guardar y firmar» (primario) y
  «Guardar y firmar después» (secundario) con una línea de ayuda; el primario va primero en el
  HTML (lo envía la tecla Intro) y `sm:flex-row-reverse` lo deja a la derecha.
- Edición de un borrador (`visits/edit_form.html`, es la página propia de la visita): banner
  ámbar «Sin firmar: el cliente aún no ha firmado» con «Continuar y firmar»; el primario dice
  «Guardar y firmar» (va a la vista previa, como antes) y hay «Guardar y firmar después»
  (guarda y vuelve al listado sin pasar por la vista previa).
- Tests: `backend/tests/test_visit_drafts.py` (nuevo, 16): constantes, formulario con los dos
  botones, alta en borrador sin avisos y con `draft_saved`, «Guardar y firmar» sin avisar,
  externa en borrador, alta antigua avisa al completar, firmar avisa una vez (captador y
  acompañante, mismos textos), firmar un borrador de un mes congelado recalcula el snapshot,
  listado con badge/Continuar/filtro/KPI, KPI solo con borradores propios, vacío del filtro,
  editar borrador (agentes y `action=draft`), firmada ignora `action=draft`, banner «Sin
  firmar», contadores semanales/período/equipo/lupa solo firmadas, feed sin borradores.
  Adaptados: `test_notification_service.py` y `test_visit_external_services.py` (renombre),
  `test_visit_company.py`, `test_visit_external.py` y `test_visits_cross_company.py`
  (monkeypatch de `notify_visit_signed_once`; el alta cruzada ya no avisa al crear; las pruebas
  de métricas, lupa y feed usan la visita firmada; editar el acompañante de un borrador deja
  0 y el recálculo con la hoja firmada se prueba con el admin cambiando el acompañante),
  `test_visit_agents.py` (la visita en propiedad ajena cuenta 0 en borrador y 1/1/0 firmada).
  Suite: **1777 pasados**, 2 fallos previos (`test_agente_no_puede_elegir_agente`,
  `test_check_automatic_reports_con_propiedad_activa`), 7 omitidos; antes 1761 / mismos 2.
  Linter de UI: 170 → 169 avisos (el botón del alta deja de ser `bg-black`). CSS recompilado
  (`sm:flex-row-reverse`, `sm:w-52`, `sm:justify-start`…). 375 px sin desbordamiento en
  `/visits?estado=borrador` (la tabla scrollea dentro de su contenedor), `/visits/new/47279` y
  `/visits/edit/22117`.

Decisiones de implementación no obvias:

- **`preview` es borrador** a todos los efectos (badge, filtro, KPI, métricas): solo
  `signed`/`completed` cuentan.
- **Una vez**: no hay columna; el evento de auditoría `signed_notified` lo marca (se comprueba
  antes de avisar). Además `notify` ya no repite en 24 h un aviso sin leer.
- **Firmar recalcula snapshots** (nuevo disparador de D5): un borrador de una semana ya
  congelada empieza a contar al firmarse por su `created_at`.
- **KPI «Borradores»**: solo las hojas sin firmar en las que el agente participa (principal o
  acompañante) y de sus empresas; los borradores de otros a sus propiedades se ven en el
  listado y el filtro, pero no cuentan en su KPI. El admin no tiene KPI (el filtro le basta).
- **Editar un borrador** no cambia el estado: «Guardar y firmar» redirige a la vista previa,
  que lo pasa de `draft` a `preview` (como siempre); «Guardar y firmar después» lo deja como
  esté. `visit_agents_locked` y la edición del acompañante por el admin no cambian.
- **Mismos obligatorios** en los dos botones (nombre, teléfono, honorarios, observaciones): el
  servidor los exige igual y, si fallan en el alta del inventario, se pierde lo escrito.
- **Generar PDF de un borrador**: el listado y la ficha de la propiedad ya no lo ofrecen
  (sería un PDF sin firma); la ruta `POST /visits/{id}/generate-pdf` sigue igual.
- **Feed del Inicio sin borradores** y «propiedades sin visitas recientes» solo con firmadas,
  por coherencia con «no avisa a nadie / no cuenta». La «última actividad» del agente (Sin
  actividad, admin) sí cuenta un borrador: registrarlo es actividad.
- No hay página de detalle de visita: el aviso «Sin firmar» va en la de edición
  (`/visits/edit/{id}`), que es la página propia de la visita.

Fuera / riesgos:

- Sin recordatorio de borradores olvidados (decisión 6).
- La ficha de la propiedad sigue contando todas sus visitas en «N visita(s)» / «formulario de
  visita» y en el resumen de feedback (no es una métrica de agente).
- La vista previa no tiene un botón «Firmar después»: se sale con el menú o «← Volver a editar
  datos» → «Guardar y firmar después».
- Los snapshots ya congelados que contaron borradores no se recalculan en bloque (ver nota en
  `PLAN_HOJAS_VISITA_POR_AGENTE.md`); se corrigen al recalcularse por otra causa o con la lupa.
- Datos de prueba en local: visita **22117** «DEMO Borrador» de Lucía (MOYZA) a la propiedad
  47279 (captadora Marta), en `draft`, sin avisos (eventos `draft_created` y `draft_saved`).

Despliegue: **sin migración** ni variables. CSS con clases nuevas: lo compila la etapa `css`
del `backend/Dockerfile` (en local, `bash backend/scripts/build_css.sh` + reinicio). Decisión
del usuario: **las visitas que hoy están en `draft` o `preview` dejan de contar** en
contadores, objetivos, tendencias y Resultados comerciales desde el despliegue (los snapshots
ya congelados no cambian hasta que se recalculen). Para que el admin vea cuántas hay por
agente antes de desplegar:

```sql
SELECT c.name AS empresa, a.name AS agente, v.visit_status, count(*) AS visitas,
       min(v.created_at) AS mas_antigua, max(v.created_at) AS mas_reciente
FROM property_visits v
LEFT JOIN agents a ON a.id = v.agent_id
LEFT JOIN companies c ON c.id = v.company_id
WHERE v.visit_status IN ('draft', 'preview')
GROUP BY c.name, a.name, v.visit_status
ORDER BY visitas DESC;
```

(cada visita sale una vez, por su agente principal; el acompañante también deja de sumarla).

Limpieza de tests (fuga anotada en §D): `tests/test_company_isolation.py` tiene
`_delete_property_notices(db, tag)` y lo usan sus datos de MOES y `tests/test_alert_duplicates.py`:
antes de borrar las propiedades `PYTEST-MOES` / `PYTEST-DUP` borra sus `PropertyReview` y los
avisos de la entidad `property` de esas propiedades y cualquier aviso cuyo título lleve el
tag. En local se borraron una vez los restos (`DELETE FROM notifications WHERE title LIKE
'%PYTEST-%'`: 458 filas). Tras la suite completa ya no queda ningún «Inmueble nuevo … PYTEST-»;
siguen saliendo 4 `alert_assigned` «Te han asignado un comprador: PYTEST-OPERACION VENTA /
PYTEST-TELEFONO …» de `tests/test_buyer_business_type.py` y `tests/test_buyer_phone_routes.py` (no
tocados).

### F

**2026-12-09 — implementado** (sin commitear, sin migración).

Hecho:

- `backend/app/services/dashboard_service.py`: `trend_dataset(agents, period, now)` sustituye a
  `agent_trend` / `team_trend` (eliminados, igual que `Trend` / `TrendSeries`, que solo usaban
  ellos). Devuelve `weeks` («4 dic»), `week_ranges` (tramo completo para el tooltip), `metrics`
  ([{key, label, color}] en el orden del selector, etiquetas `KPI_LABELS`), `agents` ([{id, name}]),
  `series[métrica][agent_id]` (12 enteros), `totals[métrica]` (suma de los comerciales semana a
  semana = «Todos»), `palette` / `others_color` / `named_agents` (5) e `is_empty`. Constantes
  `TREND_METRICS` (`hojas_visita`, `contactos`, `cierres`, `captaciones_crm`, `bajadas`),
  `TREND_COLORS` (los cinco primeros de `CATEGORICAL`), `TREND_NAMED_AGENTS`,
  `TREND_RESULT_INDICATORS`. Nuevo `_weekly_results`: cierres, captaciones y bajadas por semana
  comercial. `agent_home` → `trend_dataset([agent], week)`; `admin_home` →
  `trend_dataset(company_agents(), week)`.
- `backend/app/core/constants.py`: `DashboardThresholds.TREND_WEEKS = 12` sustituye a
  `AGENT_TREND_WEEKS = 8` y `TEAM_TREND_WEEKS = 12` (el agente pasa a 12 semanas).
- Macro `dashboard/components/trend_chart.html` (nueva firma `trend_chart(id, trend, title,
  description, agent_select=False, empty_title, empty_hint)`): `ui.select` «Métrica» (cinco + «Todo»)
  y, con `agent_select`, «Comercial» («Todos» + cada comercial activo de la empresa activa), en
  `grid grid-cols-1 sm:grid-cols-2` (apilados en móvil); resumen en texto (`aria-live`), canvas con
  `aria-label` que el JS rehace, estado vacío por selección y tabla de respaldo (sin JS: totales de
  las cinco métricas; con JS: las series que se ven, más «Total» en las apiladas). JSON en
  `data-trend` con `| tojson | forceescape`. Sin datos en las 12 semanas (o sin comerciales): solo
  el estado vacío «Sin datos en las últimas 12 semanas», sin selectores.
  `_admin.html` / `_agent.html`: textos de la cabecera nuevos.
- `backend/app/static/js/dashboard.js`: `mountTrend(root)` sobre `[data-trend]`; `buildView`
  (una métrica con «Todos» del admin = barras apiladas, 5 comerciales con más resultados en esa
  métrica con `CATEGORICAL` + «Otros» gris; un comercial o el agente = barras del color de la
  métrica; «Todo» = cinco líneas), `chart.update()` sin recrear el canvas (dataset `type` por serie
  sobre un chart `bar`), leyenda (siempre en apiladas; con una sola serie no hace falta), tooltip con
  el tramo de la semana y «Total» en las apiladas, `localStorage` `moyza.trend.metric` /
  `moyza.trend.agent` (valor que no está en el `select` = se ignora; sin `localStorage` no falla).
  Se quitaron `readJson` y el modo `data-trend-kind`.
- Skill: `references/charts.md`, párrafo de colores del gráfico de tendencia del Inicio.
- Tests (`tests/test_dashboard_service.py`, +6): 12 semanas, cinco métricas con etiquetas y colores,
  «Todos» = suma de comerciales, valores por métrica y comercial, total de la semana en curso = KPI de
  `team_metrics`, vista unificada suma la captación de MOES; cierres por `closed_on` (viernes en la
  semana que empieza ese viernes, jueves en la anterior, fuera de las 12 semanas no cuenta, viernes
  de la primera semana sí); borradores (`draft`, `preview`) no cuentan; sin comerciales / sin datos
  (`is_empty`); interruptor `MANUAL_INDICATORS` (sin la clave, captación = entrada en el CRM, igual
  que el KPI); render de la macro (selectores con `label for`, comercial solo con `agent_select`, JSON
  escapado, estado vacío). Adaptados a `trend_dataset`: los dos de tendencia de este archivo y
  `test_unified_view_dashboard.py` (+ captaciones de las dos empresas = KPI),
  `test_agent_lists_by_company.py`, `test_visits_cross_company.py`, `test_visit_external_services.py`.
  Suite: **1783 pasados**, 2 fallos previos (`test_agente_no_puede_elegir_agente`,
  `test_check_automatic_reports_con_propiedad_activa`), 7 omitidos; antes 1777 / mismos 2. Linter de
  UI igual (169). Sin clases Tailwind nuevas (no hace falta recompilar).
- Navegador (Chromium headless por CDP), admin y Lucía a 1280 y 375 px: cada métrica, «Todo», un
  comercial, selección vacía, recarga con la selección guardada y con valores inválidos; sin
  errores de consola ni excepciones; sin desbordamiento horizontal (la tabla scrollea en su
  contenedor) y selectores apilados a 375 px.

Decisiones de implementación no obvias:

- **El interruptor no apaga métricas**: `MANUAL_INDICATORS` decide de dónde salen captaciones y
  bajadas (registros manuales o CRM), no si existen. Por eso las cinco se ofrecen siempre y
  `_weekly_results` sigue al interruptor (leído en cada llamada): las manuales en **una** consulta a
  `closings` (`kind IN …`) y las automáticas con la consulta del contador
  (`_scoped_indicator_query`, una por empresa del servicio).
- **Empresa**: cierres, captaciones y bajadas, de la empresa del servicio (la activa en el admin;
  todas las del agente en la vista unificada, que suma empresas, como sus KPI). Hojas de visita y
  contactos, por agente de cualquier empresa (como `_visit_counts` / contactos).
- **«Todos» suma participaciones**: una hoja con acompañante cuenta a los dos comerciales (es la
  métrica por agente); por eso la barra del equipo puede superar al KPI «Hojas de visita» de
  actividad del admin, que cuenta visitas de la empresa una vez (`_company_visit_count`). Lo dice la
  cabecera del gráfico. El resto de métricas coinciden con la suma de la tabla del equipo.
- **Fechas sin hora**: `closed_on` se agrupa con `week_start_for_date` y el rango de días sale de
  `business_week.day_bounds` de la primera y la última semana (viernes de la primera al jueves de la
  última), así no entra el viernes siguiente.
- **Siempre en vivo**: las semanas pasadas no leen los snapshots congelados (como la tendencia
  anterior); si un snapshot antiguo se congeló con otra regla (lunes, borradores contados), la
  barra puede no coincidir con lo congelado.
- Etiquetas del selector = `KPI_LABELS` («Hojas de visita», «Bajadas de precio»), las de las
  tarjetas, no «Visitas» / «Bajadas».
- Colores de las barras apiladas por puesto del comercial en la métrica elegida (como antes): un
  comercial puede cambiar de color al cambiar de métrica; en «Todo» y en un comercial, el color es el
  de la métrica.
- La memoria es por navegador (claves fijas): en un equipo compartido, el comercial guardado por
  otro admin que no esté en la lista se ignora y vuelve a «Todos».

Fuera / riesgos:

- Sin periodo seleccionable ni comparación con objetivos en el gráfico (decisión 4: 12 semanas fijas).
- Sin selector de comercial en el agente (decisión 2); el admin no ve en el gráfico a los dados de
  baja ni a comerciales de otra empresa con alertas de esta.
- Datos de prueba en local: cuatro registros `closings` de MOYZA con notas `[DEMO-F] …` (ids
  22042–22045): cierre de Lucía 2026-12-03, captación de Lucía 2026-12-04, captación de Carlos
  2026-12-05 y bajada de Carlos 2026-12-09. Para borrarlos:
  `DELETE FROM closings WHERE notes LIKE '[DEMO-F]%';`

Despliegue: sin migración ni variables. Sin clases Tailwind nuevas (de todos modos el CSS lo compila
la etapa `css` del `backend/Dockerfile`). La constante `TREND_WEEKS` sustituye a las dos anteriores
(nadie más las usaba). El JS cambia: el `static_url` con versión evita la caché del navegador.
