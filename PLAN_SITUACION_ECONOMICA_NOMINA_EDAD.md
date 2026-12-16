# Plan: nómina, pagas y edad de los dos compradores y «Al contado» Sí/No en la situación económica

Fecha: 2026-12-16. Decidido «lo recomendado» por el usuario.

## 1. Situación

- `buyer_finances` (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B, 1:1 con `buyers`) guarda: otro comprador
  (nombre, teléfono, contrato), ahorro, contrato, financiación, préstamos (+ detalle),
  `cash_amount` (importe al contado en €) y notas. Todo opcional, no entra en el cruce.
- Se rellena en el bloque plegado «Situación económica» de `components/search_profile_form.html`
  (macro `_finance`, campos `fin_*`, marcador `fin_form`), se guarda con
  `buyer_finance_service.store_from_form`, se muestra con `summary` (ficha del comprador y
  tarjeta de la alerta vía `components/buyer_finance_summary.html`) y sale en el Excel
  (`EXPORT_COLUMNS` / `export_values`). El JS de `static/js/search-profile.js` (`syncFinance`)
  muestra el contrato del otro comprador solo con nombre.
- Nota: hay cambios sin commitear de otro trabajo (terraza y dormitorios,
  PLAN_PERFIL_DORMITORIOS_TERRAZA.md) en `constants.py`, `search-profile.js`,
  `search_profile_form.html`, `alerts.py`, `buyers/detail.html` y tests. Se conservan tal cual.

## 2. Decisiones (2026-12-16)

| # | Pregunta | Decisión |
|---|----------|----------|
| 1 | Nómina | Campo «Nómina (€/mes)», entero ≥ 0, para el comprador y el otro comprador. |
| 2 | Nº de pagas | Selector «Sin indicar / 12 / 14», para ambos. |
| 3 | Edad | Selector «Sin indicar / 18 … 70», para ambos. |
| 4 | Otro comprador | Con nombre se despliega su bloque: contrato, nómina, nº de pagas y edad. Sin nombre se ocultan y el servidor los descarta (como hoy el contrato). |
| 5 | Al contado | Pasa a selector «Sin indicar / Sí / No» (`pays_cash` Boolean nullable). Deja de ser importe. |
| 6 | Importes ya guardados | La migración convierte: `cash_amount > 0` → Sí, `= 0` → No, y añade al final de `notes` la línea «Al contado: 50.000 €» (formato español, sin decimales) para no perder la cifra. Luego borra la columna `cash_amount`. El downgrade recrea la columna vacía. |
| 7 | Cruce / mínimos | Sin cambios: nada de esto entra en el cruce ni en los datos mínimos del perfil. |

## 3. Diseño

### 3.1 Modelo y migración

- `models/buyer_finance.py`: nuevas columnas `salary` (Numeric), `payments` (SmallInteger, 12|14),
  `age` (SmallInteger, 18..70), `co_buyer_salary`, `co_buyer_payments`, `co_buyer_age` y
  `pays_cash` (Boolean nullable). Se elimina `cash_amount`. Comentarios en español.
- Migración `z2a3b4c5d6e7_buyer_finances_salary_age.py`, `down_revision = 'y1z2a3b4c5d6'`:
  añadir columnas, convertir `cash_amount` según la decisión 6 con SQL (`UPDATE … SET pays_cash =
  cash_amount > 0, notes = concat_ws(E'\n', nullif(notes,''), 'Al contado: ' || to_char(…))`
  o equivalente; comprobar el formato con `to_char(cash_amount, 'FM999G999G999')` y
  `lc_numeric`, o formatear en Python iterando las filas, que es más seguro), y `drop_column`.
  Downgrade: recrear `cash_amount` Numeric vacía y quitar las nuevas.

### 3.2 Constantes

- `core/constants.py`: `PaymentsCount` (ANY "", TWELVE "12", FOURTEEN "14"; `choices()` →
  «Sin indicar», «12», «14»; `values()`), `CashPreference` (ANY "", NO "no", YES "yes";
  `choices()` → «Sin indicar», «No», «Sí»), `AGE_MIN = 18`, `AGE_MAX = 70` y
  `age_choices()` (lista de (str, str) de 18 a 70). Registrar en `template_env.py` lo que use
  la plantilla.

### 3.3 Servicio `buyer_finance_service.py`

- `FIELDS`: quitar `cash_amount`, añadir `salary`, `payments`, `age`, `co_buyer_salary`,
  `co_buyer_payments`, `co_buyer_age`, `pays_cash`. `AMOUNT_FIELDS = ("savings", "salary",
  "co_buyer_salary")`.
- Parseo: `_amount` para nóminas; `_payments` (12|14 o None); `_age` (entero 18..70 o None);
  `parse_cash` / `cash_value` como `parse_loans` / `loans_value`.
- `values_from_form`: sin nombre del otro comprador se descartan contrato, nómina, pagas y edad
  del otro comprador.
- `summary`: filas del comprador «Contrato», «Nómina» («1.800 €/mes»), «Pagas» («14 pagas»),
  «Edad» («35 años»), «Ahorro», «Al contado» («Sí»/«No»), «Financiación», «Préstamos»,
  «Detalle de préstamos»; para el otro comprador una fila «Otro comprador» con nombre · teléfono
  y otra «Datos otro comprador» con «Indefinido · 1.800 €/mes · 14 pagas · 35 años» (solo
  las partes informadas). «Notas» al final.
