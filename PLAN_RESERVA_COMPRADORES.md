# Plan: Reserva de compradores

Fecha: 2026-12-02. Rama `63-agregar-moes`. Continuación de
`PLAN_COMPRADORES_COMPATIBLES_PROPIEDAD_NUEVA.md` (§6 dejó el gancho) y de
`PLAN_SIN_ACTIVIDAD_AGENTES.md` / `PLAN_RUIDO_CAMPANA.md` (qué cuenta como alerta parada).

## 1. Problema

Un comprador solvente, con perfil de búsqueda claro, al que hoy no se le puede ofrecer nada.
El agente solo tiene dos salidas y las dos son malas:

- Dejar la alerta abierta: entra en «Sin gestionar» (ventana del admin, R1), en «Sin actividad»
  (listado y detalle del admin), en el badge de Compradores y en la cola secuencial del agente.
- Cerrarla como «Sin interés» (o «Sin solvencia», «No apto»): la alerta pasa a `COMPLETED` y sale
  para siempre del cruce con propiedades nuevas. El comprador se pierde.

Se quiere un tercer camino: apartar al comprador sin ruido y que, cuando entre una propiedad nueva
que encaje con su perfil, el agente se entere y lo retome.

## 2. Cómo funciona hoy (mapa del código)

- Estados: `AlertStatus` = PENDING, IN_PROGRESS, COMPLETED, CANCELLED (`core/constants.py`).
  No hay una lista única de «abiertas»: PENDING + IN_PROGRESS está repetida en
  `alert_view.OPEN_ALERT_STATUSES` (cola, listado por defecto, ficha del comprador, reloj R1/R3,
  badge, `_search_link_denied`), `property_match_service.CANDIDATE_STATUSES` (cruce),
  `alert_assignment_service.REASSIGNABLE_STATUSES` (reasignar, cesión, baja de agentes),
  `alert_duplicate_service.OPEN_STATUSES` (duplicados) y en literales sueltos:
  `routes/alerts.py:3633` (`/api/alerts/unread-count`), `dashboard_service.py:568`,
  `alerts/list.html:322, 461`, `alerts/detail.html:328`.
- Cierres: `FollowUpActionType.CLOSING_STAGES` en `add_follow_up` (`routes/alerts.py:3399`):
  nota obligatoria, `status = COMPLETED`, `completed_at`, `safe_resolve_buyer_notifications`.
- Cruce con propiedades nuevas: `property_match_service.match_property` al dar el OK
  (`property_review_service.mark_ok`). `candidate_alerts` es el único sitio que decide qué
  alertas entran (hoy abiertas, agente activo, Venta, perfil completo). Un aviso
  `property_match` por agente y empresa; una fila `property_buyer_matches` por alerta.
- Reloj de atención: `buyer_attention_service.alert_clock` arranca en
  `alert_view.assignment_start` (`assigned_at` o `created_at`) y mira los seguimientos reales
  desde entonces; devuelve None si la alerta no está abierta. La reasignación
  (`alert_assignment_service.assign(is_new=False)`) pone PENDING, `read_at = None`,
  `assigned_at = now` y registra `AlertAssignmentLog` + seguimiento `REASIGNADA`: «para el
  nuevo agente es una alerta nueva» y el reloj empieza de cero (decisión ya tomada).
- Formulario de seguimiento: `alerts/detail.html:556-569` (optgroups `progression_stages()` y
  `closing_stages()`), JS en 618-668 (nota obligatoria al cerrar, perfil con Contactado).
- Lo que el mercado hace (informe 2026-11-30): la demanda se «apaga» sin borrarla y sigue
  cruzando o no según un flag (Reapit inactive, Rex frecuencia Never); el disparador canónico es
  el inmueble nuevo; el agente recibe una bandeja de cruces; nadie caduca la demanda sola, se
  revisa por recordatorio; descartar es permanente.

## 3. Decisiones (usuario, 2026-12-02: «vamos con lo recomendado»)

- **D1 Cómo se reserva.** Nueva etapa **«En reserva»** en el mismo modal de seguimiento, en un
  grupo propio «Reserva (aparta la alerta)». Nota obligatoria (el motivo: «compra en 6 meses»,
  «espera vender la suya», «no hay producto»). Exige perfil completo (sin perfil la reserva no
  sirve para nada) y solo en operaciones con perfil (Venta; en Alquiler no hay cruce, la opción
  no se ofrece). La pueden registrar el agente sobre sus alertas y el admin.
