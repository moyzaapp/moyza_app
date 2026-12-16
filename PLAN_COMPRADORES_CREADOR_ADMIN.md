# Plan: visibilidad de compradores registrados por un admin que pasa a agente

Fecha: 2026-12-15. Estado: implementado (pendiente de commit).

## Problema

Un administrador registró compradores y repartió sus alertas entre los agentes.
Después su usuario cambió de rol a agente. Ahora, en la pestaña Compradores de
`/alerts`, en el buscador de compradores del alta de alerta y en la ficha del
comprador, ve **todos** los compradores que registró siendo admin, aunque nunca
haya tenido una alerta con ellos.

Causa: `Buyer.created_by` guarda quién registró al comprador y las dos reglas
de visibilidad del agente lo usan como condición suficiente, sin mirar el rol
con el que se creó ni a quién se asignaron sus alertas:

- `visible_buyers_query` en `backend/app/web/routes/alerts.py` (~línea 332):
  listado de la pestaña Compradores (~860) y buscador `GET /buyers/search`
  (~1095).
- `can_access_buyer` (~línea 274): abrir la ficha, trabajar sobre ella, el aviso
  «ya existe un comprador con ese teléfono» (`/alerts/check-buyer` ~1411 y el
  alta ~2167), etc.

La condición «lo registré yo» existe porque el modal «Crear comprador» de la
pestaña Compradores (`POST /buyers/create`, ~1126) crea un comprador **sin
alerta**, y sin ella el agente no podría ver lo que acaba de registrar. Además,
la alerta que un agente se crea a sí mismo nace `PENDING` (~2290) y el listado
solo cuenta alertas con status distinto de `PENDING`, así que hoy ese comprador
le sale al agente únicamente por ser el creador.

## Regla afinada (decisión del usuario, 2026-12-15)

Para un usuario **no admin**, «lo registré yo» (`Buyer.created_by == user.id`)
cuenta **salvo que el comprador tenga alertas asignadas a otros agentes y
ninguna asignada a mí**. Formalmente, el comprador es visible por creador si:

    created_by == user.id
    AND ( EXISTS alerta del comprador con agent_id == mi agente       -- cualquier status
          OR NOT EXISTS alerta del comprador con agent_id IS NOT NULL
                                            AND agent_id != mi agente )

Si el usuario no tiene ficha de agente (`get_agent_from_user` devuelve None),
«mi agente» no existe: cuenta solo si el comprador no tiene ninguna alerta
asignada a ningún agente.

Las otras dos condiciones no cambian: ficha de búsqueda con
`BuyerSearchCriteria.agent_id == mi agente`, y alertas mías (en el listado,
con status distinto de `PENDING`; en `can_access_buyer`, de cualquier status).
El admin sigue viéndolo todo.

Las alertas se miran **sin** acotar por empresa (igual que hace hoy
`can_access_buyer`): el comprador pertenece a una empresa y sus alertas también.

### Casos que debe cumplir

| Caso | Antes | Después |
|---|---|---|
| Admin crea comprador, asigna su alerta a Bea, y luego pasa a agente (con o sin ficha de agente) | lo ve | **no lo ve** |
| Agente Ana crea comprador y su propia búsqueda (alerta PENDING suya) | lo ve | lo ve |
| Ana crea comprador, su alerta es suya, y el admin da otra alerta del mismo comprador a Bea | lo ve | lo ve (tiene una suya) |
| Ana crea comprador desde «Crear comprador», sin ninguna alerta | lo ve | lo ve |
| Ana crea comprador y el admin reasigna su única alerta a Bea | lo ve | **no lo ve** (Bea sí, cuando inicie la gestión) |
| Comprador con alerta de Ana sin agente asignado (agent_id NULL) creado por Ana | lo ve | lo ve (NULL no cuenta como «otro agente») |
| Admin | todo | todo |

## Implementación

