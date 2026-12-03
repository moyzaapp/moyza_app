# Multiempresa: MOYZA y MOES PREMIUM

La aplicación gestiona dos empresas internas con una sola base de datos y un
solo despliegue. El admin elige la empresa activa en el selector del sidebar
y todas las secciones muestran únicamente los datos de esa empresa. Los
agentes trabajan por defecto con todas sus empresas a la vez, sin selector
(vista unificada, §22).

## 1. Modelo de datos

| Tabla | Relación con empresa | Motivo |
|---|---|---|
| `companies` | — | Identidad legal y de marca de cada empresa |
| `properties`, `buyers` | `company_id` (NOT NULL) | Pertenecen a una sola empresa |
| `users`, `agents`, `clients` | N:M (`user_companies`, `agent_companies`, `client_companies`) | Pueden trabajar en ambas |
| `property_alerts`, `property_visits` | `company_id` propio (NOT NULL) | La alerta puede no tener propiedad; la visita es de la empresa desde la que se registra, que puede no ser la de la propiedad (§22) |
| informes, logs | Heredan de su propiedad o agente | No llevan columna propia |

Códigos estables: `MOYZA` y `MOES` (columna `companies.code`, clase
`CompanyCode` en `app/core/constants.py`). El nombre visible de MOES es
"MOES PREMIUM".

Columnas heredadas `users.company` y `agents.company` (texto libre): se siguen
rellenando con los nombres unidos ("MOYZA, MOES PREMIUM") pero ya no se
editan desde la interfaz. Se pueden eliminar en una migración futura.

## 2. Cómo funciona

- **Contexto**: `AuthMiddleware` calcula las empresas permitidas del usuario y
  la activa (cookie `active_company`), y las deja en `request.state.company`
  y `request.state.allowed_companies`. Lógica en
  `app/web/dependencies/company.py`.
- **Permisos**: el admin ve todas las empresas; el resto, las de su usuario,
  las de su ficha de agente (igual a las del usuario desde §23) y las de las
  alertas que lleva (§23). Un usuario sin ninguna cae a MOYZA.
- **Selector**: `POST /switch-company` valida la empresa contra las permitidas
  y guarda la cookie un año. Solo se muestra si el usuario tiene más de una y
  no está en la vista unificada: el admin siempre lo tiene; un agente, solo
  con la casilla "Puede cambiar de empresa" de su usuario (§22).
- **Vista unificada** (agentes, §22): `request.state.company_ids` (todas sus
  empresas) y `request.state.unified_view`; `request.state.company` es su
  empresa principal. Helpers `get_company_ids`, `is_unified_view` y
  `get_active_company` en `app/web/dependencies/company.py`.
- **Filtrado**: todo pasa por `app/services/company_scope.py` (`scope_*`,
  `get_*_in_company`). Un objeto de otra empresa se trata como inexistente.
- **Marca en documentos**: `branding_for(company)` en
  `app/services/company_service.py` alimenta la ficha de visita (PDF y
  preview), el informe PDF, los recordatorios de compradores y los emails de
  cuenta. Los documentos usan la empresa del objeto, no la de la cookie: el
  informe, la de la propiedad; la ficha de visita, la de la **visita** (la
  agencia del agente), con "Inmueble comercializado por {empresa}" si la
  propiedad es de otra (§22).
- **Endpoints `/api/*`**: no pasan por el middleware; resuelven usuario y
  empresa desde las cookies con `get_api_user` y `resolve_company_for_api`.
  Los de logs e IA devuelven 401 sin sesión (antes respondían a cualquiera).

### Reglas de negocio

- Alta de agente o cliente con un email que ya existe en la otra empresa: se
  le añade a la empresa activa, no se duplica la ficha.
- Baja de agente o cliente presente en ambas: solo se le quita de la activa.
  La ficha se borra cuando no queda en ninguna y no tiene propiedades.
- La cola secuencial de alertas de un agente es por empresa.
- Los recordatorios de compradores se envían por agente y empresa.
- Un agente no puede cambiar sus propias empresas; solo el admin.
- **Las listas de agentes siguen la configuración del usuario** (§23): la
  ficha de agente tiene las mismas empresas que su usuario (pantalla
  Usuarios) y asignar una alerta de otra empresa ya no la amplía. Filtros y
  selects por empresa (Alertas, historial de cesiones, ventana "sin
  gestionar", Resultados) muestran solo los agentes **activos** de la empresa
  activa; los dados de baja solo se ven en Agentes ("Ver dados de baja") y en
  las filas de Rendimiento de un período congelado. Alta y reasignación de
  alertas ofrecen los activos de las dos empresas agrupados.
- **Una alerta de cualquier empresa cuenta para el agente que la lleva** (§23):
  "contactos" es por agente, sin filtrar por la empresa de la alerta.
- Excepciones al aislamiento (lista cerrada, detalle en la sección 16): en
  `/properties?tab=other_company` todos los roles ven, en solo lectura, las
  propiedades activas y disponibles de la otra empresa (sin propietario ni
  enlace al detalle); y las sugerencias del perfil del comprador salen de las
  dos empresas, con distintivo, y se pueden asociar a la alerta. Además, las
  **visitas cruzan** (§22): un agente registra visitas a propiedades de
  cualquier empresa; la visita queda en su empresa y la de la propiedad la ve
  en solo lectura. Nada más de la otra empresa se expone.

## 3. Despliegue en producción

Requiere la migración `r1s2t3u4v5w6_add_companies`. Todo lo existente queda
asignado a MOYZA; no se pierde ningún dato.

```bash
# 1. Copia de seguridad
docker exec moyza_db pg_dump -U <usuario> -d <bd> -Fc > backup_pre_multiempresa_$(date +%F).dump

# 2. Desplegar el código y aplicar la migración
docker exec moyza_backend alembic upgrade head

# 3. Verificar
docker exec moyza_db psql -U <usuario> -d <bd> -c "
  select code, name from companies;
  select company_id, count(*) from properties group by 1;
  select company_id, count(*) from buyers group by 1;
  select (select count(*) from users)   as users,   (select count(*) from user_companies)   as user_companies,
         (select count(*) from agents)  as agents,  (select count(*) from agent_companies)  as agent_companies,
         (select count(*) from clients) as clients, (select count(*) from client_companies) as client_companies;"

# 4. Reiniciar el backend (el proceso no recarga código por sí solo)
docker restart moyza_backend
```

Resultado esperado del paso 3: dos filas en `companies`, todas las propiedades
y compradores con el `company_id` de MOYZA, y tantas filas de pertenencia como
usuarios, agentes y clientes (una por cada uno, en MOYZA). Si algún usuario o
agente tenía "MOES…" en su texto de empresa, queda en MOES en lugar de MOYZA.

Prueba manual tras el despliegue: entrar como admin, comprobar que el selector
del sidebar muestra MOYZA, cambiar a MOES PREMIUM y confirmar que los listados
están vacíos, volver a MOYZA y confirmar que todo sigue igual.

### Rollback

```bash
docker exec moyza_backend alembic downgrade q0r1s2t3u4v5
docker restart moyza_backend   # con el código anterior desplegado
```

El downgrade elimina las tablas de pertenencia, las columnas `company_id` y la
tabla `companies`. No toca el resto de datos.

## 4. Datos de MOES PREMIUM

La migración `r1s2t3u4v5w6` creó MOES PREMIUM con los datos legales de MOYZA
de forma provisional. **Los reales los pone la migración de datos
`d3e4f5a6b7c8_moes_company_data` (2026-10-28, ver §20)**: razón social
"MOES 2024 S.L.U.", CIF B70662390, teléfono 722 877 402, logo
`/static/logo_moes.png` y domicilio fiscal "Avenida de Madrid 37, 23009 Jaén",
que también pasa a ser el de MOYZA. Cualquier cambio posterior se hace igual,
con una migración de datos o con un UPDATE como este:

```sql
UPDATE companies SET
  legal_name     = 'Razón social de MOES',
  tax_id         = 'CIF de MOES',
  fiscal_address = 'Domicilio fiscal de MOES',
  phone          = 'Teléfonos de MOES',
  rgpd_text      = 'Primer párrafo RGPD de MOES (el que nombra a la empresa)',
  logo_path      = '/static/logo_moes.png',
  primary_color  = '#8A6D1F',
  email_sender_name = 'Sistema MOES Premium'
WHERE code = 'MOES';
```

El logo se copia a `backend/app/static/` con el nombre indicado en `logo_path`.
`rgpd_text` es solo el primer párrafo del bloque RGPD; los demás son fijos.
Los campos que se dejen en NULL caen a los valores de MOYZA.

## 5. Tests

```bash
# Unitarios (sin base de datos)
docker exec moyza_backend python -m pytest tests/test_company_context.py -q

# Integración contra la app levantada en local (crean y borran datos en MOES)
docker exec moyza_backend python -m pytest tests/test_company_isolation.py -q
```

```bash
# Agentes de las visitas (unitarios + integración si la app responde)
docker exec moyza_backend python -m pytest tests/test_visit_agents.py -q
```

`pytest` no está en `requirements.txt`; se instala con
`docker exec moyza_backend pip install pytest` o con `run_tests.sh`.

## 6. Visitas con agente propio y acompañante

Detalle en `PLAN_VISITAS_AGENTES.md`. Cualquier agente puede registrar
visitas en cualquier propiedad disponible (desde el 2026-11-12, de cualquier
empresa, §22); la visita
guarda quién la hizo (`property_visits.agent_id`) y un acompañante opcional
(`companion_agent_id`). El principal debe ser agente de la empresa activa; el
acompañante puede ser de cualquier empresa (cambio del 2026-10-09, commit a78f721).
Desde §22 el principal se valida contra la empresa **de la visita**.

- Listado `/visits` del agente: visitas en las que participó y las que otros
  hicieron a sus propiedades.
- Ficha PDF y preview: emite y firma el agente de la visita; el acompañante
  solo aparece en el texto legal. Visitas antiguas sin agente caen al
  captador.
- `hojas_visita`: suma 1 al principal y 1 al acompañante; no al captador.
- Agentes fijos al firmar: en `signed`/`completed` no se pueden cambiar.

Despliegue (migración `s2t3u4v5w6x7_add_agents_to_property_visits`, con
backfill: agente del usuario creador por email y, si no, el captador):

```bash
docker exec moyza_backend alembic upgrade head
docker exec moyza_db psql -U <usuario> -d <bd> -c "
  select count(*) as total, count(agent_id) as con_agente,
         count(*) filter (where agent_id is null) as sin_agente
  from property_visits;"
docker restart moyza_backend
```

Rollback: `docker exec moyza_backend alembic downgrade r1s2t3u4v5w6` con el
código anterior desplegado (elimina las dos columnas y sus índices).

## 7. Resultados Comerciales (rendimiento por empresa)

Detalle en `PLAN_RESULTADOS_COMERCIALES.md`. La sección "Dashboard
Compradores" pasa a ser **Resultados Comerciales** (`/commercial-results`,
solo admin) con tres pestañas: Rendimiento (semana / mes / año), Evolución
(gráficas del año con Chart.js local en `static/js/chart.umd.js`) y
Compradores. `/alerts-dashboard` y `/performance-reports` redirigen con 301
conservando los query params.

