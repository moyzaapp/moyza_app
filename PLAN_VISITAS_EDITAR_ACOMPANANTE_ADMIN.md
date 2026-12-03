# Plan: el admin corrige el acompañante de una visita firmada y el PDF se actualiza con seguridad

Fecha: 2026-12-02. Decidido «lo recomendado» por el usuario.

## 1. Situación

- Los agentes de una visita quedan fijados cuando está en `signed` o `completed`
  (`LOCKED_VISIT_STATUSES`, decisión 9 de `PLAN_VISITAS_AGENTES.md`). El bloque
  «Agentes de la visita» del formulario de edición sale con candado para todos,
  incluido el admin. Si al registrar se olvidó el compañero, ya no se puede añadir.
- `update_visit` regenera el PDF automáticamente si la visita ya tenía uno, pero
  **borra el anterior antes de generar**: si la generación falla, la visita se queda
  sin ficha. `generate_visit_pdf` hace lo mismo.
- En una visita conjunta, la ficha se firma con las firmas registradas de los dos
  agentes y el principal confirma en la tablet (`agent_signatures_confirmed_*`,
  `PLAN_FIRMA_AGENTES_VISITA.md`). El PDF pone en el pie «Firmas de agentes
  confirmadas el …». Si el acompañante no tiene firma registrada, su columna sale vacía.

## 2. Decisiones (2026-12-02)

| # | Pregunta | Decisión |
|---|----------|----------|
| 1 | ¿Quién puede cambiar los agentes de una visita firmada/completada? | **Solo el admin**. Los usuarios agente siguen viendo el candado. |
| 2 | ¿Qué puede cambiar? | **El acompañante** (añadir, cambiar o quitar). El principal sigue fijo también para el admin: es el nombre que firmó el cliente. |
| 3 | ¿Requisito del acompañante nuevo? | Debe tener **firma registrada en disco** (`agent.has_signature_file`), igual que exige la confirmación en tablet. Si no, error con su nombre y no se guarda. |
| 4 | ¿Qué pasa con la confirmación de firmas (`agent_signatures_confirmed_*`)? | Si el admin cambia o quita al acompañante de una visita ya confirmada, la confirmación se **limpia** (se refería a otra pareja). Se registra en auditoría quién lo hizo y cuándo. |
| 5 | ¿PDF al editar? | **Se actualiza automáticamente**, como hoy, pero generando primero y sustituyendo solo si sale bien. La ficha nunca deja de estar disponible. Sin columna nueva ni botón «con cambios». |
| 6 | Trazabilidad en el PDF | Pie «Metadatos de validación»: «Acompañante añadido/modificado/retirado por el administrador el {fecha}» cuando lo haya hecho el admin tras la firma. Sale de la auditoría de la visita, sin migración. |
| 7 | WhatsApp | Sin cambios: envía el PDF que exista (siempre actualizado con la decisión 5). |

## 3. Diseño

### 3.1 Servicio `visit_agents.py`

- `visit_agents_locked(visit)` se mantiene (sigue significando «firmada o completada»).
- Nueva función `companion_editable_by_admin(visit, user) -> bool`: visita bloqueada y
  usuario admin.
- `resolve_visit_agents(...)` recibe un nuevo parámetro `principal_locked: bool = False`:
  si es True, el principal es `fixed_agent_id` aunque el usuario sea admin (no se lee
  `agent_id` del form). Se mantiene la validación del acompañante; además, si
  `require_companion_signature` (nuevo parámetro, por defecto False) y el acompañante
  es distinto del actual de la visita, se exige `has_signature_file` con el mensaje
  «{nombre} no tiene firma registrada. Regístrala desde Agentes o elige otro acompañante».
- `parse_visit_agents(form, request, db, property_item, visit, locked, company)`:
  - `locked` y usuario no admin → como hoy, devuelve los actuales.
  - `locked` y admin → `principal_locked=True`, `fixed_agent_id=visit.agent_id`,
    `require_companion_signature=True`.
  - No bloqueada → como hoy.
