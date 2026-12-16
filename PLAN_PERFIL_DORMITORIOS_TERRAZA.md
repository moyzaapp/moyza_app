# Plan: dormitorios obligatorios (mín. o máx.) y filtro opcional de terraza en el perfil del comprador

Fecha: 2026-12-16. Decidido «lo recomendado» por el usuario.

## 1. Situación

- El perfil de búsqueda tiene «Dormitorios mín.» (opcional) y «Dormitorios máx.» (obligatorio
  desde PLAN_PERFIL_ZONAS.md fase B, dentro de los datos mínimos del perfil). El cruce
  (`buyer_matching._matching_filters` y su réplica `criteria_matches_property`) aplica
  `num_dormitorios >= mín` y `<= máx`. Funciona bien, pero los agentes escriben «3» solo en
  el campo obligatorio (máximo) y ven pisos de 1 y 2 dormitorios.
- El filtro de garaje (commit 0a1f626, `PLAN` en `tests/test_profile_garage.py`) es el modelo
  a copiar para la terraza: columna Boolean nullable en `buyer_search_criteria`, clase de
  preferencia en constants, `parse_*`/`*_value` en buyer_matching, select en el formulario,
  chip en la ficha del comprador y resumen del perfil.
- La propiedad ya tiene `num_terrazas` (SmallInteger, del CRM; en local 11 de 37 sin dato).

## 2. Decisiones (2026-12-16)

| # | Pregunta | Decisión |
|---|----------|----------|
| 1 | ¿Qué es obligatorio en dormitorios? | **Al menos uno de los dos** (mín. o máx.). Los dos juntos = rango; iguales = exacto. |
| 2 | ¿Perfiles antiguos? | No cambian: los que tienen solo máximo (o solo mínimo) siguen completos. La regla antigua (perfiles previos al corte de fase B) no se toca. |
| 3 | ¿Etiqueta del mínimo del perfil? | «dormitorios» en lugar de «dormitorios máximos» en los mensajes «Falta: …» y en los textos de ayuda «Datos mínimos: …». |
| 4 | Terraza | Filtro opcional «Terraza»: Indiferente (por defecto) / Con terraza. Cruza con `num_terrazas >= 1`; sin dato o 0 = sin terraza (igual que el garaje). Sin opción «sin terraza». |
| 5 | Migración | Columna `terrace` Boolean nullable en `buyer_search_criteria`. |

## 3. Diseño

### 3.1 Dormitorios: regla y formulario

- `buyer_matching.PROFILE_MINIMUM_LABELS`: «dormitorios máximos» → «dormitorios».
- `missing_profile_fields`: en la regla nueva falta «dormitorios» solo si `min_bedrooms is None
  and max_bedrooms is None`. Docstring del módulo y de la función actualizados.
- `apply_profile` / validación: si se envían los dos y mín > máx, error «El mínimo de dormitorios
  no puede ser mayor que el máximo» (comprobar cómo se devuelven hoy los errores de precio
  mín > máx, si existe, y seguir ese patrón; si no existe, añadirlo igual para precio NO, solo
  dormitorios).
- `components/search_profile_form.html`: los dos campos bajo un título de grupo «Dormitorios»
  con asterisco de grupo (`data-profile-mark`, como el de población) y ayuda «Al menos uno:
  mín. (desde) o máx. (hasta)». Los inputs se llaman igual (`min_bedrooms`, `max_bedrooms`),
  etiquetas «Mín.» y «Máx.». Ninguno lleva `required` ni `data-profile-min`.
- `static/js/search-profile.js`: nuevo grupo `[data-bedrooms-min]` que, mientras se exigen
  mínimos, está incompleto si los dos inputs están vacíos: mostrar error bajo el grupo
  («Indica al menos el mínimo o el máximo de dormitorios») y bloquear el envío igual que
  hace hoy con población/tipos (`showError`/`showTypesError` como referencia). Actualizar el
  comentario de cabecera (tipo, precio máximo y dormitorios).
- Textos «Datos mínimos: tipo, precio máximo, dormitorios máximos, población…» en plantillas
  y servicios: buscar «dormitorios máximos» en `app/` y cambiar a «dormitorios».

### 3.2 Terraza

- `core/constants.py`: `TerracePreference` (ANY "", YES "yes", `choices()` → Indiferente / Con
  terraza), copia de `GaragePreference`. Registrar en `template_env.py` como el garaje.