- Todas las métricas se calculan con las propiedades de la empresa activa,
  salvo "contactos", que es por agente y cuenta sus alertas de cualquier
  empresa (§23). Un agente que está en las dos empresas tiene resultados,
  objetivos y snapshots separados en cada una.
- Captaciones, bajadas y cierres se desglosan en venta / alquiler (el
  cierre usa el tipo de la alerta y, si falta, el de la propiedad).
- Objetivos por período (`PerformanceObjectives` en `core/constants.py`):
  semana = captaciones y bajadas; mes y año = captaciones, bajadas y
  cierres. Los objetivos antiguos de contactos y hojas de visita se quedan
  en la tabla como histórico.
- Nuevo job `freeze_yearly_reports` (1 de enero, 00:01); semanal y mensual
  congelan ahora un snapshot por empresa y agente.
- Sigue siendo **solo del admin** también con la vista unificada (§22): el
  agente ve sus resultados, con la suma de sus empresas, en su Inicio.

Despliegue (migración `t3u4v5w6x7y8_add_company_and_breakdown_to_performance`:
`company_id` en objetivos y snapshots con backfill a MOYZA, clave única por
agente + empresa + período, y 6 columnas de desglose que quedan NULL en los
snapshots existentes; sus totales no cambian):

```bash
docker exec moyza_db pg_dump -U <usuario> -d <bd> -Fc > backup_pre_resultados_$(date +%F).dump
docker exec moyza_backend alembic upgrade head
docker exec moyza_db psql -U <usuario> -d <bd> -c "
  select company_id, period_type, count(*) from agent_performance_reports group by 1, 2;
  select company_id, period_type, count(*) from agent_performance_targets group by 1, 2;"
docker restart moyza_backend
```

Resultado esperado: todas las filas existentes con el `company_id` de MOYZA y
los mismos totales que antes. Los snapshots anteriores se muestran "sin
desglose" (en las gráficas, su total cuenta como "otros").

Rollback: `docker exec moyza_backend alembic downgrade s2t3u4v5w6x7` con el
código anterior desplegado. **Borra los objetivos y snapshots de MOES**: la
clave antigua no admite el mismo agente y período en dos empresas.

```bash
# Tests (servicio sin app; rutas contra la app levantada)
docker exec moyza_backend python -m pytest tests/test_performance_service.py tests/test_commercial_results.py tests/test_scheduler.py -q
```

## 8. Inicio por rol y notificaciones in-app

Detalle en `PLAN_DASHBOARD_INICIO.md`. `/dashboard` es el **Inicio** para
todos los roles (el login sigue llevando ahí; el agente ya no ve "Acceso
denegado") y todo su contenido es de la empresa activa (el del agente en
vista unificada, de todas sus empresas sumadas, §22):

- Agente: KPIs del período (semana / mes / año) con delta y anillo de
  objetivo solo en las métricas de `PerformanceObjectives`, % global y
  puesto sin nombres, novedades, agenda, tendencia de 8 semanas, cartera y
  observaciones del admin.
- Admin: KPIs del equipo, cumplimiento por agente, "Requiere atención",
  actividad reciente (visita cruzada marcada) y tendencia de 12 semanas.
- Al entrar, ventana de compradores que requieren atención: misma regla que
  el email diario (desde la sección 12, en horas hábiles y con "sin avance"),
  filtrada por la empresa activa; una vez cerrada no vuelve ese día en ese
  navegador.
- Notificaciones **solo in-app** (campana del navbar para agentes,
  `/notifications` y bloque "Novedades"): visita en tu inmueble, acompañante,
  ficha firmada, envío de ficha fallido, seguimiento de hoy o vencido
  (job diario 08:00 Madrid) y observación del admin. Cada notificación es
  de un usuario y una empresa; nunca se avisa al propio actor y no se
  repite la misma en 24 h. Las leídas se borran a los 90 días (job diario).

Despliegue (migración `u4v5w6x7y8z9_create_notifications`, solo crea la
tabla `notifications`; no toca datos existentes):

```bash
docker exec moyza_backend alembic upgrade head
docker restart moyza_backend
```

Rollback: `docker exec moyza_backend alembic downgrade t3u4v5w6x7y8` con el
código anterior desplegado (borra la tabla y sus notificaciones).

```bash
# Tests (servicios con base de datos; rutas contra la app levantada)
docker exec moyza_backend python -m pytest tests/test_dashboard_service.py tests/test_notification_service.py tests/test_dashboard_routes.py tests/test_visit_preview_edit.py -q
```

## 9. Asignación de alertas de comprador a otro agente

Detalle en `PLAN_ASIGNACION_ALERTAS.md`. La alerta sigue yendo por defecto al
captador de la propiedad, pero el **admin** puede elegir otro agente al
crearla (modal "Nueva alerta" y formulario rápido de la ficha del comprador)
y **reasignarla** mientras está abierta (detalle y acción de fila del
listado). El agente no elige: ve "Se asignará a {captador}".

- Se puede elegir un agente activo de **cualquier empresa**. Desde §23
  (2026-11-18) ya **no** se le añade a la empresa de la propiedad: su ficha
  y su usuario no cambian. Su usuario ve esa empresa porque
  `get_allowed_companies` suma las empresas de las alertas que lleva (en la
  vista unificada, la alerta le sale en su listado con distintivo). El
  formulario avisa de que la llevará sin cambiar sus empresas. Antes
  (decisión §4-1 B de PLAN_ASIGNACION_ALERTAS.md, retirada) se le añadía a
  `agent_companies`.
- Propiedad sin captador: el admin puede crear la alerta eligiendo agente.
- Motivo opcional. Reasignar deja la alerta Pendiente y sin leer, conserva
  los seguimientos, la anota en el historial (`alert_assignment_logs`) y con
  una nota `REASIGNADA` en los seguimientos que no cuenta como gestión (no
  desbloquea la cola ni permite cerrar).
- Cola secuencial, recordatorio de 48 h, abandonados y tiempo de respuesta
  cuentan desde la asignación; contactos y cierres pasan al nuevo agente.
- Aviso **solo in-app** (`alert_assigned`) al nuevo agente, en la empresa de
  la propiedad; nunca email ni WhatsApp, ni aviso al agente anterior.

Despliegue (migración `v5w6x7y8z9a0_add_alert_assignment`: 4 columnas en
`property_alerts` con backfill `assigned_at = created_at`,
`assigned_by = created_by`, y la tabla `alert_assignment_logs` vacía; ninguna
alerta cambia de agente ni de orden en la cola):

```bash
docker exec moyza_backend alembic upgrade head
docker exec moyza_db psql -U <usuario> -d <bd> -c "
  select count(*) as total,
         count(*) filter (where assigned_at = created_at) as backfill_ok
  from property_alerts;"
docker restart moyza_backend
```

Rollback: `docker exec moyza_backend alembic downgrade u4v5w6x7y8z9` con el
código anterior desplegado (borra el historial y las columnas de asignación;
el agente actual de cada alerta se conserva). Las altas en empresa que hacía
la asignación hasta §23 las deshizo la migración `l8s9x0y1z2a3`.

```bash
# Tests (servicio con base de datos; rutas contra la app levantada)
docker exec moyza_backend python -m pytest tests/test_alert_assignment.py tests/test_alert_assignment_routes.py -q
```

## 10. Firma de los dos agentes en visitas conjuntas

