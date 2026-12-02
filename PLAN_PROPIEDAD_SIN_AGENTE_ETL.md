# Plan: propiedad cuyo captador cambia en el CRM y no cruza (ETL 004 + filtro «Sin agente»)

Fecha: 2026-12-02. Rama `63-agregar-moes` (app). ETL:
`C:\Users\jnausa\Documents\Moy\repositorios\ETL_inmobiliaria\004_ETL_app_propiedades`
(en WSL: `/mnt/c/Users/jnausa/Documents/Moy/repositorios/ETL_inmobiliaria/004_ETL_app_propiedades`).

## 1. Problema

El ETL 004 carga `core.properties` → `moyza.properties`. Si una propiedad ya está en la app y
en el CRM cambia su captador a uno que **no cruza** (no está en `config/agents_map.json`, está
en `null`, o apunta a un agente de otra empresa), `match.resolve` la **omite** y el UPDATE no
se ejecuta: en la app sigue Activa a nombre del agente anterior. Como sigue en core, el
archivado (`--archivar-no-vigentes`) la protege. Solo se ve en el log («captadores sin
traducir»).

## 2. Decisiones (usuario, 2026-12-02: opción 1 recortada)

- **D1** Propiedad que **ya existe** en la app y cuyo captador no cruza: el ETL la actualiza
  como siempre pero con `agent_id = NULL` («desasignada»). Su `status` no cambia. El agente
  anterior deja de verla (el listado del agente filtra por `agent_id`); la app ya tolera
  agente nulo (listado «-», ficha marca «Agente» como dato que falta, no entra en compatibles
  porque `property_match_service` exige agente).
- **D2** Propiedad **nueva** con captador sin cruzar: sigue omitiéndose como hoy
  (`ETL_PERMITIR_SIN_AGENTE` no cambia).
- **D3** Cuando el diccionario se rellena, la siguiente pasada vuelve a asignar el agente con el
  UPDATE normal. Nada que hacer en la app.
- **D4** `check` enseña el cambio («agent_id: 12 -> None») y el log de `run` resume cuántas
  quedan desasignadas y por qué captador.
- **D5** App: solo un filtro «Sin agente» en Propiedades para el admin (tarjeta como «Por
  revisar», visible si hay alguna o si es el filtro activo). **Sin** aviso en el Inicio, sin
  columna ni tabla nueva, sin cambiar el diccionario (sigue siendo el JSON).
- **D6** Interruptor `ETL_DESASIGNAR_SIN_AGENTE` (default `true`) por si hay que volver al
  comportamiento anterior sin tocar código.
- Consecuencias asumidas: una propiedad cuyo captador pasa a uno en `null` a propósito
  («Hoteles .») también queda sin agente; una Archivada que vuelve a core con captador sin
  cruzar se reactiva y queda sin agente (es «existente»).

## 3. Diseño ETL (`etl_propiedades/`)

### 3.1 `match.py`

- `resolve(..., existentes: set[str] | frozenset[str] = frozenset(), desasignar_sin_agente=True)`:
  `existentes` son las referencias normalizadas (`clave_nombre`) del censo de `properties` de
  la empresa. Cuando el agente no cruza y `clave_nombre(propiedad.referencia) in existentes`
  y `desasignar_sin_agente`: no se omite; se añade `Resuelta(agent_id=None)` y se anota en
  `MatchReport.desasignadas: list[tuple[etiqueta, motivo]]` (y el captador en
  `captadores_pendientes` como hoy, para que el log siga diciendo qué rellenar).
  Si no está en `existentes` → como hoy (omitir salvo `permitir_sin_agente`).
- `MatchReport.log_summary`: línea de aviso «N propiedad(es) ya en la app cuyo captador no
  cruza: quedan sin agente hasta rellenar el diccionario» + las primeras 20 con su motivo.
- `Resuelta`: añadir `desasignada: bool = False` (solo informativo, para `load`/`check`).

### 3.2 `load.py`

- `load(..., censo: dict | None = None)`: si viene el censo, no lo vuelve a leer (el pipeline
  lo lee antes para pasárselo a `resolve`). `load_censo` se mantiene.