1. **`backend/app/web/routes/alerts.py`**
   - Añadir un helper interno, por ejemplo `_created_by_still_counts(db, buyer_id, agent_id)`
     para `can_access_buyer` (lee los `agent_id` de las alertas del comprador y
     aplica la regla) y las condiciones SQL correlacionadas equivalentes para
     `visible_buyers_query` (dos `EXISTS` sobre `PropertyAlert` con
     `PropertyAlert.buyer_id == Buyer.id`). Importar `and_` de sqlalchemy si
     hace falta.
   - `can_access_buyer`: obtener el agente antes de evaluar `created_by`; la
     rama de creador pasa por el helper. Mantener el orden admin → creador →
     criteria → alerta mía.
   - `visible_buyers_query`: sustituir `Buyer.created_by == current_user.id`
     por la condición compuesta. Cuando no hay agente, la condición es
     `created_by == user.id AND NOT EXISTS alerta con agent_id IS NOT NULL`.
   - Actualizar los docstrings de ambas funciones y el de `create_buyer`
     (~1145) que dice «que es lo que le da acceso al agente que lo creó».

2. **Tests**: nuevo `backend/tests/test_buyer_visibility_created_by.py` usando
   el fixture `env` de `tests/test_alert_search.py` (MOYZA/MOES, admin, Ana y
   Bea con usuario y agente, comprador Juan creado por Ana) y sus helpers
   `_search_alert`, `_property_alert`, `_request`. Cubrir la tabla de casos
   anterior llamando directamente a `visible_buyers_query(env.db, user, env.moyza.id)`
   y `can_access_buyer(buyer, user, env.db)`, y al menos un caso de extremo a
   extremo: la pestaña Compradores (`GET /alerts?tab=buyers`, ruta `alerts_list`
   o la que renderice ~860) y `GET /buyers/search` (`search_buyers` ~1076) no
   devuelven al comprador del ex-admin. Para el «admin que pasa a agente»:
   crear un usuario con rol admin, crear el comprador con `created_by` de ese
   usuario, asignar la alerta a Bea con `_search_alert(env, "bea", buyer=...)`,
   y cambiar `user.role` al rol de agente (con y sin `Agent` del mismo email).
   Para «reasignar a Bea» usar `alert_assignment_service.assign` o cambiar
   `alert.agent_id` directamente.

3. **Tests existentes**: ejecutar los que tocan compradores y alertas y
   arreglar lo que rompa solo si el fallo viene de la regla nueva (no de datos):
   `tests/test_alert_search.py`, `test_buyer_detail_work_alert.py`,
   `test_buyer_phone_routes.py`, `test_alert_duplicates.py`, `test_alert_reserve.py`,
   `test_alerts_pagination.py`, `test_buyer_export.py`, `test_agent_lists_by_company.py`,
   `test_profile_required.py`, `test_alert_assignment.py`, `test_alert_assignment_routes.py`,
   `test_unified_view_*.py`, `test_company_isolation.py`, `test_offboarding_handover.py`.

4. **Documentación**: completar la sección `## Estado` de este plan y una línea
   en `PLAN_FICHA_COMPRADOR_CONSULTA.md` si describe la regla de acceso.

## Fuera de alcance

- No se añade columna nueva ni migración.
- No se toca el admin ni la pestaña de compradores de resultados comerciales.
- Datos de producción: consulta opcional, aparte, para quitar `created_by` al
  usuario afectado. Con la regla nueva no es necesaria.

## Cómo ejecutar los tests

Docker no está disponible en este WSL ahora mismo. Los tests con SQLite en
memoria corren en local:

    cd backend && python3 -m pytest tests/<archivo> -q -p no:cacheprovider -W ignore

Los que dependen de Postgres (los que usan `SessionLocal` o datos demo) fallan
en local por conexión; ignorarlos y anotarlos en el Estado.

## Estado

Implementado 2026-12-15 (sin commit).

**Archivos tocados**

- `backend/app/web/routes/alerts.py`: importa `and_` y `exists`; helpers nuevos
  `_created_by_still_counts(db, buyer_id, agent_id)` (Python, para
  `can_access_buyer`) y `_created_by_condition(current_user, agent_id)` (dos
  `EXISTS` correlacionados con `Buyer.id`, para `visible_buyers_query`).
  `can_access_buyer` obtiene el agente antes y la rama de creador pasa por el
  helper (orden admin → creador → perfil → alerta mía). Docstrings de las dos
  funciones y de `create_buyer` actualizados.