Detalle en `PLAN_FIRMA_AGENTES_VISITA.md`. En una visita **con acompañante**,
tras la firma del cliente hay un paso nuevo, "Firmas de los agentes"
(`/visits/agent-signatures/{id}`): el usuario logueado en la tablet confirma
que la ficha se firma con las firmas **registradas** de los dos agentes (las
ve en miniatura). Queda guardado quién, cuándo y desde qué IP, más el evento
de auditoría `agent_signatures_confirmed`. Sin confirmar no se finaliza.

- Si un agente no tiene firma registrada, no se puede confirmar: o la
  registra (él mismo o el admin desde Agentes) o se pulsa "Quitar
  acompañante" y la visita se finaliza como individual (auditoría
  `companion_removed_before_confirmation`).
- El PDF de una visita conjunta lleva tres firmas con nombre (comprador,
  agente, acompañante) y "Firmas de agentes confirmadas el …" en los
  metadatos. La vista previa muestra los recuadros de firma. Las visitas
  individuales no cambian (mismo PDF de dos columnas, sin paso extra).
- Una visita conjunta que esté en `signed` al desplegar pasará por la
  confirmación al retomarla; las ya completadas no cambian. Si un agente
  cambia su firma registrada, los PDFs ya generados no cambian; regenerar
  uno usa la firma nueva.
- **Cambio de seguridad**: los endpoints `/api/v1/visits/{id}/accept-terms`,
  `save-signature`, `finalize` y el nuevo `confirm-agent-signatures` exigen
  la sesión de la app (401 sin cookie) y que la visita sea de la empresa
  activa (404). Antes no comprobaban nada; si alguna integración externa
  los llamaba sin sesión, dejará de funcionar. Las pantallas de la app no
  se ven afectadas (envían la cookie, mismo origen).

Despliegue (migración `x7y8z9a0b1c2_add_agent_signature_confirmation_to_visits`:
3 columnas nulas en `property_visits`, sin backfill; va después de
`w6x7y8z9a0b1_add_alert_indexes`, que se aplica en el mismo `upgrade` si
aún no estaba):

```bash
docker exec moyza_backend alembic upgrade head
docker restart moyza_backend
```

Rollback: `docker exec moyza_backend alembic downgrade w6x7y8z9a0b1` con el
código anterior desplegado (borra las confirmaciones guardadas; los PDFs ya
generados no cambian).

```bash
# Tests (unitarios sin base de datos; integración contra la app levantada)
docker exec moyza_backend python -m pytest tests/test_visit_agent_signatures.py -q
```

## 11. Teléfono del comprador con indicativo de país

Detalle en `PLAN_TELEFONO_COMPRADOR.md`. Los cuatro formularios de comprador
(nuevo comprador, comprador con criterios, comprador nuevo de "Nueva alerta" y
edición de contacto) piden el país (por defecto +34) y el número por separado
(macro `phone_field` de `components/phone_macros.html` + `static/js/phone-field.js`).
Se guarda `código + dígitos` sin `+` ("34600112233"), igual que las visitas;
si el agente repite el indicativo ("+34 600…", "0034…") se quita una vez y la
interfaz lo avisa antes de guardar. La parte local debe tener entre 6 y 12
dígitos; el teléfono sigue siendo opcional. Las rutas aceptan aún el campo
antiguo de texto libre (`phone` / `buyer_phone`) si llega solo.

- **Sin migración ni backfill.** Los teléfonos antiguos se siguen leyendo
  (`split_phone`, `phone_display`, `whatsapp_url`) y se editan con el país
  preseleccionado (los que no traen indicativo salen con +34 y el número
  completo, para que el agente lo revise). Guardar la ficha sin tocar el
  teléfono no lo reescribe.
- Script opcional para normalizar `buyers.phone` y `property_alerts.lead_phone`.
  Por defecto solo informa; con `--apply` reescribe solo los inequívocos
  (indicativo explícito, o 9 dígitos que empiezan por 6-9) y lista el resto
  para revisarlo a mano. Ejecutarlo es decisión del usuario tras ver el
  dry-run:

```bash
docker exec moyza_backend python scripts/normalize_buyer_phones.py            # dry-run
docker exec moyza_backend python scripts/normalize_buyer_phones.py --apply
```

- **Deuda (Visitas)**: `properties/visit_form.html` y `visits/edit_form.html`
  tienen su propio select de país y su copia del JS de acortado, y
  `routes/visits.py` compone el número a mano en `create_visit` y
  `update_visit`. Cuando se cierre el trabajo en curso sobre visitas, pasar a
  `phone.phone_field(...)`, cargar `phone-field.js` (y quitar el JS en línea)
  y usar `app.core.phone.phone_from_form` / `compose_phone`.

```bash
# Tests (unitarios sin base de datos; rutas contra la app levantada)
docker exec moyza_backend python -m pytest tests/test_phone.py tests/test_buyer_phone_routes.py -q
```

## 12. Avisos de compradores en horas hábiles (Jaén) y "sin avance"

> **Ajustado el 2026-10-19** (sección 15): R2 "sin avance" eliminada; nueva R3
> "volver a llamar" tras «Sin respuesta». R1 y el calendario hábil se mantienen.

Detalle en `PLAN_ALERTAS_DIAS_HABILES.md` (decisiones en su §4). Los avisos de
compradores pasan a contar **horas hábiles**: lunes a viernes, sin festivos
nacionales, de Andalucía (con los traslados al lunes) ni locales de Jaén
capital (11 de junio y 18 de octubre, `LocalHolidays` en `core/constants.py`,
cargados para 2026-2028; para 2029 hay que añadirlos). 48 h hábiles = dos días
hábiles completos a la misma hora: viernes 12:00 → martes 12:00 (miércoles si
el lunes es festivo).

- **R1 · Sin gestión**: 48 h hábiles desde la última gestión real (cualquier
  seguimiento, también «Sin respuesta») o desde la asignación.
- **R2 · Sin avance** (nuevo): 48 h hábiles sin pasar de **Primera llamada**
  (o sin etapa); «Sin respuesta» no reinicia este reloj. Las etapas
  siguientes no se vigilan.
- Una sola fila por comprador/alerta, con la causa más grave (R1 antes que R2).
- Canales: el email diario de siempre (ahora con dos secciones, "Sin gestión"
  y "Sin avance de etapa"), el Inicio (modal y "Hoy y pendiente" del agente,
  "Requiere atención" del admin), badge ámbar en `/alerts` con "Venció el …" y
  plazos "Vence el …" en el detalle, y notificaciones in-app
  `buyer_no_action` / `buyer_stage_stall`: una al cruzar el umbral y otra cada
  2 días hábiles mientras siga igual. Cuando dejan de aplicar (seguimiento,
  avance, cierre, reasignación o borrado) se **marcan leídas** (no se borran).
  Ningún WhatsApp; ningún email para el admin.

**Cambios que nota el equipo el día del despliegue (avisar antes):**

1. **Los agentes van a recibir avisos de alertas `IN_PROGRESS` que hasta ahora
   estaban en silencio.** Antes, con solo abrir la alerta (pasa a En proceso)
   dejaba de avisar para siempre; ahora se vigilan las abiertas y hay que
   registrar una gestión (R1) y avanzar de Primera llamada (R2). El primer
   email y la primera tanda de la campana pueden traer compradores antiguos.
2. El email diario cambia de hora y de calendario: de las 06:00 UTC todos los
   días a las **08:00 de Madrid solo en días hábiles** (cron de lunes a
   viernes con `timezone="Europe/Madrid"`; el servicio además se salta los
   festivos de Jaén).

Despliegue (sin migración de base de datos):

```bash
# Nueva dependencia `holidays` en requirements.txt: hay que reconstruir la imagen
docker compose build backend   # o el comando de build habitual del servidor
docker compose up -d backend
docker exec moyza_backend python -c "import holidays; print(holidays.__version__)"
```

Variables (todas opcionales; valores por defecto entre paréntesis):

- `BUYER_REMINDER_HOURS` (48): umbral de R1, ahora en **horas hábiles**.
- `BUYER_STAGE_STALL_HOURS` (48, nueva): umbral de R2 en horas hábiles.
- `BUYER_REMINDER_REPEAT_BUSINESS_DAYS` (2, nueva): cada cuántos días hábiles
  se repite el aviso in-app.
- `BUYER_REMINDER_HOUR` (8): **ahora es hora de Madrid** (antes 6 en UTC). Si
  el `.env` de producción la fija a 6, quitarla o poner 8.
- `BUYER_REMINDER_ENABLED` (true): apaga el email y los avisos in-app de este job.

Rollback: desplegar el código anterior y reiniciar; no hay cambios de
esquema. Las notificaciones `buyer_*` que queden se ven como un tipo
desconocido (icono de campana) y se limpian a los 90 días una vez leídas.

Prueba manual del job con fecha simulada y sin enviar correos (Gmail falso):

```python
# docker exec -it moyza_backend python
import app.db.base
from datetime import datetime
from app.core.business_calendar import to_utc
from app.jobs.scheduler import send_buyer_reminders
class FakeGmail:
    def send_email(self, to, subject, body): print(to, subject); return True
send_buyer_reminders(now=to_utc(datetime(2026, 11, 3, 8, 0)), gmail_service=FakeGmail())
# OJO: escribe alert_reminder_logs y notificaciones reales con esa fecha
```

