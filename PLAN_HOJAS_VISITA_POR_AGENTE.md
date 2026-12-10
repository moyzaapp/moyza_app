# Plan: hojas de visita por agente, de cualquier empresa

Fecha: 2026-12-02. Rama `63-agregar-moes`. Continuación de `PLAN_VISITAS_OTRA_EMPRESA.md`
(empresa de la visita) y `PLAN_LISTAS_AGENTES_POR_EMPRESA.md` §3-2 (contactos por agente).

## 1. Problema

«Hojas de visita» (Rendimiento, lupa de trazabilidad, Inicio) cuenta las visitas en las que el
agente participó (principal o acompañante) **registradas en la empresa del servicio**
(`PerformanceReportService._visits_query` → `scope_visits(visits_for_agent(...))`). Una visita
registrada en MOYZA con un acompañante que solo está en MOES PREMIUM no le cuenta en ningún
sitio: en Rendimiento de MOYZA no es agente de la empresa y en el de MOES la visita se filtra
fuera. Lo mismo al revés. Además los snapshots congelados (semana, mes, año) no se recalculan si
después se cambian los agentes de una visita.

## 2. Decisiones (usuario, 2026-12-02)

- **D1** Las hojas de visita de un agente son **todas** las visitas en las que participó, de
  cualquier empresa, como ya ocurre con los contactos (`AGENT_WIDE_INDICATORS`). Un agente de
  MOYZA suma las que hizo con alguien de MOES y viceversa.
- **D2** La vista unificada del agente (dos empresas) cuenta cada visita **una vez**, como los
  contactos (`sum_company_metrics`).
- **D3** El KPI de equipo «Hojas de visita» del Inicio del admin (`_company_visit_count`) sigue
  siendo «visitas registradas en la empresa, cada una una vez». Los números **por agente** del
  Inicio (ranking/tabla del equipo, tendencia semanal, última actividad) pasan a cualquier
  empresa (D1).
- **D4** Los snapshots ya congelados (noviembre 2026 y anteriores, semanas y año si lo hubiera)
  se recalculan con la nueva regla en la migración, para que el cambio tenga efecto en
  producción con el `alembic upgrade head` habitual. Solo cambia la columna `hojas_visita`; las
  notas y el resto de métricas se conservan.
- **D5** Al cambiar los agentes de una visita (editar, quitar acompañante) o borrarla, se
  recalculan las `hojas_visita` de los snapshots congelados que contienen su `created_at`,
  para los agentes afectados (antes y después), como `refresh_closings_snapshot`.
- **D6** La lupa (`indicator_rows`, `hojas_visita`) lista las visitas de cualquier empresa y
  marca la empresa de la visita cuando no es la activa («Registrada en MOES PREMIUM»), además
  de la marca que ya existe para la propiedad de otra empresa.
- No cambia: la lista de visitas, la ficha, el PDF ni la regla de visibilidad
  (`scope_visible_visits`).

## 3. Diseño

### 3.1 Servicio (`app/services/performance_report_service.py`)

- `_visits_query`: quitar `scope_visits(...)`; queda `visits_for_agent(query, agent_id)` con el
  rango de `created_at`. Actualizar el docstring y el módulo (cabecera: «hojas de visita, de
  las visitas registradas en ella» → por agente, cualquier empresa).
- `sum_company_metrics`: `hojas_visita` se toma **una vez** siempre (max de los snapshots
  congelados si hay; si no, el vivo), sin depender de `contacts_all_companies`, porque la
  migración (D4) deja todos los snapshots congelados con la nueva regla. Documentarlo en el
  docstring; constante p. ej. `AGENT_WIDE_ONCE_KEYS = AGENT_WIDE_METRIC_KEYS + ("hojas_visita",)`.
- `indicator_rows` (`hojas_visita`): añadir `"visit_company": nombre de visit.company si
  visit.company_id != self.company_id, si no None` (D6). Comprobar cómo lo pinta la plantilla
  de la lupa (`metric_detail`) para `property_company` y repetir el patrón.