- **D2 Estado propio.** `AlertStatus.RESERVED` («En reserva»). No es abierta ni cerrada:
  - Fuera de todo lo que mira `OPEN_ALERT_STATUSES`: cola y bloqueo, listado por defecto, «Sin
    gestionar», R1/R3, recordatorios por email y campana, badge de Compradores, agenda del
    Inicio, `work_alert` de la ficha, envío de propiedades.
  - Dentro del cruce (`CANDIDATE_STATUSES`), de la reasignación y de la baja de agentes
    (`REASSIGNABLE_STATUSES`) y de la detección de duplicados (`OPEN_STATUSES`).
  - No cuenta como cerrada ni como parada en ningún indicador.
- **D3 Despierta sola.** Cuando una propiedad nueva recibe el OK y encaja, la alerta reservada
  vuelve a la vida como alerta nueva del mismo agente: `PENDING`, sin leer, `assigned_at = now`
  (entra al final de su cola y el reloj «Sin gestionar» empieza de cero, igual que una
  reasignación), nota del sistema «Vuelve de reserva: encaja con «Título» (ref)» y el aviso
  `property_match` de siempre con el texto «Comprador en reserva: encaja con una propiedad
  nueva». No depende de que el agente lea el aviso.
- **D4 Retomar a mano.** Botón «Retomar» en el detalle y en la ficha del comprador (agente de la
  alerta o admin): pasa a `IN_PROGRESS`, `assigned_at = now`, nota del sistema «Retomada por X».
- **D5 Revisión periódica, no caducidad.** Una reserva que lleve `BUYER_RESERVE_REVIEW_DAYS`
  (60) días sin ningún cruce recibe UN aviso al agente «¿Sigue buscando?», que se repite cada 60
  días si no se hace nada. En el detalle: «Seguir en reserva» (reinicia el plazo, registra un
  seguimiento «En reserva» con nota «Sigue buscando») o cerrar con los cierres de siempre. El
  admin ve «N en reserva por revisar» en «Requiere atención».
- **D6 Avisar del stock antes de reservar.** Al elegir «En reserva» en el modal, si hoy hay
  propiedades compatibles con el perfil (sugerencias de la Propuesta, dos empresas), se avisa:
  «Hoy hay N propiedades compatibles: revísalas en Propuesta antes de reservar». No bloquea.
- **D7 Reasignar conserva la reserva.** Si el admin reasigna (o da de baja al agente), la alerta
  sigue `RESERVED` para el nuevo agente: no le llena la cola y sigue cruzando. La cesión entre
  agentes no aplica a reservas (su plazo es para alertas abiertas).
- **D8 Pantallas mínimas.** Tarjeta «En reserva» y casilla de estado en `/alerts`; distintivo
  propio (morado, `purple`: se añade a tokens.md como «en reserva») en listado, detalle, ficha,
  compatibles y resultados; columna «En reserva» en Resultados comerciales › Compradores;
  etiqueta en el Excel de compradores y en el CSV de contactos. Sin pestaña nueva ni bloque
  nuevo en el Inicio del agente (la reserva es silencio).
- **D9 Fuera de alcance ahora.** Bajada de precio como segundo disparador (hay
  `property_price_history`; se decidirá tras ver el flujo básico), envío automático al
  comprador (descartado en el plan 2), varios perfiles por comprador, umbrales de coincidencia.

## 4. Diseño

### 4.1 Modelo y migración

- `property_alerts.reserved_at` (DateTime, NULL): cuándo entró en reserva (la última vez).
  Se pone al reservar o al «Seguir en reserva»; se vacía al despertar, retomar o cerrar.
- `property_alerts.reserve_reminded_at` (DateTime, NULL): último aviso «¿Sigue buscando?».
- Migración `alembic/versions/w9x0y1z2a3b4_alert_reserved.py`, `down_revision =
  'v8w9x0y1z2a3'` (cabeza actual, `alembic heads`). Solo añade las dos columnas; `status` es un
  String sin CHECK, el valor nuevo no necesita cambio de esquema. Downgrade: las alertas
  `RESERVED` pasan a `IN_PROGRESS` y se quitan las columnas. Producción necesita el `alembic
  merge` con la rama de Captaciones (ya anotado en `MULTIEMPRESA_MOYZA_MOES.md`).
- Config: `BUYER_RESERVE_REVIEW_DAYS` (60) y `BUYER_RESERVE_ENABLED` (true) en `core/config.py`.

### 4.2 Constantes (`core/constants.py`)