- Constante nueva de evento de auditoría: `COMPANION_CHANGED_BY_ADMIN_EVENT = "companion_changed_by_admin"`.

### 3.2 Ruta `update_visit`

- Si la visita está bloqueada, es admin y el acompañante cambia:
  - limpiar `agent_signatures_confirmed_at/_by/_ip`;
  - `log_visit_event(event_type="companion_changed_by_admin", event_data={"previous_companion_agent_id", "companion_agent_id", "action": "added"|"changed"|"removed", "by_user_id"})`
    además del `agents_updated` que ya se registra;
  - `refresh_visit_snapshots` ya se llama con los cuatro ids.
- Regeneración del PDF (visitas con `visit_sheet_filepath`): nueva función
  `replace_visit_sheet(db, visit)` en `routes/visits.py` (o un módulo pequeño
  `services/visit_sheet_files.py`) usada por `update_visit` y `generate_visit_pdf`:
  1. `filename = visit_sheet_filename(visit)`, `output_path = storage/visit_sheets/filename`.
  2. `generate_visit_sheet(...)` al nuevo path.
  3. Solo si no lanza: guardar `visit_sheet_filename/filepath/generated_at`, `db.commit()`,
     y después borrar el archivo antiguo si existe y es distinto.
  4. Si lanza: borrar el archivo nuevo a medias si quedó, dejar el anterior intacto y
     relanzar para que la ruta ponga el flash de aviso («Visita actualizada, pero no se
     pudo actualar el PDF; la ficha anterior sigue disponible»).
- Flash de éxito: «Visita actualizada y ficha PDF actualizada».

### 3.3 PDF `visit_sheet_generator.py`

- En el pie, tras la línea de confirmación: buscar en `visit.audit_logs` el último evento
  `companion_changed_by_admin` (ordenado por `timestamp`); si existe:
  «Acompañante añadido por el administrador el {fecha}» (`action=added`),
  «Acompañante modificado por el administrador el {fecha}» (`changed`),
  «Acompañante retirado por el administrador el {fecha}» (`removed`).
- Usar `getattr(visit, "audit_logs", None) or []` para que los objetos de prueba sin
  relación sigan funcionando.
- La tabla de firmas no cambia: con acompañante, tres columnas con su firma registrada.

### 3.4 Plantilla `visits/agents_fields.html` y contexto

- `_visit_agents_context` añade `"companion_editable": companion_editable_by_admin(visit, user)`
  (False en el alta).
- En `agents_fields.html`, cuando `agents_locked`:
  - admin (`companion_editable`): «Realizada por: X» fijo (texto con candado, «Fijado al
    firmar la ficha»), y debajo el mismo bloque de radios «Visita individual / Acompañado»
    con el select de acompañante, preseleccionado el actual. Nota en gris:
    «El acompañante debe tener firma registrada. Al guardar se actualizará la ficha PDF».
    Si la visita tiene confirmación de firmas, avisar: «Si cambias al acompañante, la
    confirmación de firmas del {fecha} se anula».
  - no admin: igual que hoy.
- Para no duplicar el bloque del acompañante, extraer los radios + select a un bloque
  Jinja (`{% macro %}` local o `{% set %}`) reutilizado en las dos ramas. El JS de
  `syncMode` debe seguir funcionando en ambas.
- Solo clases presentes en `app/static/css/tailwind.css` (comprobar con `grep -cF`).
  Seguir el skill `moyza-ui-ux-pro` (no usar `asimetrix-ui-ux-pro-max`).

### 3.5 Tests

- `tests/test_visit_agents.py` (unitarios de `resolve_visit_agents`): principal bloqueado
  ignora `agent_id` del form; acompañante nuevo sin firma registrada → error con nombre;
  con firma → ok; acompañante actual sin firma se conserva; quitar acompañante → None.