- Texto de `indicator_explanation` («registradas en {brand}») → «de cualquier empresa».
- Nueva `refresh_visits_snapshot(db, agent_ids, created_at)` (o método sin empresa como
  `freeze_all_for_period` cuando `company_id is None`): para cada snapshot congelado de esos
  agentes, en cualquier empresa, cuyo `[period_start, period_end]` contenga `created_at`,
  recalcular `hojas_visita` con `_visits_query` y guardar. Mirar `refresh_closings_snapshot`
  para el patrón y reutilizar lo que sirva.

### 3.2 Migración `alembic/versions/u7v8w9x0y1z2_visits_any_company_snapshots.py`

- `down_revision = 't6u7v8w9x0y1'` (cabeza de la rama). Solo datos:

  ```sql
  UPDATE agent_performance_reports r
  SET hojas_visita = (
      SELECT count(*) FROM property_visits v
      WHERE (v.agent_id = r.agent_id OR v.companion_agent_id = r.agent_id)
        AND v.created_at >= r.period_start AND v.created_at <= r.period_end
  )
  WHERE r.is_locked;
  ```

  Downgrade: la misma consulta con `AND v.company_id = r.company_id`. Comprobar que el rango
  coincide con `_visits_query` (`>=` y `<=`) y el tipo de `period_end`.
- En local la base tiene la fila ajena `q3c4p5t6a7b8`: aplicar con
  `alembic upgrade t6u7v8w9x0y1:head --sql | psql` (y downgrade igual) como en
  `PLAN_ALERTA_AGENTE_SIN_COLA.md`. Probar con un snapshot congelado y una visita de otra
  empresa con acompañante: upgrade, downgrade, upgrade.

### 3.3 Rutas de visitas (`app/web/routes/visits.py`)

- Editar visita (`parse_visit_agents` ~L1489, donde `previous_agents != (agent_id,
  companion_agent_id)`), quitar acompañante (~L1374) y borrar visita (si existe la ruta):
  llamar a `refresh_visits_snapshot` con la unión de agentes anteriores y nuevos y el
  `created_at` de la visita, tras el commit.

### 3.4 Inicio (`app/services/dashboard_service.py`)

- `_visit_counts` (por agente): quitar el filtro de empresa (D3). Revisar la tendencia semanal
  (~L745) y la última actividad (~L1131): mismo criterio por agente. `_company_visit_count`
  (equipo) no cambia. Actualizar comentarios.

### 3.5 Tests

- `tests/test_visits_cross_company.py` y `tests/test_visit_agents.py`: el acompañante de la
  otra empresa suma 1 en su empresa; el principal suma 1 en la suya; en la unificada cada uno
  cuenta la visita una vez. Ajustar las aserciones que hoy afirman lo contrario.
- `tests/test_performance_service.py`: `sum_company_metrics` con dos snapshots → `hojas_visita`
  una vez; `refresh_visits_snapshot` recalcula el snapshot congelado del mes al cambiar el
  acompañante (antes y después) y al borrar.
- `tests/test_indicator_rows.py` / `tests/test_metric_detail.py`: fila de visita de otra empresa
  con `visit_company`; `len(filas) == número`.
- `tests/test_dashboard_service.py`: por agente cualquier empresa; equipo por empresa.
- Ruta: editar la visita cambiando el acompañante con el mes congelado → el snapshot cambia.
- Deseleccionar los fallos ajenos conocidos (`test_agente_no_puede_elegir_agente`,
  `test_admin_home_kpis_equipo_cumplimiento_y_atencion`); ignorar `test_scheduler.py`.

### 3.6 Documentación

- `MULTIEMPRESA_MOYZA_MOES.md` §15: nueva subsección (`alembic upgrade head` recalcula los
  snapshots + reinicio). Nota en `PLAN_VISITAS_OTRA_EMPRESA.md` «Estado» remitiendo aquí.

## 4. Fases

1. Servicio + migración + rutas + Inicio + tests (un agente).
2. Revisión del diff y suite completa.

### Estado