- `AlertStatus.RESERVED = "RESERVED"`; `values()` lo incluye (filtros del listado).
- `FollowUpActionType.EN_RESERVA = "EN_RESERVA"` (etiqueta «En reserva», `STAGE_ORDER` 0 como
  «Sin respuesta»: válida, cuenta como gestión real, no avanza la etapa visible). Grupo propio
  `reserve_stages()` para el select. Entra en `PROFILE_REQUIRED_STAGES` y en una lista nueva
  `NOTE_REQUIRED_STAGES = CLOSING_STAGES | {EN_RESERVA}` (hoy la nota obligatoria se decide con
  `CLOSING_STAGES` en la ruta y en el JS).
- `FollowUpActionType.RETOMADA = "RETOMADA"`: acción del sistema (en `SYSTEM_ACTIONS` y en
  `AGENT_VISIBLE_SYSTEM_ACTIONS`, como `PROPIEDAD_ENVIADA`): la escriben el despertar
  automático y «Retomar»; no cuenta como gestión (así el reloj R1 «Sin gestionar» corre desde el
  nuevo `assigned_at`).
- `stage_badge_color`: `EN_RESERVA` morado; `RETOMADA` violet (viene de una propiedad nueva).
- `ui_macros._status_map["alert"]["RESERVED"] = ("En reserva", "purple")`; etiquetas en
  `alert_duplicate_service.STATUS_LABELS`, `property_review_audit_service.ALERT_STATUS_LABELS`,
  `routes/commercial_results.ALERT_STATUS_LABELS`.
- `alert_assignment_service.KIND_WOKEN = "woken"` («Vuelve de reserva») en `KIND_LABELS`.

### 4.3 Servicio nuevo `app/services/alert_reserve_service.py`

Único sitio que cambia el estado a y desde `RESERVED`:

- `can_reserve(alert, user, agent, is_admin) -> (ok, motivo)`: alerta abierta, con comprador,
  `profile_applies` y `profile_is_complete`, y el usuario es el agente de la alerta o admin.
- `reserve(db, alert, user, note, now)`: `status = RESERVED`, `reserved_at = now`,
  `reserve_reminded_at = None`, seguimiento `EN_RESERVA` con la nota, commit,
  `safe_resolve_buyer_notifications` (los avisos R1/R3 pendientes quedan leídos porque la
  alerta ya no está abierta). Devuelve el seguimiento.
- `keep_reserved(db, alert, user, note, now)`: «Seguir en reserva»: seguimiento `EN_RESERVA`
  («Sigue buscando» + nota opcional), `reserved_at = now`, `reserve_reminded_at = None`.
- `wake(db, alert, *, by_user, now, prop=None, status)`: lo común del despertar automático
  (`status = PENDING`, `read_at = None`) y del manual (`status = IN_PROGRESS`, `read_at = now`):
  `assigned_at = now`, `self_created = False`, `reserved_at = None`, `reserve_reminded_at =
  None`, `AlertAssignmentLog(kind=KIND_WOKEN, from = to = agente actual, reason = título de la
  propiedad o «Retomada»)`, seguimiento `RETOMADA` con la nota «Vuelve de reserva: encaja con
  «Título» (ref)» o «Retomada por Nombre». Sin aviso propio: el automático ya lleva el
  `property_match`; el manual lo hace el propio agente.
- `review_due(alert, now)`: reservada, sin cruce desde `reserved_at` (consulta
  `property_buyer_matches.created_at > reserved_at`) y `max(reserved_at, reserve_reminded_at)`
  anterior a `now - BUYER_RESERVE_REVIEW_DAYS`.
- `run_reserve_reviews(db, now)`: job diario; por cada alerta con `review_due`, aviso
  `NotificationKind.BUYER_RESERVE_REVIEW` («¿Sigue buscando? Nombre lleva N días en reserva sin
  propiedades compatibles», tono amber, url `/alerts/{id}`) a los usuarios del agente,
  `reserve_reminded_at = now`. Idempotente por día.
- `reserved_review_count(db, company_ids)` para el bloque de atención del admin.
- `matching_count_for_alert(db, alert)`: sugerencias de hoy (D6), reutilizando
  `buyer_matching.matching_summary_by_company` (sin `company_id`: las dos empresas).

### 4.4 Rutas (`routes/alerts.py`)