- `models/buyer_search_criteria.py`: `terrace = Column(Boolean, nullable=True)` con comentario.
- Migración `y1z2a3b4c5d6_criteria_terrace.py`, `down_revision = 'x0y1z2a3b4c5'`.
- `buyer_matching`: `parse_terrace`, `terrace_value`, parámetro `terrace` en `apply_profile`,
  filtro `Property.num_terrazas >= 1` en `_matching_filters` cuando `criteria.terrace is True`,
  réplica en `criteria_matches_property`, «con terraza» en el resumen del perfil
  (`profile_summary` o equivalente, después de «con garaje»). Docstring del módulo.
- `routes/alerts.py`: `terrace` en `PROFILE_TEXT_FIELDS`, en los dos endpoints de perfil
  (`Form(None)`) y en las llamadas a `apply_profile`.
- `components/search_profile_form.html`: select «Terraza» junto al de garaje
  (`ui.select("terrace", "Terraza", TerracePreference.choices(), …)`), misma rejilla.
- `buyers/detail.html`: chip «Con terraza» junto al de garaje.
- Solo clases presentes en `app/static/css/tailwind.css` (`grep -cF`). Skill `moyza-ui-ux-pro`.

### 3.3 Tests

- `tests/test_profile_required.py` / `test_profile_location.py` / donde se pruebe
  `missing_profile_fields`: solo mín. → completo; solo máx. → completo; ninguno → falta
  «dormitorios»; mensajes con la etiqueta nueva. Validación mín > máx.
- Nuevo `tests/test_profile_terrace.py` copiando `tests/test_profile_garage.py`: parse/value,
  filtro SQL y réplica Python (`criteria_matches_property`) con `num_terrazas` None/0/1/2,
  resumen, guardado por las rutas, chip en la ficha.
- `tests/test_criteria_matches_property.py` (test cruzado SQL vs Python) sigue pasando.
- JS: comprobar en navegador (Chromium headless, 1100 px y 375 px) el formulario de
  «Crear búsqueda» de un comprador: asterisco del grupo, error al enviar sin dormitorios,
  envío correcto con solo mín., select de terraza. Capturas en el scratchpad.

## 4. Fases

- [x] Fase 1 · Dormitorios: regla, formulario, JS, textos, tests. (hecho 2026-12-16)
      Notas: no había validación mín. > máx. de precio que copiar; se añadió solo la de
      dormitorios como `buyer_matching.bedrooms_range_error(min, max)` (constante
      `BEDROOMS_RANGE_ERROR`) con los valores crudos del formulario, en las tres rutas que
      guardan el perfil (paso Perfil, «Contactado» y `/buyers/{id}/search-criteria`; en esta
      última también en Alquiler). Mensaje en flash, sin validación en el JS. Grupo del
      formulario: `<fieldset data-bedrooms-min data-bedrooms-error>` con aviso
      `{prefix}BedroomsError` y ayuda `{prefix}BedroomsHelp` (solo cuando hay mínimos).
- [x] Fase 2 · Terraza: migración, modelo, cruce, formularios, ficha, tests, comprobación en
      navegador y suite completa. (hecho 2026-12-16)
      Notas: había una TERCERA réplica del cruce, `property_review_audit_service.reasons_not_matching`
      (motivo «Terraza: el perfil la pide…»), actualizada también. Garaje y Terraza van
      juntos en una rejilla de dos columnas. El chip de la ficha sale de `criteria_parts` y
      se lee «con terraza» en minúscula, como «con garaje». Comprobación en navegador con
      datos temporales (comprador, alerta y logs de actividad borrados después). Suite
      completa: 1827 passed, 7 skipped, 1 deselected (los 2 fallos conocidos de
      `test_property_review_service.py` no aparecieron).

## 5. Notas de ejecución

- El usuario commitea; no usar git add/commit/stash/checkout/reset/mv.
- Migración en local: `alembic upgrade head` falla por una fila ajena (`q3c4p5t6a7b8`);
  aplicar con `docker exec moyza_backend alembic upgrade x0y1z2a3b4c5:y1z2a3b4c5d6 --sql |
  docker exec -i moyza_db psql -U dev -d moyza`. Producción: `alembic upgrade head`.
- Backend en Docker sin autoreload: `docker restart moyza_backend` tras cambiar Python
  (plantillas y JS estático sí se sirven al vuelo; si el JS se cachea, recargar sin caché).
  Listo cuando `curl -s -o /dev/null -w '%{http_code}' http://localhost:8000/login` = 405.
- Tests: `docker exec moyza_backend python -m pytest tests/<archivo> -q -p no:warnings`.
  Suite completa (~2-4 min): `… pytest tests -q -p no:warnings --deselect
  tests/test_alert_assignment_routes.py::test_agente_no_puede_elegir_agente
  --ignore=tests/test_scheduler.py`. Fallos conocidos ajenos: `test_property_review_service.py` (2).
- No ejecutar `scripts/seed_demo_data.py`; nada de ETL ni `.env*`.