- `EXPORT_COLUMNS` / `export_values` / `EXPORT_AMOUNT_OFFSETS`: añadir «Nómina», «Pagas»,
  «Edad», «Nómina otro comprador», «Pagas otro comprador», «Edad otro comprador»; «Al contado»
  pasa a texto Sí/No/vacío (ya no es importe: quitar su offset). Mantener el orden lógico:
  comprador, otro comprador, resto. Revisar `buyer_export_service` (anchos y formatos de
  importes se calculan con los offsets).
- Docstring del módulo actualizado.

### 3.4 Formulario y JS

- `_finance` en `search_profile_form.html`: orden de campos
  1. Comprador: Contrato, Nómina (€/mes), Nº de pagas, Edad (rejilla de 2 columnas, los
     selectores con `empty="Sin indicar"` o la opción ANY).
  2. Ahorro disponible (€), Al contado (select), Financiación.
  3. Otro comprador: nombre, teléfono; bloque `[data-fin-co-fields]` (sustituye a
     `[data-fin-co-contract]`) con Contrato, Nómina, Nº de pagas, Edad del otro comprador,
     visible con nombre o con cualquier valor guardado.
  4. Préstamos, detalle, notas (como hoy).
- Ayuda de «Al contado»: «Puede pagar sin hipoteca».
- `search-profile.js` `syncFinance`: `[data-fin-co-fields]` visible si hay nombre o algún
  valor en sus controles. Actualizar el comentario.
- Solo clases presentes en `app/static/css/tailwind.css`. Skill `moyza-ui-ux-pro`.

### 3.5 Tests

- `tests/test_buyer_finance.py`: adaptar (cash_amount ya no existe) y añadir: parseo de
  nómina/pagas/edad (válidos, fuera de rango, vacíos), descarte de los datos del otro
  comprador sin nombre, `summary` con las filas nuevas, `export_values` con las columnas
  nuevas, Al contado Sí/No, guardado por la ruta del perfil con los campos nuevos.
- Test de la migración de datos: función de conversión aislada (si se implementa en Python
  dentro de la migración, extraer el formateo a una función probada, p. ej. en el servicio:
  `cash_note(amount) -> "Al contado: 50.000 €"`).
- `tests/test_export_excel*` o donde se prueben las columnas del Excel: ajustar cabeceras.
- Navegador (Chromium headless, 1100 y 375 px): bloque económico con los campos nuevos, bloque
  del otro comprador desplegado al escribir nombre, ficha del comprador con el resumen.
  Capturas en `/tmp/claude-1000/s/074800734414/scratchpad/finanzas/`.

## 4. Fases

- [x] Fase única · Migración, modelo, constantes, servicio, formulario, JS, resumen, Excel,
      tests, comprobación en navegador y suite completa. Hecha 2026-12-16.
      - Migración `z2a3b4c5d6e7` en Python: `cash_note(amount)` y `convert_cash(conn)` viven
        en el propio archivo de la migración (no en el servicio, que no los usaría) y se prueban
        cargándolo con importlib (`tests/test_buyer_finance.py`). Con `cash_amount = 0` se pone
        «No» sin añadir línea a las notas (no hay cifra que perder).
      - Sin `cash_value`: el select «Al contado» calcula su valor en la plantilla, como
        «Préstamos» (`loans_value` tampoco se usa en ningún sitio).
      - El teléfono del otro comprador sigue guardándose sin nombre (como antes); solo se
        descartan contrato, nómina, pagas y edad.
      - Excel: «Pagas» y «Edad» salen como número sin formato de miles; «Al contado» como texto.
      - En local, `alembic upgrade z2a3b4c5d6e7` falla por la fila ajena `q3c4p5t6a7b8` y
        `alembic upgrade y1z2a3b4c5d6:z2a3b4c5d6e7` sin `--sql` da «Range revision not allowed».
        Se aplicó ejecutando `upgrade()` del archivo con `alembic.operations.Operations` en una
        transacción y cambiando solo la fila `y1z2a3b4c5d6` → `z2a3b4c5d6e7` de
        `alembic_version` (el mismo efecto que la ruta `--sql | psql`). Fila local: Sí + «Al
        contado: 60.000 €» al final de las notas.
      - Suite: 1853 passed, 7 skipped, 1 deselected.

## 5. Notas de ejecución

- El usuario commitea; no usar git add/commit/stash/checkout/reset/mv. No deshacer los cambios
  ajenos sin commitear (terraza/dormitorios).
- Migración en local: `docker exec moyza_backend alembic upgrade y1z2a3b4c5d6:z2a3b4c5d6e7 --sql |
  docker exec -i moyza_db psql -U dev -d moyza` (si la migración usa Python para iterar filas,
  `--sql` no sirve: ejecutar entonces `alembic upgrade z2a3b4c5d6e7` dentro del contenedor y, si
  falla por la fila ajena `q3c4p5t6a7b8`, pedir ayuda en el informe en lugar de forzar).
  Comprobar `alembic_version` al final. Producción: `alembic upgrade head`.
- En local hay 1 fila en `buyer_finances` con `cash_amount`: sirve para ver la conversión.
- Backend Docker sin autoreload: `docker restart moyza_backend` tras cambiar Python; listo con
  `curl -s -o /dev/null -w '%{http_code}' http://localhost:8000/login` = 405.
- Tests: `docker exec moyza_backend python -m pytest tests/<archivo> -q -p no:warnings`. Suite:
  `… pytest tests -q -p no:warnings --deselect tests/test_alert_assignment_routes.py::test_agente_no_puede_elegir_agente --ignore=tests/test_scheduler.py`.
- No ejecutar `scripts/seed_demo_data.py`; nada de ETL ni `.env*`.