- `add_follow_up`: `EN_RESERVA` pasa por las comprobaciones de siempre (permisos, cola, perfil
  obligatorio con `PROFILE_REQUIRED_STAGES`, nota con `NOTE_REQUIRED_STAGES`) y luego llama a
  `alert_reserve_service.reserve` (en lugar del bloque de `CLOSING_STAGES`); en Alquiler o sin
  comprador se rechaza con «Solo se reservan compradores de Venta con perfil». Flash «Comprador
  en reserva: te avisaremos cuando entre una propiedad que encaje» y vuelta a `/alerts`.
  Con la alerta `RESERVED`, el modal solo ofrece «En reserva» (= seguir) y los cierres: las
  etapas de progresión exigen retomar antes (la ruta lo valida: progresión sobre `RESERVED` →
  error «Retoma primero al comprador»).
- `POST /alerts/{id}/resume` (nuevo): `can_resume` (agente de la alerta o admin, estado
  `RESERVED`) → `wake(..., status=IN_PROGRESS)`, flash «Comprador retomado», redirige al detalle.
- `POST /alerts/{id}/reserve-keep` (nuevo): «Seguir en reserva» → `keep_reserved`.
- `is_alert_locked_for_user`, `_search_link_denied`, `can_manage_search`, `follow_up_profile`,
  `register_contact`, `_operation_change`: sin cambios de lógica; mensaje específico para
  `RESERVED` en `_search_link_denied` («El comprador está en reserva: retómalo para gestionarlo»)
  y en `_match_send_state` de la página de compatibles (misma frase).
- Listado: `effective_alert_statuses` no cambia (por defecto solo abiertas); contador
  `reserved_count` y tarjeta; casilla `RESERVED` en el filtro de estado; en las filas, badge y
  «En reserva desde dd/mm · N días» + distintivo «Revisar» si `review_due`.
- `/api/alerts/unread-count`: sin cambios (reservadas fuera).
- Ficha del comprador: `_buyer_work_alert` sigue solo abiertas; si no hay abierta pero sí una
  `RESERVED` del agente (o del admin), el banner cambia a «En reserva desde … · Retomar» y no se
  ofrece «Crear búsqueda» (sería un duplicado). `find_duplicate_alerts` /
  `find_open_search_alerts` incluyen `RESERVED`.
- Reasignación (`alert_assignment_service.assign(is_new=False)`): si la alerta estaba
  `RESERVED`, conserva el estado y `reserved_at` (D7); el resto igual (log, nota, aviso al nuevo
  agente con «(en reserva)» en el título). `validate_reassignment` y la baja de agentes aceptan
  `RESERVED` vía `REASSIGNABLE_STATUSES`. `cession_window_open` / `can_cede`: solo abiertas (sin
  cambio).

### 4.5 Cruce y despertar (`property_match_service`)

- `CANDIDATE_STATUSES = (PENDING, IN_PROGRESS, RESERVED)`.
- En `match_property`, tras crear las filas y antes de avisar: para cada alerta nueva en
  `RESERVED`, `alert_reserve_service.wake(db, alert, by_user=actor, now=now, prop=prop,
  status=PENDING)`. El aviso del grupo (agente, empresa) usa el título «Comprador en reserva:
  encaja con una propiedad nueva · Título» si alguna de sus alertas estaba reservada (si hay
  mezcla, «N compradores encajan… (1 en reserva)»). Mismo `kind` `property_match`.
- El captador que da el OK no recibe aviso de sus propios compradores (regla del plan 2), pero
  sus alertas reservadas SÍ despiertan: las verá en su cola como nuevas.
- Auditoría (`property_review_audit_service`): «Alerta cerrada…» solo para COMPLETED/CANCELLED;
  `open_alerts_with_buyer` incluye `RESERVED`; el detalle marca «(en reserva)» en la fila.

### 4.6 Silencio (lo que NO cambia y hay que comprobar con tests)

`alert_clock` devuelve None para `RESERVED` (no está en `OPEN_ALERT_STATUSES`); por tanto no hay
R1, R3, «Sin gestionar», «Sin actividad», email diario, avisos de campana ni ventana al entrar.
`resolve_buyer_notifications` marca leídos los avisos de comprador de una alerta que deja de
estar abierta: reservar limpia la campana. La cola (`agent_open_alerts_ordered`) y el badge
no la ven. `pending_buyers_for_agent`, `unmanaged_by_agent`, `admin_home` («Compradores
pendientes» = PENDING) y `abandoned_buyers_count` no la cuentan.

### 4.7 Pantallas