```bash
# Tests (calendario sin base de datos; servicio y canales con base de datos; ruta contra la app levantada)
docker exec moyza_backend python -m pytest tests/test_business_calendar.py tests/test_buyer_attention_service.py tests/test_buyer_attention_channels.py -q
```

## 13. Pendientes conocidos

- Texto RGPD propio de MOES PREMIUM (hoy es el de MOYZA con el nombre
  cambiado; los datos legales y el logo ya son los reales, §4 y §20).
- Eliminar las columnas heredadas `users.company` y `agents.company` cuando ya
  no las lea nada.
- `/activity-logs` no filtra por empresa a propósito: la actividad de
  usuarios no es un dato de empresa.
- Vista consolidada "Todas las empresas" para el admin: descartada en esta
  versión, pendiente de decidir.

## 14. Ficha de visita: envío por WhatsApp desactivado (2026-10-18)

La ficha firmada ya no se envía por WhatsApp al comprador, ni al finalizar la
visita ni con el botón "Enviar" (que deja de mostrarse). El PDF se genera y se
descarga igual. Cada finalización deja una fila `SKIPPED` en
`visit_whatsapp_logs` con el motivo "Envío por WhatsApp desactivado".

Para reactivarlo: `VISIT_SHEET_WHATSAPP_ENABLED=true` en el `.env` y reiniciar.
No hay cambios de código ni de base de datos. Los envíos de informes a
propietarios no se ven afectados.

## 15. Recordatorio "volver a llamar" tras «Sin respuesta» y menos etapas (2026-10-19)

Detalle en `PLAN_RECORDATORIO_SIN_RESPUESTA.md`. Ajusta la sección 12:

- **R1 · Sin gestión** se mantiene igual (48 h hábiles sin ninguna gestión
  real, aviso al cruzar y cada 2 días hábiles).
- **R2 · Sin avance de Primera llamada**: eliminada.
- **R3 · Volver a llamar** (nueva, con prioridad): si el último seguimiento
  real es «Sin respuesta», a las **24 h hábiles** se avisa al agente; un aviso
  por intento, **máximo 3**; el tercero pide cerrar la alerta como «Sin
  interés». A partir del cuarto «Sin respuesta» la alerta vuelve a R1 (48 h
  hábiles). Una alerta solo cae en una regla a la vez.
- Formulario de seguimiento: ya **no ofrece "Primera llamada" ni
  "Calificado"** (y un POST con esos valores se rechaza). Los registros
  antiguos se siguen viendo con su etiqueta y color. Guardar el perfil de
  búsqueda desde la alerta crea un seguimiento **"Perfil guardado"** (antes
  "Calificado"): cuenta como gestión, no avanza la etapa.

**Cambios que nota el equipo el día del despliegue (avisar antes):**

1. La **campana** cambia de contenido: desaparece "Comprador sin avanzar" y
   aparece "Vuelve a llamar · {comprador}" (intento N de 3). Las de "sin
   avance" que quedaran sin leer se marcan leídas con la migración.