- Tests de ruta (patrón de `tests/test_visit_preview_edit.py` /
  `tests/test_visit_agent_signatures.py`): admin edita visita `completed` añadiendo
  acompañante con firma → guardado, evento `companion_changed_by_admin` con `action=added`,
  confirmación limpiada si existía; usuario agente envía `companion_agent_id` en visita
  bloqueada → se ignora; admin elige acompañante sin firma → flash de error y sin cambios.
- Test del PDF (`tests/test_visit_sheet_content.py`): el pie incluye «Acompañante añadido
  por el administrador el …» cuando hay evento.
- Test de la regeneración segura: con `generate_visit_sheet` parcheado para lanzar, la
  visita conserva `visit_sheet_filepath` anterior y el archivo sigue en disco; con éxito,
  el antiguo desaparece y el nuevo queda.

## 4. Fases

- [x] Fase 1 · Servicio + ruta + PDF + tests de servicio y ruta. (hecho 2026-12-02)
      Distinto a lo planeado: (a) un form del admin **sin `visit_mode`** (el bloque
      con candado de hoy) conserva los agentes; sin esto, hasta la Fase 2 guardar una
      visita conjunta completada quitaba al acompañante. La Fase 2 debe enviar siempre
      `visit_mode`. (b) Con `principal_locked` el principal no se revalida contra la
      empresa (puede estar de baja). (c) `resolve_visit_agents` recibe además
      `current_companion_agent_id`. (d) `event_data` lleva también
      `previous_agent_signatures_confirmed_at`. (e) `replace_visit_sheet` vive en
      `routes/visits.py` (con `VISIT_SHEETS_DIR`) y también deshace si falla el commit.
      Tests de ruta en `tests/test_visit_edit_companion_admin.py`.
- [x] Fase 2 · Plantilla del formulario (bloque editable para admin), comprobación en
      el navegador (escritorio y 375 px) y suite completa. (hecho 2026-12-02)
      `agents_fields.html`: macro local `companion_fields` (radios + select) usado en la
      rama editable y en la del admin con visita bloqueada; el script `syncMode` se pinta
      en las dos. En la rama del admin: «Realizada por» con candado (sin «· con X», que
      ya está en el select), radios que envían siempre `visit_mode`, el principal no se
      ofrece como acompañante (`exclude_id`), nota gris como ayuda del select y aviso
      ámbar de anulación de la confirmación (sustituye a la línea gris «Firmas
      confirmadas el …»). Los radios conservan el texto actual «Solo / Acompañado» (el
      plan decía «Visita individual»). La nota gris va dentro del bloque del acompañante,
      así que solo se ve con «Acompañado». Probado en Chromium a 1100 y 375 px sin
      desbordamiento y guardado real: acompañante añadido, confirmación limpiada, PDF
      regenerado con el pie «Acompañante añadido por el administrador el …».

## 5. Notas de ejecución

- No tocar archivos sin commitear de otros trabajos (reserva de compradores en
  `constants.py`, `property_alert.py`, `alerts/*`, `ui_macros.html`, etc.).
- El usuario commitea; no usar git add/commit/stash/checkout.
- Backend en Docker: `docker restart moyza_backend` tras cambiar Python; listo cuando
  `curl -s -o /dev/null -w '%{http_code}' http://localhost:8000/login` devuelve 405.
- Tests: `docker exec moyza_backend python -m pytest tests/<archivo> -q -p no:warnings`.
  Fallos conocidos ajenos: `test_property_review_service.py` (2), `test_alerts_pagination.py`
  (1, cambio ajeno), `test_alert_assignment_routes::test_agente_no_puede_elegir_agente`.

Ajuste posterior (2026-12-03): `resolve_visit_agents` recibe `signing_agent_id` y rechaza como
acompañante a quien firma la ficha aunque la visita no tenga principal registrado (visitas antiguas:
el captador); el select del admin excluye a `visit.signing_agent`. El paso de finalizar en la tablet
sigue generando el primer PDF directamente: no hay ficha anterior que proteger y corre dentro de la
transacción que completa la visita, así que no usa `replace_visit_sheet`.