- `alerts/detail.html`: badge `RESERVED` en el bloque de estado (hoy if/elif sin else: añadir
  rama); banner morado «En reserva desde dd/mm/aaaa · motivo (nota del último En reserva) · N
  propiedades nuevas compatibles desde entonces» con botones «Retomar» (primario) y, si
  `review_due`, «Seguir en reserva» (secundario); el modal de seguimiento con el grupo «Reserva
  (aparta la alerta)» (oculto en Alquiler y sin comprador), nota obligatoria y aviso D6
  (`reserveMatchesHint`, texto con `matching_count` y enlace a la Propuesta); JS:
  `NOTE_REQUIRED_STAGES` en vez de `CLOSING_STAGES`, `RESERVE_STAGE` muestra el hint.
- `alerts/list.html`: tarjeta «En reserva» (morado), casilla, badge y línea «En reserva desde…»,
  estado vacío «Ningún comprador en reserva».
- `buyers/detail.html`: badge en la lista de alertas (ya tiene else gris: añadir rama), banner
  «En reserva» con «Retomar».
- `dashboard/_admin.html` (`attention()`): «N compradores en reserva por revisar» →
  `/alerts?status_filter=RESERVED`.
- `commercial_results/_buyers.html`: columna «En reserva» por agente y total; la conversión
  sigue siendo completadas / total (la reserva es un comprador vivo, cuenta en el total).
- `properties/matches.html` y `properties/review_audit_detail.html`: badge del estado (sale
  solo con el mapa) y motivo «en reserva» donde proceda.
- `buyer_export_service`: etiqueta «En reserva» en la columna Estado.
- `.claude/skills/moyza-ui-ux-pro/references/tokens.md`: `purple` = «en reserva» (comprador
  apartado a propósito).

### 4.8 Jobs

- `jobs/scheduler.py`: `review_reserved_alerts` diario a `BUYER_REMINDER_HOUR` (junto a
  `send_buyer_reminders`), si `BUYER_RESERVE_ENABLED`; llama a
  `alert_reserve_service.run_reserve_reviews`. Log de cuántos avisos.

## 5. Archivos

Nuevos: `app/services/alert_reserve_service.py`, `alembic/versions/w9x0y1z2a3b4_alert_reserved.py`,
`tests/test_alert_reserve.py`.

Tocados: `core/constants.py`, `core/config.py`, `models/property_alert.py`,
`services/property_match_service.py`, `services/alert_assignment_service.py`,
`services/alert_duplicate_service.py`, `services/offboarding_service.py` (solo si filtra por
literal), `services/notification_service.py` (kind `buyer_reserve_review` + STYLES),
`services/dashboard_service.py` (`attention`), `services/buyer_export_service.py`,
`services/property_review_audit_service.py`, `jobs/scheduler.py`, `routes/alerts.py`,
`routes/commercial_results.py`, `routes/properties.py` (`_match_send_state`),
`templates/alerts/detail.html`, `templates/alerts/list.html`, `templates/buyers/detail.html`,
`templates/dashboard/_admin.html`, `templates/commercial_results/_buyers.html`,
`templates/components/ui_macros.html`, `tokens.md` del skill, `tailwind.css` (recompilar:
clases `purple-*` nuevas).

## 6. Tests (`tests/test_alert_reserve.py`, patrón de test_property_match_service.py)

- Reservar: agente sobre su alerta y admin; otro agente rechazado; sin nota rechazado; sin
  perfil completo → redirige al paso Perfil; Alquiler y sin comprador rechazados; la alerta queda
  `RESERVED` con `reserved_at`, el seguimiento `EN_RESERVA` existe, los avisos R1/R3 pendientes
  quedan leídos.
- Silencio: `alert_clock` None; fuera de `agent_open_alerts_ordered`, `get_locked_alert_ids`,
  `find_buyers_needing_attention`, `get_pending_buyers_by_agent`, `pending_buyers_for_agent`,
  `unmanaged_by_agent`, `/api/alerts/unread-count`, listado por defecto; `work_alert` de la ficha
  None y banner con «Retomar»; `_search_link_denied` y `_match_send_state` con el mensaje de
  reserva.
- Cruce: `candidate_alerts` incluye la reservada; `match_property` la despierta (PENDING, sin
  leer, `assigned_at = now`, `reserved_at` None, log `woken`, seguimiento `RETOMADA`) y el
  aviso lleva el texto de reserva; la del captador que da el OK despierta sin aviso; segunda
  pasada idempotente (no vuelve a despertar). Tras despertar, `alert_clock` es R1
  `never_managed` desde `now` y la alerta está al final de la cola.