- [x] Fase 1 (2026-12-02)
- [x] Fase 2 (2026-12-02): diff revisado sin defectos (servicio, migración, rutas, Inicio, lupa y tests). Suite completa: 1573 pasan, 7 saltados (falta `pypdf` en el contenedor), 2 deseleccionados conocidos, `test_scheduler` ignorado. Fallan 2 de `test_property_review_service.py` (`test_recordatorio_a_las_48h_habiles_y_solo_uno`, `test_pending_for_agent_y_counts_for_admin_por_empresa`): son de la funcionalidad de revisión de propiedades sin commitear, cuentan por empresa sin aislarse de las 36 revisiones reales de la base local; no tienen relación con este cambio.

Fase 1, hecho:

- `performance_report_service.py`: `_visits_query` sin `scope_visits` (por agente, cualquier
  empresa; ya no necesita `company_id`). Nueva constante `AGENT_WIDE_ONCE_KEYS`
  (`AGENT_WIDE_METRIC_KEYS + ("hojas_visita",)`); `sum_company_metrics` toma `hojas_visita`
  una vez siempre: el mayor de los snapshots congelados (nuevos o antiguos, sin mirar
  `contacts_all_companies`) o, si no hay, el vivo. Las claves que no vienen en las partes no
  se añaden. `_row_dict` de `hojas_visita` añade `company_name` (para el CSV),
  `visit_company` (empresa de la visita si no es la del servicio) y `visit_visible` (la
  empresa del servicio puede abrirla: es suya o la propiedad es suya, misma regla que
  `visible_visit_clause`). Regla de la lupa: «registradas en cualquier empresa, a propiedades
  de cualquier empresa… Las registradas fuera de {empresa} cuentan también aquí y llevan su
  distintivo». Nueva `refresh_visits_snapshot(agent_ids, created_at)`: método que no exige
  empresa; recalcula `hojas_visita` (y `updated_at`) de los snapshots congelados de esos
  agentes en todas las empresas y en semana, mes y año cuyo `[period_start, period_end]`
  contenga la fecha; un conteo por agente y período. Docstrings y cabecera del módulo.
- Migración `u7v8w9x0y1z2_visits_any_company_snapshots.py` (sobre `t6u7v8w9x0y1`), solo
  datos: el `UPDATE` de §3.2 (upgrade sin filtro de empresa; downgrade con
  `v.company_id = r.company_id`). `period_start`/`period_end`/`created_at` son `timestamp
  without time zone` y el rango `>=`/`<=` coincide con `_visits_query`.
- `visits.py`: helper `refresh_visit_snapshots(db, agent_ids, created_at, visit_id)` (tras el
  commit; si falla, rollback y log, la visita ya está guardada). Se llama en editar visita
  (solo si cambian los agentes, con los de antes y después), quitar acompañante (principal +
  el quitado) y borrar visita (`POST /visits/delete`, agentes y fecha leídos antes del
  borrado).
- `dashboard_service.py`: `_visit_counts`, `_weekly_visits` y `last_activity_by_agent` sin
  filtro de empresa (D3); `_company_visit_count` sin cambios. Docstring del módulo y de
  `team_metrics`.
- Lupa (`_metric_detail.html`): en la celda del visitante, «Registrada en» + `ui.company_badge`
  (title «Registrada en {empresa}»), mismo patrón que la alerta de otra empresa; el distintivo
  de la propiedad no se repite si es la misma empresa que la visita; en «Ficha», si
  `visit_visible` es falso, «Desde {empresa}» sin enlace (ni PDF ni «Ver en Visitas», que
  fallarían desde la empresa activa). Solo clases ya compiladas.