2. El **email diario** (08:00 Madrid, días hábiles) pasa a tener las secciones
   "Pendientes de volver a llamar" y "Sin gestión" (desaparece "Sin avance de
   etapa"). Sigue sin haber email para el admin y ningún WhatsApp.
3. Nuevo job **horario solo in-app** (`notify_buyer_callbacks`, minuto 15,
   hora de Madrid) para que el aviso "volver a llamar" llegue a la campana al
   vencer el plazo y no al día siguiente. No envía emails.
4. Inicio: "N pendientes de volver a llamar · M sin gestión" (agente y admin);
   `/alerts`: badge "Volver a llamar · intento N de 3" (rojo el tercero) o
   "Sin gestión"; detalle con "Venció el …".

Despliegue (migración **solo de datos**, sin cambios de esquema):

```bash
docker exec moyza_backend alembic upgrade head      # z9a0b1c2d3e4: marca leídas las buyer_stage_stall
docker restart moyza_backend
```

Variables:

- `BUYER_STAGE_STALL_HOURS`: **desaparece** (si está en el `.env`, quitarla;
  ya no se lee).
- `BUYER_CALLBACK_HOURS` (24, nueva): horas hábiles tras «Sin respuesta».
- `BUYER_CALLBACK_MAX_ATTEMPTS` (3, nueva): intentos que avisan.
- Sin cambios: `BUYER_REMINDER_HOURS` (48), `BUYER_REMINDER_REPEAT_BUSINESS_DAYS`
  (2), `BUYER_REMINDER_HOUR` (8), `BUYER_REMINDER_ENABLED` (true; apaga también
  el job horario).

Rollback: desplegar el código anterior y reiniciar. La migración no tiene
downgrade útil (las notificaciones marcadas leídas se quedan leídas). Los
seguimientos "Perfil guardado" creados mientras tanto se verían con su código
en crudo en el código anterior.

### Menos ruido en la campana (PLAN_RUIDO_CAMPANA.md, 2026-11-17)

```bash
docker exec moyza_backend alembic upgrade head      # j6q7v8c9m0d1: marca leídas las follow_up_due
docker restart moyza_backend
```

- Desaparece el job `notify_follow_ups_due` (aviso diario "Seguimiento vencido / para hoy").
  La migración marca leídas las que queden sin leer; `cleanup_read` las borra a los 90 días.
- `BUYER_REMINDER_REPEAT_BUSINESS_DAYS`: el valor por defecto pasa de 2 a **0** (un solo
  aviso R1 por vencimiento, sin repetición). Si está fijada en el `.env` en producción,
  quitarla o ponerla a 0 para que aplique el nuevo comportamiento.
- La ventana de inicio del agente solo muestra "sin gestionar" (nunca gestionado) y
  "volver a llamar"; sin cambios en el email ni en la ventana del admin.

### Fuera «Sin actividad» para los agentes (PLAN_SIN_ACTIVIDAD_AGENTES.md, 2026-11-23)

```bash
docker exec moyza_backend alembic upgrade head      # q3x4y5z6a7b8: marca leídas las «Comprador sin actividad» (buyer_no_action)
docker restart moyza_backend
# Una vez: marca leídos también los avisos de alertas paradas anteriores al 10/11, que se
# titulaban «Comprador sin gestión» y la migración no reconoce (si no, caen en el job de las 08:00)
docker exec moyza_backend python -c "from app.db.session import SessionLocal; from app.services.notification_service import resolve_buyer_notifications; db = SessionLocal(); print(resolve_buyer_notifications(db), 'avisos marcados leídos'); db.close()"
```

- Migración solo de datos, downgrade sin efecto. Los «Comprador sin gestionar» no se tocan.
- R1 «Sin actividad» deja de avisar al agente (campana, email, badge, banner y reloj del
  detalle); el admin la sigue viendo en el listado y el detalle de la alerta. El email
  diario se queda con la sección «Sin gestionar». Sale del Inicio del agente la línea
  «Sin respuesta desde hace más de 3 días».
- Ojo al integrar con la rama de captaciones: `q3c4p5t6a7b8_acquisitions` también cuelga de
  `p2w3x4y5z6a7`, así que habrá dos heads y hará falta un `alembic merge` (o re-encadenar una).

```bash
# Tests (servicio y canales con base de datos; rutas en SQLite en memoria o contra la app levantada)
docker exec moyza_backend python -m pytest tests/test_buyer_attention_service.py tests/test_buyer_attention_channels.py tests/test_alert_search.py -q
```

### Excel de compradores para administración (PLAN_EXPORT_EXCEL_COMPRADORES.md, 2026-11-23)

Nueva dependencia **`openpyxl`** en `backend/requirements.txt`: hay que **reconstruir la
imagen del backend** (no basta con `docker restart`). Sin migraciones.

```bash
docker compose build backend && docker compose up -d backend
docker exec moyza_backend python -c "import openpyxl; print(openpyxl.__version__)"
```

- Botón «Exportar Excel» (solo admin) en la cabecera de alertas de `/alerts`: modal con
  Desde / Hasta (por defecto el mes en curso) que descarga `GET /alerts/export.xlsx`
  con las hojas Resumen, Compradores y Alertas dados de alta en ese periodo, solo de la
  empresa activa.

### La alerta que crea el propio agente no entra en su cola (PLAN_ALERTA_AGENTE_SIN_COLA.md, 2026-11-27)

```bash
docker exec moyza_backend alembic upgrade head      # t6u7v8w9x0y1: columna property_alerts.self_created + backfill
docker restart moyza_backend
```

- Columna `self_created` (NOT NULL, por defecto false). El backfill marca las alertas
  abiertas que asignó el usuario del propio agente (email, sin distinguir mayúsculas; no
  admin) y que nunca se reasignaron ni cedieron. Downgrade: borra la columna.
- Esas alertas ni se bloquean ni bloquean a las demás en la cola secuencial; siguen en el
  listado, el Inicio y la ficha con su reloj «Sin gestionar». Reasignarlas o cederlas las
  devuelve a la cola del nuevo agente. Las de administración no cambian.
- En esta rama hay una sola cabeza (`t6u7v8w9x0y1`): en una base que solo haya recibido
  migraciones de `63-agregar-moes`, `alembic upgrade head` basta. El aviso de Captaciones
  (`q3c4p5t6a7b8`, rama `90-agregar-pestaña-de-captaciones`) solo aplica a una base que ya
  tenga esa fila en `alembic_version`, como la local: ahí `upgrade head` se niega y hace falta
  `alembic merge` (mismo aviso que §24 y §25).

### Cierres entre agentes de las dos empresas (PLAN_CIERRES_ENTRE_EMPRESAS.md, 2026-11-27)

Sin migración ni variables nuevas: desplegar el código y `docker restart moyza_backend`.

- «Registrar cierre» (Resultados Comerciales → Cierres) ofrece en Agente 1 y Agente 2 los
  agentes activos de todas las empresas, agrupados por empresa.
- Cada registro de `closings` se guarda con la empresa de su agente (la activa si pertenece a
  ella): cada agente suma 1 cierre en su empresa. Un cierre entre empresas sale en la pestaña
  de las dos («con Nombre (EMPRESA)») y se borra entero desde cualquiera de ellas.
- La propiedad opcional sigue siendo de la empresa activa; en la otra pestaña sale sin enlace.

```bash
docker exec moyza_backend python -m pytest tests/test_closing_service.py tests/test_closings_routes.py tests/test_closings_shared_routes.py tests/test_closings_metric.py -q
```

### Hojas de visita por agente, de cualquier empresa (PLAN_HOJAS_VISITA_POR_AGENTE.md, 2026-12-02)

```bash
docker exec moyza_backend alembic upgrade head      # u7v8w9x0y1z2: recalcula hojas_visita de los snapshots congelados
docker restart moyza_backend
```

- «Hojas de visita» de un agente = todas las visitas en las que participó (principal o
  acompañante), las registre la empresa que las registre, como los contactos. Un agente de
  MOYZA suma la visita de MOES en la que fue de acompañante, y viceversa. Vale en
  Rendimiento, la lupa y el Inicio por agente (tabla y ranking del equipo, tendencia semanal,
  última actividad). La vista unificada del agente cuenta cada visita una vez.
- El KPI de equipo «Hojas de visita» del Inicio del admin no cambia: visitas registradas en
  la empresa, cada una una vez.
- La migración (solo datos) recalcula `hojas_visita` de **todos** los snapshots congelados
  (semana, mes, año) con la regla nueva; notas, resto de métricas y `locked_at` se conservan.
  Un agente en las dos empresas queda con el mismo número en sus dos snapshots. Downgrade:
  vuelve a contar solo las visitas registradas en la empresa del snapshot.
- Al editar los agentes de una visita, quitar al acompañante o borrarla se recalculan las
  hojas de visita congeladas que contienen su fecha, para los agentes de antes y de después.
- La lupa marca «Registrada en {empresa}» en las visitas de otra empresa (sin enlace a la
  ficha si la empresa activa no puede abrirla) y el CSV lleva la columna «Empresa».
- Misma advertencia de cabezas que la subsección anterior: en esta rama la cabeza es
  `u7v8w9x0y1z2` (sobre `t6u7v8w9x0y1`); una base con la fila de Captaciones
  (`q3c4p5t6a7b8`) necesita `alembic merge`.

## 16. Excepciones: qué cruza empresas (2026-10-20)

Detalle en `PLAN_SUGERENCIAS_MULTIEMPRESA.md`. Las propiedades **sugeridas**
por el perfil del comprador salen de **las dos empresas**, no solo de la
activa, y cada una lleva el distintivo de su empresa (badge neutro con el
punto de `companies.primary_color`, macro `ui.company_badge`). Es una
excepción consciente y acotada. Lo **único** que cruza:

| Qué | Dónde | Código |
|---|---|---|
| Sugerencias del perfil | Paso Propuesta de la alerta y pestaña "Propiedades compatibles" de la ficha del comprador | `buyer_matching.matching_properties(_query)` sin `company_id` (con él: filtro "Solo {empresa}", `?company=active`); desglose `matching_summary_by_company` ("12 propiedades sugeridas · 8 MOYZA · 4 MOES PREMIUM") |
| Opciones del perfil | Cascada País → Provincia → Población → Zona y tipos de inmueble | `buyer_matching.geo_options(db)` y `_property_filter_values(db, criteria)` en `routes/alerts.py` |
| Buscador manual de la Propuesta | "¿No está en la lista?" / "Buscar una propiedad" | `/alerts/search-properties` **solo con `alert_id`** de una alerta de la empresa activa que el usuario puede trabajar; cada resultado lleva `company` |
| Asociar / cambiar propiedad | `/alerts/{id}/link-property` y el aviso de duplicado | `_linkable_property` (sin `get_property_in_company`); exige no archivada y disponible |
| Visitas (desde 2026-11-12, §22) | Selector `/visits/select-property` (una sección por empresa), alta `/visits/new|create/{id}`, botón "Registrar visita" de las tablas de solo lectura de Propiedades | `company_scope.get_visitable_property` / `visitable_property_clause`: de sus empresas, no archivada; de las demás, activa; siempre disponible. La visita lleva `company_id` propio |
| Visitas de otra empresa a mis propiedades | Historial de la ficha de la propiedad, `/visits` (solo lectura), descarga de la ficha, Inicio del admin | `scope_visible_visits` / `get_visible_visit`; gestionar (editar, firmar, borrar, generar) solo con `get_visit_in_company` (empresa de la visita) |

Reglas:

- `alert.company_id` **no cambia** al asociar una propiedad de la otra
  empresa: la alerta sigue en la empresa donde se captó al comprador (listado,
  cola, métricas, recordatorios y reasignación siguen yendo por ella). El
  seguimiento `PROPIEDAD_ASOCIADA` nombra la empresa cuando no es la de la
  alerta: "Propiedad asociada: Piso en Martos (MOES PREMIUM)".
- Duplicados al asociar (`find_duplicate_alerts`): por la empresa de la alerta.
- Enlace "Ver" a la ficha: solo si la propiedad es de la empresa activa y
  (admin o propiedad del propio agente). Si es de la otra y el rol la podría
  ver, "Cambia de empresa para ver la ficha".
- La tarjeta de la propiedad asociada (detalle de la alerta) y la columna
  Propiedad de `/alerts` y de la ficha del comprador muestran el distintivo
  cuando la propiedad no es de la empresa activa.
- En "Propiedades compatibles" de la ficha del comprador, una propiedad de la
  otra empresa no ofrece "Crear alerta" (el alta con referencia sigue
  limitada): se asocia desde la alerta.

**No cruza** (sigue limitado a la empresa activa): el modal de creación de
alertas con referencia y su buscador (`/alerts/search-properties` sin
`alert_id`), `/alerts/create`, la ficha de propiedad (`/properties/{id}` da
"no encontrada"), informes, métricas y listados de propiedades. Las visitas
cruzan desde el 2026-11-12 (§22).

La vista unificada de agentes (§22) no es una excepción a esta lista: un
agente solo ve a la vez las empresas a las que pertenece (usuario o ficha de
agente), y en ella no sale "Cambia de empresa para ver la ficha".

Sin migración ni variables nuevas: desplegar el código y reiniciar.

```bash
# Tests (rutas y servicios en SQLite en memoria)
docker exec moyza_backend python -m pytest tests/test_sugerencias_multiempresa.py tests/test_alert_search.py -q
```

## 17. Avisos de compradores solo para alertas asignadas desde el 20/10/2026 (2026-10-26)

Las alertas antiguas que nadie cerró llenaban la campana, el email diario y el
Inicio de avisos "Sin gestión" y "Volver a llamar". Decisión: **sin borrar
ninguna alerta**, los avisos (R1 y R3, secciones 12 y 15) solo cuentan las
alertas cuya ventana de asignación (`assigned_at`, o `created_at` si falta)
empieza el **20/10/2026 a las 00:00 de Madrid** o después.

- Un único punto: `buyer_attention_service` (`alert_clock`, que usan
  `evaluate_alert(s)` y el detalle, y el filtro SQL de
  `find_buyers_needing_attention`). Por ahí pasan el badge de `/alerts`, el
  banner "Venció / Vence el …" del detalle, el Inicio ("Hoy y pendiente",
  "Requiere atención"), el email diario, el job horario de "volver a llamar"
  y la campana. Una alerta anterior al corte no tiene reloj en ningún sitio.
- Una alerta antigua **reasignada** después del corte vuelve a avisar: la
  reasignación pone `assigned_at` a la fecha de reasignación y cuenta desde
  ahí, como ya ocurría (sección 9).
- No cambia: la cola secuencial, "Compradores abandonados" (PENDING > 7 días)
  ni las métricas; las alertas antiguas siguen en los listados y **se cierran
  a mano** como siempre.

Variable nueva:

- `BUYER_ATTENTION_SINCE` (`2026-10-20` por defecto, formato `YYYY-MM-DD`):
  vacía o inválida = sin corte (comportamiento anterior). Para moverla basta
  con cambiar el `.env` y reiniciar.

Despliegue (migración **solo de datos**, sin cambios de esquema):

```bash
docker exec moyza_backend alembic upgrade head      # b1c2d3e4f5a6: marca leídas las notificaciones de compradores de alertas anteriores al corte
docker restart moyza_backend
```

La migración marca `read_at` en las notificaciones sin leer `buyer_no_action`,
`buyer_callback_due` y `buyer_stage_stall` de alertas con
`coalesce(assigned_at, created_at)` anterior al 20/10/2026 00:00 de Madrid. No
borra nada. Downgrade vacío: lo marcado como leído se queda leído.

Rollback: `BUYER_ATTENTION_SINCE=` (vacía) en el `.env` y reiniciar; o
desplegar el código anterior. Las notificaciones marcadas leídas no vuelven.

```bash
# Tests (unitarios, consulta y SQL de la migración en una transacción que se deshace)
docker exec moyza_backend python -m pytest tests/test_buyer_attention_service.py tests/test_buyer_attention_channels.py -q
```

## 18. Trazabilidad de indicadores para el admin (2026-10-26)

PLAN_TRAZABILIDAD_INDICADORES.md. Sin migración y sin variables de entorno
nuevas. Solo admin: lupa en cada tarjeta de Resultados Comerciales →
Rendimiento que abre un panel lateral con la regla en una frase, los totales
(congelado frente a recalculado en períodos cerrados, con aviso si difieren) y
los registros que suman, con enlace al origen y descarga CSV. Ruta nueva
`GET /commercial-results/{agente}/metric/{clave}` (`?format=csv`, `?offset=`),
siempre dentro de la empresa activa (agente de otra empresa → 404; no admin →
403). El contador y el detalle comparten la misma consulta, y un test por
indicador comprueba que el número de filas coincide con la tarjeta.

Tras desplegar: recompilar Tailwind (lo hace el build de Docker) y reiniciar.

Nota conocida: las fechas de las filas se muestran en hora de Madrid, pero el
período se corta en UTC (regla previa del contador). Un registro de las 22:00
a 24:00 UTC del último día puede verse con fecha del día siguiente en el panel.

## 19. Ceder compradores entre agentes e historial de cesiones (2026-10-28)

PLAN_CEDER_COMPRADORES.md §5 y §7. Migración `c2d3e4f5a6b7` (sin
dependencias ni variables de entorno nuevas): `alert_assignment_logs.kind`
(`created` / `reassigned` / `ceded`, NOT NULL con valor por defecto
`reassigned`; las filas sin agente de origen pasan a `created`) y
`property_alerts.ceded_at` + `ceded_by_agent_id` (FK a agents, ON DELETE SET
NULL). Downgrade limpio (borra las tres columnas).

- El agente de una alerta abierta puede **cederla** (`POST /alerts/{id}/cede`,
  desde el detalle o la acción de fila del listado) a otro agente **de la
  empresa de la alerta**, con motivo obligatorio y la casilla del aviso de
  comisión, mientras no venza su reloj de atención (R1 / R3; sin reloj por el
  corte del §17, 48 h hábiles desde la asignación). Vencido, el botón sale
  desactivado: "El plazo para ceder ha vencido: pide a un administrador que la
  reasigne". Efectos de una reasignación (Pendiente, sin leer, reloj de cero,
  avisos del anterior resueltos) y aviso "Te han cedido un comprador" al nuevo.