- `backend/tests/test_buyer_visibility_created_by.py` (nuevo).
- `backend/tests/test_buyer_detail_work_alert.py`:
  `test_busqueda_duplicada_vuelve_a_la_pestana_de_alertas` daba por hecho que
  Ana veía a Juan con la única alerta de Bea; ahora Ana tiene además una alerta
  suya cerrada para conservar el acceso (el test prueba el aviso de duplicado).
- `backend/tests/test_send_property.py`:
  `test_ficha_sin_alerta_propia_no_pinta_el_boton_y_rechaza` igual: el acceso
  de Ana a la ficha le llega ahora por ser la responsable del perfil
  (`BuyerSearchCriteria.agent_id`) en vez de por haberlo registrado.

**Tests nuevos** (`test_buyer_visibility_created_by.py`, 14; cada caso comprueba
que listado y ficha coinciden):

- `test_admin_que_pasa_a_agente_no_ve_compradores_repartidos[False|True]`: sin y
  con `Agent` del mismo email; antes de cambiar de rol lo ve, después no; Bea sí.
- `test_admin_que_pasa_a_agente_ve_el_comprador_si_tiene_una_alerta_suya`.
- `test_admin_que_pasa_a_agente_sin_ficha_ve_el_comprador_sin_alertas`.
- `test_agente_ve_su_comprador_con_su_busqueda_pendiente` (alerta PENDING suya).
- `test_agente_ve_su_comprador_aunque_otra_alerta_sea_de_otro_agente`.
- `test_agente_ve_su_comprador_sin_alertas` («Crear comprador»).
- `test_agente_deja_de_ver_su_comprador_si_reasignan_su_unica_alerta`: Ana deja
  de verlo; Bea abre la ficha y lo ve en el listado al pasar a IN_PROGRESS.
- `test_alertas_de_otra_empresa_tambien_cuentan`: alertas sin acotar por empresa.
- `test_admin_lo_ve_todo`.
- `test_otras_condiciones_no_cambian_perfil_asignado`.
- Extremo a extremo: `test_pestana_compradores_no_lista_al_comprador_del_ex_admin`
  (`alerts_page`, contexto `buyers`), `test_buscador_de_compradores_no_devuelve_al_comprador_del_ex_admin`
  (`search_buyers`, ruta real `GET /alerts/search-buyers`) y
  `test_ficha_del_comprador_del_ex_admin_denegada` (`buyer_detail` → 302 a `/alerts`).

Con el código anterior fallan 7 de los 14 (los que prueban «no lo ve»).

**Suite** (`cd backend && python3 -m pytest <archivos> -q -p no:cacheprovider -W ignore`):

- Lista del punto 3 + test nuevo: 235 passed, 62 skipped, 63 errors. Los 63
  errores son todos `OperationalError` de Postgres (host `db`):
  `test_buyer_export.py` (23), `test_alert_assignment_routes.py` (12),
  `test_buyer_phone_routes.py` (11), `test_company_isolation.py` (9),
  `test_alert_duplicates.py` (5), `test_agent_lists_by_company.py` (3). Los
  skipped son «Sin base de datos» / «La BD no responde».
- Suite completa `tests/`: 1186 passed, 389 skipped, 229 errors (todos
  `OperationalError` de Postgres) y 2 failed antes de los arreglos:
  `test_send_property.py::test_ficha_sin_alerta_propia_no_pinta_el_boton_y_rechaza`
  (regla nueva, arreglado) y `test_scheduler.py::test_check_automatic_reports_con_propiedad_activa`
  (ajeno: falla igual con `alerts.py` de HEAD, el mock de `db.query` se llama dos veces).

**Decisiones y dudas**

- Caso «alerta sin agente (agent_id NULL)»: la regla lo contempla
  (`agent_id IS NOT NULL` en el EXISTS de «otro agente»), pero
  `property_alerts.agent_id` es NOT NULL en el modelo y en la migración
  inicial, así que el caso no puede darse ni se puede probar con datos; queda
  anotado en el test.
- `buyer_export_service._agent_filter` (export Excel del admin, filtro por
  agentes) sigue atribuyendo el comprador al agente creador por email sin esta
  excepción: con el ex-admin convertido en agente, el export filtrado por él
  incluiría los compradores que repartió. Fuera de alcance (es del admin); si
  se quiere coherencia, aplicar la misma regla allí.
- `PLAN_FICHA_COMPRADOR_CONSULTA.md` no describe la regla de acceso: sin cambios.