- Tests: `test_visits_cross_company.py` (cada agente suma en su empresa, KPI de equipo por
  empresa, vista unificada una vez, lupa en las dos empresas con `visit_company` /
  `visit_visible` y CSV, plantilla con «Registrada en»/«Desde MOYZA», y rutas editar
  acompañante / quitar acompañante / borrar con el mes congelado), `test_visit_agents.py`
  (acompañante solo de MOYZA en visita de MOES), `test_performance_service.py` (congelar con
  la regla nueva + suma una vez; `refresh_visits_snapshot` semana/mes/año en las dos empresas,
  abril y snapshot sin congelar intactos, borrado), `test_agent_lists_by_company.py`
  (`sum_company_metrics` unitario), `test_dashboard_service.py` (por agente de cualquier
  empresa, equipo por empresa, unificada), `test_indicator_rows.py` (esperado 3 en vez de 2;
  MOES = MOYZA para contactos y hojas de visita; filas con `visit_company`),
  `test_visit_external_services.py` (aserciones que afirmaban lo contrario).
- Migración probada en local con un snapshot congelado de junio de 2025 para un agente de
  MOYZA y otro de MOES y una visita de MOES con el de MOYZA de acompañante en el último
  segundo del mes: upgrade (MOYZA 0 → 1, notas y `updated_at` intactos), downgrade (1 → 0) y
  upgrade (0 → 1). Aplicada con el SQL offline (`alembic upgrade t6u7v8w9x0y1:u7v8w9x0y1z2
  --sql` y `downgrade u7v8w9x0y1z2:t6u7v8w9x0y1 --sql` | psql) por la fila ajena
  `q3c4p5t6a7b8`. Datos temporales borrados; la base local queda en `u7v8w9x0y1z2`. En los
  snapshots reales locales cambiaron tres: los de un agente en las dos empresas (noviembre,
  1 → 2 en cada una) y una semana de octubre de un agente en MOES (0 → 2).
- Tests: los 11 archivos indicados pasan (243 passed, 3 skipped porque falta `pypdf` en el contenedor, sin
  el fallo ajeno `test_admin_home_kpis_equipo_cumplimiento_y_atencion`); también
  `test_visit_preview_edit.py` y `test_visit_external.py` (rutas de editar y borrar).

Desviaciones y decisiones de implementación:

- `refresh_visits_snapshot` es un método de `PerformanceReportService` que funciona sin
  `company_id` (`PerformanceReportService(db).refresh_visits_snapshot(...)`), no una función
  suelta.
- Además de lo previsto, el CSV de la lupa lleva la columna «Empresa» (como contactos) y la
  columna «Ficha» va vacía si la empresa activa no puede abrir la visita.
- `sum_company_metrics` usa para `hojas_visita` cualquier snapshot congelado
  (`SOURCE_SNAPSHOT` y `SOURCE_SNAPSHOT_COMPANY`), no solo los nuevos: tras la migración
  todos siguen la regla por agente.
- MULTIEMPRESA_MOYZA_MOES.md: además de la subsección de §15, una línea en §22 y otra en §23
  remitiendo a ella (decían que la métrica iba por empresa de la visita).

### Nota 2026-12-09: solo cuentan las hojas firmadas

PLAN_SEIS_CAMBIOS_DICIEMBRE.md §E (hojas de visita en borrador): desde ese cambio las hojas
de visita **solo cuentan si están firmadas** (`visit_status` `signed` o `completed`,
`VisitStatus.COUNTED`). El filtro es `company_scope.counted_visits_filter()` y se aplica en
`PerformanceReportService._visits_query` (contador, lupa y `refresh_visits_snapshot`) y en
`DashboardService._visit_counts`, `_weekly_visits` y `_company_visit_count` (KPI de equipo), y
en el feed del Inicio. La regla por agente y de cualquier empresa (D1, D3) no cambia; la fecha
sigue siendo `created_at`.

- Snapshots: los ya congelados no se recalculan en bloque; si incluían borradores, se corrigen
  solos al recalcularse (editar agentes, quitar acompañante, borrar o **firmar** la visita).
  Nuevo disparador de D5: al guardar la firma del cliente
  (`api/v1/endpoints/visits.py`, `_after_signature`) se recalculan los snapshots que contienen
  el `created_at` de la visita, porque un borrador de una semana ya congelada empieza a contar
  al firmarse.
- La migración `u7v8w9x0y1z2` contó todos los estados; no se toca (era la regla de entonces).