- Sin más cambios: el UPDATE ya escribe `agent_id` (`_FK_COLUMNS`), y una propiedad que ya
  estaba sin agente sale «sin cambios». `LoadResult.desasignadas` = cuántas actualizaciones
  llevaron `agent_id` de un valor a NULL (contar en el bucle: `actual["agent_id"] is not None
  and params["agent_id"] is None`), para el resumen.

### 3.3 `pipeline.py` y `cli.py`

- `run`: `censo = load_censo(destino, empresa)` antes de `resolve`; `existentes =
  set(censo)`; pasar `censo` a `load`. `RunReport.log_summary`: aviso con
  `load.desasignadas`.
- `_cmd_check`: igual (ya lee el censo; moverlo antes de `resolve`). El diff ya mostrará
  `agent_id: 12 -> None`. Añadir al resumen «N quedarían sin agente».
- `config.py`: `desasignar_sin_agente = _flag("ETL_DESASIGNAR_SIN_AGENTE", True)`;
  `.env.example` documentado (no tocar `.env`, `.env.moyza`, `.env.moes`: llevan contraseñas).
- README: apartado nuevo en «Decisiones que conviene conocer» (qué pasa cuando cambia el
  captador, el interruptor, el filtro «Sin agente» de la app) y la tabla de uso si procede.

### 3.4 Tests ETL (sin base de datos, como los existentes)

- `tests/test_match.py`: existente + captador sin cruzar → `Resuelta(agent_id=None,
  desasignada=True)` y en `desasignadas`; no existente → omitida; con
  `desasignar_sin_agente=False` → omitida; captador que cruza → como siempre.
- `tests/test_load.py`: UPDATE con `agent_id` de 12 a None cuenta en `desasignadas`; una que
  ya estaba sin agente → sin cambios; `load` con `censo` pasado no ejecuta `_SELECT_CENSO`.
- Ejecutar: `.venv/Scripts/python.exe -m pytest tests -q` desde la carpeta del ETL (funciona
  desde WSL; 139 tests hoy). **No** ejecutar `run`, `check` ni `status` contra ninguna base.

## 4. Diseño app (`backend/`)

- `routes/properties.py` (listado, ~L400-480): para `admin_view`, `no_agent_count =
  base_query.filter(Property.agent_id.is_(None)).count()`; `filtro == "sin_agente"` aplica
  ese filtro (solo admin; para un agente se ignora como filtro desconocido). Pasar
  `no_agent_count` al contexto.
- `templates/properties/home.html`: tarjeta «Sin agente» después de «Por revisar», solo admin
  y solo si `no_agent_count` o `filtro == 'sin_agente'`; tono ámbar; texto corto: «El captador
  del CRM no está en el diccionario del ETL». Mismo patrón que la tarjeta «Por revisar» (L53-
  140). Usar el skill `moyza-ui-ux-pro`; solo clases existentes en `static/css/tailwind.css`.
- Tests: `tests/test_properties_no_agent_filter.py` (nuevo): admin ve la tarjeta con el conteo y
  `?filtro=sin_agente` lista solo la propiedad sin agente de la empresa activa (no las de la
  otra empresa ni las archivadas); sin propiedades sin agente no sale la tarjeta; el agente no
  ve la tarjeta y `?filtro=sin_agente` no filtra. Mirar `tests/test_unified_view_properties.py`
  y `tests/test_property_review_routes.py` para el patrón de login y datos.

## 5. Fases

1. ETL (un agente) y app (otro agente), en paralelo.
2. Revisión de los dos diffs.

### Estado

- [x] Fase 1 ETL (2026-12-02)
- [x] Fase 1 app (2026-12-02)
- [x] Fase 2 (2026-12-02): los dos diffs revisados sin defectos. ETL: 158 tests pasan (solo tests; no se ha ejecutado contra ninguna base, queda por probar con `check` en el servidor). App: 59 tests pasan en los cuatro archivos ejecutados; clases Tailwind comprobadas en el CSS compilado; 375 px sin desbordamiento.

### Fase 1 app, hecho

- `routes/properties.py` (`properties_page`): `admin_view` se calcula antes de normalizar
  `filtro`; `sin_agente` solo es válido para el admin (para un agente cae en «activas», como
  cualquier filtro desconocido). `no_agent_count` = no archivadas de la empresa activa con
  `agent_id` NULL, en cualquier estado (también Reservada, Pausada o No disponible); 0 para
  el agente. Pasa al contexto.