- Retomar manual: agente y admin; `IN_PROGRESS`, `read_at`, `assigned_at = now`, nota.
- Seguir en reserva: reinicia `reserved_at`, registra `EN_RESERVA`.
- Revisión: `review_due` falso antes de 60 días y con cruce posterior; `run_reserve_reviews`
  crea un aviso por alerta y día, repite a los 60 días siguientes, respeta
  `BUYER_RESERVE_ENABLED`; `reserved_review_count` del admin.
- Reasignar y baja de agente conservan `RESERVED`; cesión rechazada; duplicados detectan la
  reservada.
- Progresión sobre `RESERVED` rechazada; cierre desde `RESERVED` permitido (`COMPLETED`).
- Pantallas: detalle (banner y modal con el grupo Reserva, hint D6 con conteo), listado (tarjeta,
  casilla, badge), ficha del comprador, resultados comerciales (columna), Excel (etiqueta),
  auditoría.
- Tests existentes que fijan listas de estados (sección 12 del mapa): actualizar los que
  comparan `CANDIDATE_STATUSES`, `REASSIGNABLE_STATUSES`, `OPEN_STATUSES` de duplicados y los de
  `progression_stages()` / select del modal (`test_profile_required.py:434-438`,
  `test_alert_search.py:254-267`, `test_property_match_service.py::test_candidatos`,
  `test_alert_assignment.py::TestValidate.test_solo_abiertas`, `test_buyer_attention_service.py::
  test_envoltorio_conserva_la_forma`).

## 7. Verificación

- `docker exec moyza_backend alembic upgrade head` en local (ojo con las dos filas de
  `alembic_version`: usar `upgrade v8w9x0y1z2a3:head --sql | psql` si `current` falla).
- Suite completa en el contenedor; `pip install pytest` tras reiniciar.
- Recorrido con los datos demo: Carlos reserva a Beatriz Serrano (27353, Piso Jaén Bulevar ≤
  200.000 €) → sale de su cola y del badge; el admin crea una propiedad DEMO en Bulevar 185.000 €
  → OK del captador → la alerta de Beatriz reaparece como nueva en la cola de Carlos con la nota
  «Vuelve de reserva» y el aviso en la campana; en el seguimiento de propiedades nuevas, la fila
  la muestra como registrada; `run_reserve_reviews` con `now + 61 días` sobre otra reserva sin
  cruces crea el aviso «¿Sigue buscando?».
- Móvil a 375 px (detalle con banner y modal; listado con la tarjeta nueva).
- Linter del skill sin avisos nuevos; recompilar `tailwind.css`.

## 8. Entrega

Un solo cambio en la rama (sin commitear: el usuario commitea). Documentar en
`MULTIEMPRESA_MOYZA_MOES.md` el despliegue (migración + variable `BUYER_RESERVE_REVIEW_DAYS`) y
añadir a la guía `docs/GUIA_PROPIEDADES_NUEVAS.html` una sección corta «Compradores en reserva»
cuando se confirme el flujo.

## Estado (2026-12-02)

Implementado en la rama (sin commitear). Ajuste sobre D3 pedido por el usuario al confirmar: la
alerta que despierta queda **fuera de la cola** (`self_created = True`, el mecanismo de
PLAN_ALERTA_AGENTE_SIN_COLA.md) para hacerle seguimiento de inmediato, además de entrar como nueva
(`PENDING`, sin leer, `assigned_at = now`). Migración `w9x0y1z2a3b4` aplicada en local; despliegue
en `MULTIEMPRESA_MOYZA_MOES.md` §26. Tests nuevos en `tests/test_alert_reserve.py` (12); los
existentes que fijaban listas de estados actualizados (`test_alert_assignment`,
`test_property_match_service`, `test_alert_search`, `test_profile_required`).

Recorrido de prueba preparado en local: Beatriz Serrano (alerta 27353, Carlos) está en reserva; la
propiedad DEMO-MOY-NEW-06 (47279, Piso Bulevar 185.000 €, captadora Marta) sigue por revisar: al
darle Marta el OK, Beatriz despierta en la lista de Carlos y Carlos recibe el aviso.

Guía de uso: `docs/GUIA_RESERVA_COMPRADORES.html` (2026-12-02; capturas del entorno local). Ajuste del
mismo día: «por revisar» (`alert_reserve_service.needs_review`) incluye las reservas ya preguntadas y
sin respuesta, para que el contador del admin y el distintivo «Revisar» no se reinicien con el aviso.