- Distintivo «Cedido» en el listado y el detalle (admin y receptor); el
  receptor ve quién y cuándo, no el motivo. Una reasignación posterior del
  admin quita la marca.
- Admins de la empresa: notificación `alert_ceded` (queda en `/notifications`),
  bloque "Cesiones recientes" (7 días) en su Inicio y página
  `GET /alerts/assignments` (solo admin, empresa activa) con el historial de
  altas, reasignaciones y cesiones, filtros y resumen por agente. Nada por email.

Tras desplegar: `alembic upgrade head`, recompilar Tailwind (lo hace el build de
Docker) y reiniciar.

## 20. Datos legales reales de MOES PREMIUM (2026-10-28)

Migración de datos `d3e4f5a6b7c8_moes_company_data` (sin cambios de esquema,
idempotente, downgrade a los valores de la siembra):

| Empresa | Campo | Valor |
|---|---|---|
| MOES | `legal_name` | MOES 2024 S.L.U. |
| MOES | `tax_id` | B70662390 |
| MOES | `phone` | 722 877 402 |
| MOES | `logo_path` | `/static/logo_moes.png` (1254×1254, ya en el repo) |
| MOES y MOYZA | `fiscal_address` | Avenida de Madrid 37, 23009 Jaén |

Lo usan la ficha de visita (cabecera con logo, texto legal con razón social,
CIF y domicilio) y la vista previa que se firma. Los PDF ya generados no se
regeneran. El texto RGPD de MOES sigue siendo el de MOYZA con el nombre
cambiado (§13).

Tras desplegar: `alembic upgrade head` (aplica `d3e4f5a6b7c8`); no hace falta
tocar nada a mano en producción.

## 21. Perfil del comprador: zonas por población, mínimos nuevos y ascensor (2026-10-29)

`PLAN_PERFIL_ZONAS.md` (fases A a D). Afecta a las dos empresas por igual (el
árbol de poblaciones y zonas sale de las propiedades de ambas, §16).

| Fase | Cambio | Despliegue |
|---|---|---|
| A | Población sin "Todas" (al menos una); Zona solo con poblaciones marcadas, agrupada por población, sin "Todas" por defecto y obligatoria si la población tiene zonas | Nada |
| B | Dormitorios máx. obligatorio | Nada |
| C | Filtro "Ascensor" (Indiferente / Con ascensor / Sin ascensor) | Migración `e4f5a6b7c8d9_criteria_elevator` (columna `buyer_search_criteria.elevator`, Boolean nullable; NULL = indiferente) |
| D | Grafía oficial de las poblaciones ("Jaen" → "Jaén") al guardar la propiedad | Script de datos una vez |

Los mínimos nuevos (A y B) solo cuentan para los perfiles creados desde
`PROFILE_MINIMUMS_SINCE` (00:00 de Madrid; por defecto 2026-10-29): los
anteriores siguen con la regla antigua y no pasan a incompletos. El formulario
exige los nuevos siempre que se guarda.

Tras desplegar:

1. `alembic upgrade head` (aplica `e4f5a6b7c8d9`).
2. Si el despliegue **no** es el 2026-10-29, poner en el `.env`
   `PROFILE_MINIMUMS_SINCE=AAAA-MM-DD` con el día del despliegue y reiniciar.
3. Unificar la grafía de las poblaciones ya guardadas (fase D), primero en
   prueba y después de verdad:
   `docker exec <backend> python scripts/normalize_city_names.py` y
   `docker exec <backend> python scripts/normalize_city_names.py --apply`.

## 22. Visitas a propiedades de cualquier empresa y vista unificada de agentes (2026-11-12)

Detalle en `PLAN_VISTA_UNIFICADA_AGENTES.md` (fases A a F) y
`PLAN_VISITAS_OTRA_EMPRESA.md` (su fase E). Resumen de los dos planes:

**Vista unificada de agentes** (`PLAN_VISTA_UNIFICADA_AGENTES.md`):

- Un usuario agente trabaja con **todas sus empresas a la vez**, sin
  selector: `request.state.company_ids` (las de su usuario más las de su
  ficha de agente) y `request.state.unified_view`. La empresa "activa" es su
  **empresa principal** (`users.primary_company_id`), que da la marca del
  sidebar y la empresa por defecto de lo que crea. Con la casilla "Puede
  cambiar de empresa" (`users.company_switch_enabled`) vuelve a la vista por
  empresa con selector. El admin, siempre con selector y una empresa activa.
- `scope_*` / `get_*_in_company` aceptan un id o una lista. Alertas,
  compradores, Inicio (métricas y objetivos sumados), notificaciones,
  propiedades, clientes e informes leen de todas sus empresas, con
  distintivo (`ui.company_badge`) cuando ve más de una.

**Visitas a propiedades de cualquier empresa** (`PLAN_VISITAS_OTRA_EMPRESA.md`):

- **Modelo**: `property_visits.company_id` (migración `g3v4i5s6c7o8`):
  empresa desde la que se registra la visita (la agencia del agente).
  Backfill = empresa de la propiedad (nada cambia para las existentes). Si un
  alta no la fija, se rellena con la de la propiedad (`before_insert`).
  `scope_visits` / `get_visit_in_company` filtran por ella.
- **Empresa de una visita nueva**: admin y vista por empresa, la activa;
  agente en vista unificada con una empresa, esa; con dos, la elegida en el
  select "Empresa de la visita" del formulario (principal preseleccionada,
  validada contra `company_ids`). El agente principal se valida contra la
  empresa de la visita; el acompañante, de cualquier empresa, como siempre.
- **Selector**: "Mis propiedades" y una sección por empresa activa ("Otras
  propiedades de {empresa}" para las suyas, "Propiedades de {empresa}" para
  las demás, solo inventario activo y disponible), con distintivo y búsqueda
  sobre todas. Las tablas de solo lectura de Propiedades llevan "Registrar
  visita" junto al título.
- **Calle**: la de una propiedad de otra empresa, en el selector y el
  formulario solo para quien pertenece a esa empresa o el admin (regla de
  Propiedades); la ficha PDF y su vista previa la imprimen siempre.