- `templates/properties/home.html`: tarjeta «Sin agente» detrás de «Por revisar», solo admin y
  solo si `no_agent_count` o `filtro == 'sin_agente'`; número e icono ámbar (heroicon
  `user-minus`) y el texto «El captador del CRM no está en el diccionario del ETL». La rejilla
  pasa a contar tarjetas: 2 → `sm:grid-cols-2`, 3 → `sm:grid-cols-3`, 4 → `sm:grid-cols-2
  lg:grid-cols-4`.
- `templates/properties/table.html`: etiqueta «Mostrando: Sin agente · N» (ámbar), «Quitar
  filtro» y vacío «No hay propiedades sin agente».
- `tests/test_properties_no_agent_filter.py` (5 tests, patrón en proceso con transacción que se
  deshace): tarjeta y conteo del admin; el filtro lista solo la de la empresa activa (ni MOES
  ni archivada ni la de un agente); cuenta otros estados; sin ninguna no sale la tarjeta (salvo
  con el filtro activo, con 0); el agente no ve la tarjeta y el filtro no filtra. Pasan también
  `test_unified_view_properties.py`, `test_property_review_routes.py` y
  `test_company_isolation.py`.
- Móvil 375 px (Chromium headless por CDP, admin en MOES con la propiedad sin agente de la base
  local): `scrollWidth` 375, la tarjeta ocupa 343 px y no hay elementos desbordados; también
  bien a 700 y 1280 px.
- Desviaciones: el CSS compilado no tiene `border-amber-500`, `ring-amber-*` ni
  `hover:border-amber-*`, así que la tarjeta marcada usa `bg-amber-50 border-amber-300` (sin
  anillo) y la no marcada `hover:border-gray-400`, como «No disponibles». La disposición de 4
  tarjetas no se vio en el navegador (en la base local no había a la vez «Por revisar» y «Sin
  agente»).

### Fase 1 ETL, hecho

Según §3, sin tocar D1-D6. Tests: 158 passed (139 + 19 nuevos). No se ha ejecutado `run`,
`check`, `status` ni `agentes` contra ninguna base; no se han tocado `.env`, `.env.moyza` ni
`.env.moes`. Finales de línea conservados (CRLF en los `.py` y `.env.example`, LF en README y
`test_config.py`).

- `match.py`: `resolve(..., existentes=frozenset(), desasignar_sin_agente=True)`;
  `Resuelta.desasignada`; `MatchReport.desasignadas` con motivo «captador 'X', <motivo>»;
  aviso en `log_summary` con las 20 primeras. El captador sigue en `captadores_pendientes` y
  en `sin_agente`. `_COMENTARIO` del JSON y docstrings actualizados.
- `load.py`: `load(..., censo=None)`; `LoadResult.desasignadas` (agent_id de valor a NULL) y
  «N sin agente» en `summary()`.
- `pipeline.py`: censo antes del cruce, `existentes=set(censo)`, censo pasado a `load`; dos
  avisos en el resumen (las que pasan a NULL en esta pasada y el total que sigue sin agente).
- `cli.py` (`check`): censo antes del cruce; aviso «N propiedad(es) quedarían sin agente».
- `config.py`: `Settings.desasignar_sin_agente` (`ETL_DESASIGNAR_SIN_AGENTE`, def. `true`);
  `.env.example` documentado.
- README: decisión nueva «Si el captador de una propiedad que ya está en la app cambia…»,
  matices en la del diccionario y la de «propiedad nueva sin agente», comentario de
  `--permitir-sin-agente` en Uso, recuento de tests.
- Tests: `test_match.py` (`TestResolveDesasignar`, 10), `test_load.py` (7), `test_config.py`
  (2, el interruptor).

Desviaciones menores:

- La línea «Cruce: N -> X con cliente y agente» pasa a «X cruzada(s)»: con las desasignadas
  (y ya antes con `--permitir-sin-*`) no todas llevan las dos FK.
- Prioridad: una existente sin agente se marca `desasignada` aunque también esté
  `ETL_PERMITIR_SIN_AGENTE=true`; una nueva con ese flag entra sin agente pero sin marcar.
- Sin opción de CLI para el interruptor (solo variable de entorno, como dice D6).
- `pipeline.run` sigue sin test propio (no lo había; necesita las dos bases).