- **Ficha**: marca de la empresa de la visita (logo, razón social, "en
  calidad de representante de la agencia inmobiliaria {marca}", RGPD); si la
  propiedad es de otra empresa, fila "Comercialización: Inmueble
  comercializado por {empresa de la propiedad}" en los datos del inmueble.
- **Visibilidad**: la empresa de la visita la gestiona (editar, firmar,
  completar, borrar, generar y enviar la ficha). La de la propiedad la ve en
  el historial de la ficha de la propiedad y en `/visits` marcada "Visita de
  {empresa}", en solo lectura (solo descargar la ficha), y en la actividad
  reciente de su Inicio. El captador recibe el aviso in-app como siempre (en
  la empresa de la propiedad); acompañante, ficha firmada y envío fallido,
  en la de la visita. Los logs de envío de la ficha van por la empresa de la
  visita.
- **Métrica "Hojas de visita"**: cuenta para el agente (principal o
  acompañante) en la empresa de la visita, sea de quien sea la propiedad
  (Resultados, Inicio, equipo, tendencia). La lupa lo explica ("visitas
  realizadas por {agente} como principal o acompañante, registradas en
  {empresa}, a propiedades de cualquier empresa") y marca con distintivo, sin
  enlace, las propiedades de otra empresa. Los snapshots congelados no
  cambian (antes no había visitas cruzadas y el backfill mantiene la cifra).
  *Desde el 2026-12-02 la métrica es por agente, de cualquier empresa (§15,
  PLAN_HOJAS_VISITA_POR_AGENTE.md).*

**Resultados del agente** (fase F de `PLAN_VISTA_UNIFICADA_AGENTES.md`):

- **Resultados Comerciales sigue siendo solo del admin**, también con la
  vista unificada: sidebar, pestañas, lupa y CSV (decisiones de
  `PLAN_RESULTADOS_COMERCIALES.md` y `PLAN_TRAZABILIDAD_INDICADORES.md`:
  "nada para agentes"). Un agente que entra por URL vuelve a `/alerts` con
  "Solo administradores…" y la lupa responde 403, como antes.
- Los resultados del agente con la **suma de sus empresas** (§5-3 del plan)
  son los de su **Inicio**: KPIs y objetivos de la semana y el mes calculados
  por empresa (en vivo o desde el snapshot congelado de cada una) y sumados
  (`sum_metrics` / `sum_targets` de `performance_report_service`); objetivo
  = suma de los de cada empresa, o el de la única que lo tenga; puesto entre
  los agentes de sus empresas; observaciones del admin unidas con el nombre
  de la empresa delante ("MOYZA: …"); cabecera "MOYZA y MOES PREMIUM · fecha".
- El enlace "Ver histórico y año" del Inicio queda solo para el admin: al
  agente lo llevaba a Resultados y de ahí a `/alerts` con un error. El agente
  no tiene vista anual ni histórico desde que el Inicio perdió el selector
  de período (`PLAN_INICIO_SEMANA_MES.md`, D2); abrirle una vista propia en
  Resultados sería una decisión nueva (permisos).
- El admin no cambia: selector, Rendimiento / Evolución / Cierres por empresa
  activa, snapshots y objetivos por agente y empresa, lupa y CSV sin columna
  "Empresa", observaciones por empresa.

**Despliegue de toda la tanda** (vista unificada fases A a F y visitas a
cualquier empresa; commits en `PLAN_VISTA_UNIFICADA_AGENTES.md` §6):

1. Copia de seguridad:
   `docker exec moyza_db pg_dump -U <usuario> -d <bd> -Fc > backup_pre_vista_unificada_$(date +%F).dump`
2. Desplegar el código y `docker exec moyza_backend alembic upgrade head`.
   Aplica, en este orden:
   - `f2u3v4i5e6w7_user_unified_view`: `users.company_switch_enabled`
     (false para todos) y `users.primary_company_id` (rellenada con la primera
     empresa de `user_companies` de cada usuario).
   - `g3v4i5s6c7o8_visit_company`: `property_visits.company_id` (backfill =
     empresa de la propiedad, NOT NULL, índice).
3. Verificar:

   ```bash
   docker exec moyza_db psql -U <usuario> -d <bd> -c "
     select company_switch_enabled, count(*) from users group by 1;
     select count(*) as sin_principal from users where primary_company_id is null;
     select count(*) as visitas, count(*) filter (where v.company_id <> p.company_id) as cruzadas
       from property_visits v join properties p on p.id = v.property_id;"
   ```

   Esperado: todos los usuarios con `company_switch_enabled = false`, ninguno
   sin empresa principal (salvo usuarios sin empresas) y 0 visitas cruzadas.
4. CSS: sin clases de Tailwind nuevas en ninguna fase; recompilar solo si el
   entorno no trae `static/css/tailwind.css` compilado. Los JS cambiados
   (`notifications.js`, `alert-assign.js`) llevan `?v=<mtime>`: no hace falta
   vaciar la caché del navegador.
5. Reiniciar el backend: `docker restart moyza_backend`. Sin variables de
   entorno nuevas ni jobs nuevos.
6. **Aviso al equipo**: tras el despliegue todos los usuarios agente están en
   la **vista unificada**. Los que tienen usuario o ficha de agente en las dos
   empresas ven las dos a la vez, sin selector, con la marca de su empresa
   principal; la ficha de agente vuelve a dar acceso (sustituye la medida
   provisional de `ee09752`), así que un agente con ficha en MOES y usuario
   solo en MOYZA pasa a ver también MOES. Para que alguien conserve el
   selector: Usuarios → Editar → "Puede cambiar de empresa". Revisar la
   "Empresa principal" de los usuarios que trabajan sobre todo en MOES. El
   admin no cambia.
7. Prueba manual: como admin, el selector sigue en el sidebar y cambiar de
   empresa cambia Compradores, Propiedades, Visitas y Resultados; como un
   agente de las dos empresas, sin selector, Compradores / Propiedades /
   Visitas / Notificaciones con distintivo de empresa e Inicio con
   "MOYZA y MOES PREMIUM".

Rollback: `docker exec moyza_backend alembic downgrade e1n2v3p4r5o6` con el
código anterior desplegado. El downgrade de `g3v4i5s6c7o8` se detiene si ya
hay visitas cruzadas (hay que borrarlas antes); el de `f2u3v4i5e6w7` borra
las dos columnas de `users` (se pierde "Puede cambiar de empresa" y la
empresa principal de cada usuario).

```bash
docker exec moyza_backend python -m pytest tests/test_unified_view_alerts.py tests/test_unified_view_dashboard.py tests/test_unified_view_properties.py tests/test_unified_view_results.py tests/test_visit_company.py tests/test_visits_cross_company.py -q
```

## 23. Listas de agentes por configuración del usuario y sin dados de baja (2026-11-18)

Detalle y decisiones en `PLAN_LISTAS_AGENTES_POR_EMPRESA.md`. Principio del
usuario: "un agente puede recibir alertas de cualquier propiedad, y eso solo
afecta al rendimiento del agente; las listas de agentes muestran lo que manda
la configuración del usuario".

**La configuración del usuario manda (fase A)**

- La ficha de agente tiene exactamente las empresas de su usuario: se copian
  al guardar el usuario (como antes) y asignar o reasignar una alerta de otra
  empresa ya no añade esa empresa a la ficha (`assign` sin `add_to_company`,
  `AssignmentResult` sin `granted_company`, flashes sin "ahora tiene acceso").
- El agente ve y trabaja la alerta de la otra empresa porque
  `get_allowed_companies` suma las empresas de las alertas que lleva
  (`property_alerts.agent_id`), sin tocar usuario ni ficha.
- Migración de datos `l8s9x0y1z2a3_agent_companies_follow_user`: cada ficha
  con usuario (email igual, sin mayúsculas ni espacios) pasa a tener las
  empresas del usuario y `agents.company` el texto unido; fichas sin usuario,
  con usuario sin empresas o con dos usuarios con su email no se tocan. Log de
  cada ficha que cambia (id, nombre, antes -> después). Downgrade no-op.

**Listas por empresa, solo activos; contactos por agente (fase B)**

- Filtro de agentes de Alertas, filtro del historial de cesiones, select de
  Evolución, Compradores, Rendimiento y Cierres de Resultados: agentes
  **activos** de la empresa activa (sin "(baja)"). Un enlace con `agent_id` de
  un dado de baja o de un agente de otra empresa sigue filtrando y se ve como
  chip quitable ("Nombre · dado de baja" / "Nombre · de MOES PREMIUM").
- Rendimiento: en el período en curso, solo activos; en uno pasado, también
  los dados de baja de la empresa con snapshot congelado o con algún dato
  (badge "Baja"). Evolución, solo activos.
- Ventana "sin gestionar" del Inicio del admin: sin dados de baja; un agente
  activo de otra empresa con alertas de esta sale con su nombre y "Agente de
  {empresas}" (antes salía "Sin agente"). La reasignación múltiple y la de una
  alerta ofrecen los activos de las dos empresas agrupados "MOYZA" / "MOES
  PREMIUM" / "MOYZA, MOES PREMIUM" (este, solo usuarios en las dos).
- **Contactos** (alertas de las que el agente es el agente actual, venta o
  alquiler, creadas en el período) se calcula **sin filtrar por la empresa de
  la alerta** (`AGENT_WIDE_INDICATORS` en `performance_report_service`): un
  agente de MOYZA suma en Rendimiento de MOYZA las alertas de MOES que lleva,
  y el total del equipo también. Igual en el equipo, la tendencia semanal y la
  "última actividad" del Inicio. Captaciones y bajadas siguen por empresa de
  la propiedad, cierres por empresa del cierre y hojas de visita por empresa
  de la visita (por agente, de cualquier empresa, desde el 2026-12-02: §15). La lupa marca con distintivo, sin enlace, las alertas de otra
  empresa y el CSV lleva la columna "Empresa".
- Snapshots: no se recalculan. `agent_performance_reports.contacts_all_companies`
  (migración `m9t0y1z2a3b4`) dice con qué regla se congeló cada uno: False en
  los existentes, True en los nuevos. El Inicio del agente en varias empresas
  suma sus empresas con `sum_company_metrics`: contactos una sola vez (el
  snapshot nuevo o, si no hay, el vivo), y los snapshots antiguos se suman
  como antes.
- Pestaña Compradores: filas por agente activo de la empresa; los totales
  incluyen todas las alertas de la empresa, también las de agentes de fuera.

**Despliegue**

1. Copia de seguridad:
   `docker exec moyza_db pg_dump -U <usuario> -d <bd> -Fc > backup_pre_listas_agentes_$(date +%F).dump`
2. Desplegar el código y `docker exec moyza_backend alembic upgrade head`
   (aplica `l8s9x0y1z2a3` y `m9t0y1z2a3b4`). Guardar la salida: lista las
   fichas que cambian ("Ficha de agente N (nombre): antes -> después").
3. Verificar:

   ```bash
   docker exec moyza_db psql -U <usuario> -d <bd> -c "
     select a.id, a.name, a.company,
            string_agg(distinct ac.company_id::text, ',') as ficha,
            string_agg(distinct uc.company_id::text, ',') as usuario
     from agents a join users u on lower(trim(u.email)) = lower(trim(a.email))
     left join agent_companies ac on ac.agent_id = a.id
     left join user_companies uc on uc.user_id = u.id
     group by 1, 2, 3 having string_agg(distinct ac.company_id::text, ',')
       is distinct from string_agg(distinct uc.company_id::text, ',');
     select contacts_all_companies, count(*) from agent_performance_reports group by 1;"
   ```

   Esperado: ninguna fila en la primera consulta (salvo usuarios sin
   empresas) y todos los snapshots con `contacts_all_companies = false`.
4. Reiniciar el backend: `docker restart moyza_backend`. Sin CSS nuevo
   (clases ya compiladas), sin variables de entorno ni jobs nuevos;
   `alert-assign.js` lleva `?v=<mtime>`.
5. Aviso al equipo: las listas de agentes de cada empresa siguen la pantalla
   Usuarios; los dados de baja ya no salen en filtros; "contactos" cuenta las
   alertas del agente de cualquier empresa.

Rollback: `docker exec moyza_backend alembic downgrade k7r8w9x0y1z2` con el
código anterior desplegado: quita la columna de snapshots; las fichas
igualadas no vuelven a su estado anterior (restaurar desde la copia o a mano
desde la ficha del agente).

```bash
docker exec moyza_backend python -m pytest tests/test_agent_companies_follow_user.py tests/test_agent_lists_by_company.py tests/test_alert_assignment.py tests/test_alert_assignment_routes.py tests/test_indicator_rows.py tests/test_performance_service.py -q
```

## 24. Revisión obligatoria de las propiedades nuevas por el captador (2026-11-24)

PLAN_REVISION_PROPIEDADES_NUEVAS.md. Cada propiedad nueva (la carga la ETL del CRM o la
crea el admin) pide al captador que lea la ficha y marque «Todo correcto» o «Hay que
revisar» (con comentario); el admin la corrige, la marca corregida y vuelve al captador.
Avisos solo in-app (campana, Novedades, ventana al entrar y bloque del Inicio), color
`violet`; el admin lo ve en «Requiere atención» y en la tarjeta «Por revisar» de Propiedades.

1. Migración nueva `r4s5t6u7v8w9` (tabla `property_reviews`) sobre `q3x4y5z6a7b8`:
   `docker exec moyza_backend alembic upgrade head`. **Backfill**: todas las propiedades
   existentes quedan `skipped` (nada anterior pide revisión). Si la rama de Captaciones
   (`q3c4p5t6a7b8`) ya está aplicada en esa base, hará falta `alembic merge` antes.
2. Variables nuevas (opcionales; valores por defecto):
   - `PROPERTY_REVIEW_ENABLED=true`: `false` apaga el registro, los avisos y el recordatorio.
   - `PROPERTY_REVIEW_POLL_MINUTES=10`: cada cuánto mira el job si la ETL cargó propiedades.
   - `PROPERTY_REVIEW_REMINDER_BUSINESS_HOURS=48`: un único recordatorio a las N horas hábiles.
   - `PROPERTY_REVIEW_MAX_AGE_DAYS=15` (P7): una propiedad sin revisión con
     `market_entry_date` de hace más de N días es carga histórica del CRM → `skipped` sin avisar.
3. Jobs nuevos en el worker maestro: `register_property_reviews` (intervalo) y
   `remind_property_reviews` (08:10 Madrid, lunes a viernes, salta festivos).
4. CSS: clases `violet-*` nuevas → recompilar Tailwind (lo hace el build de Docker; en local
   `bash backend/scripts/build_css.sh`) y reiniciar el backend.

Rollback: `docker exec moyza_backend alembic downgrade q3x4y5z6a7b8` con el código anterior
(borra la tabla y las revisiones hechas). Desactivar sin tocar código:
`PROPERTY_REVIEW_ENABLED=false` y reiniciar.

```bash
docker exec moyza_backend python -m pytest tests/test_property_review_service.py tests/test_property_review_routes.py -q
```

## 25. Compradores compatibles con una propiedad nueva (2026-11-24)

PLAN_COMPRADORES_COMPATIBLES_PROPIEDAD_NUEVA.md. Al dar el OK a la revisión de una propiedad
nueva (§24) se cruzan con ella los perfiles de las alertas abiertas (`PENDING` + `IN_PROGRESS`,
perfil completo, agente activo, operaciones con perfil) de **todos** los agentes y de las **dos**
empresas. Un aviso in-app `property_match` (violet) por agente y empresa de la alerta, y página
`/properties/{id}/matches` con «Enviar por WhatsApp» (un clic del agente desde su WhatsApp; sin
Evolution API ni envío automático). Nada se añade a la lista de interés ni crea seguimientos.

1. Migración nueva `s5t6u7v8w9x0` (tabla `property_buyer_matches`) sobre `r4s5t6u7v8w9`:
   `docker exec moyza_backend alembic upgrade head`. Sin backfill (las propiedades existentes
   no se cruzan). Mismo aviso que §24 si Captaciones (`q3c4p5t6a7b8`) ya está aplicada.
2. Sin variables ni jobs nuevos: el cruce va en la petición del OK.
3. CSS: la página usa clases nuevas (`md:flex-row`, `md:items-center`, `md:shrink-0`,
   `sm:min-h-0`, `sm:max-w-[14rem]`): recompilar Tailwind (build de Docker o
   `bash backend/scripts/build_css.sh`) y reiniciar el backend.

Rollback: `docker exec moyza_backend alembic downgrade r4s5t6u7v8w9` con el código anterior
(borra el historial de cruces; los envíos siguen en los seguimientos `PROPIEDAD_ENVIADA`).

```bash
docker exec moyza_backend python -m pytest tests/test_criteria_matches_property.py tests/test_property_match_service.py tests/test_property_matches_page.py -q
```

## 26. Reserva de compradores (2026-12-02)

PLAN_RESERVA_COMPRADORES.md. Nueva etapa «En reserva» en el modal de seguimiento (nota y perfil
completo obligatorios, solo Venta) que pone la alerta en el estado nuevo `RESERVED`: fuera de la
cola, de «Sin gestionar», de R1/R3, del badge y de los recordatorios; dentro del cruce con
propiedades nuevas (§25), de la reasignación, de la baja de agentes y de los duplicados. Al cruzar,
la alerta despierta sola como nueva del mismo agente (`PENDING`, sin leer, `assigned_at = now`,
fuera de la cola) con el aviso «Comprador en reserva: encaja…». «Retomar» manual, «Seguir en
reserva» y aviso «¿Sigue buscando?» a los 60 días sin cruces (job diario).

1. Migración nueva `w9x0y1z2a3b4` (columnas `reserved_at` y `reserve_reminded_at` en
   `property_alerts`) sobre `v8w9x0y1z2a3`: `docker exec moyza_backend alembic upgrade head`.
   Mismo aviso que §24 si Captaciones (`q3c4p5t6a7b8`) ya está aplicada (hace falta `alembic merge`).
2. Variables opcionales: `BUYER_RESERVE_REVIEW_DAYS` (60) y `BUYER_RESERVE_ENABLED` (true). Job
   nuevo `review_reserved_alerts` (lunes a viernes a `BUYER_REMINDER_HOUR`:05, Europe/Madrid).
3. CSS: clases `purple-*` nuevas (tarjeta, badges, banner) y `lg:grid-cols-6`: recompilar Tailwind
   y reiniciar el backend.

Rollback: `docker exec moyza_backend alembic downgrade v8w9x0y1z2a3` con el código anterior (las
alertas en reserva vuelven a `IN_PROGRESS`, abiertas).

```bash
docker exec moyza_backend python -m pytest tests/test_alert_reserve.py tests/test_property_match_service.py tests/test_alert_assignment.py -q
```
