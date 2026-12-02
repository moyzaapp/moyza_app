# Plan: el listado de Propiedades enseña toda la cartera y «Consultar teléfono» enlaza a ella

Fecha: 2026-12-02. Rama `63-agregar-moes`. Relacionado: `PLAN_VISTA_UNIFICADA_AGENTES.md`
(pestañas y «Consultar teléfono»), `PLAN_REVISION_PROPIEDADES_NUEVAS.md` §4.4-4 (tarjetas),
`PLAN_PROPIEDAD_SIN_AGENTE_ETL.md` §4 (tarjeta «Sin agente»).

## 1. Problema

«Consultar teléfono» (`phone_lookup_service.lookup_properties_by_phone`) responde con la
cartera completa de la empresa: Activa, Reservada y Pausada, incluidas las Activas marcadas
«No disponible», de cualquier agente. Pero el listado enseña menos:

- Mis propiedades / admin (`routes/properties.py::properties_page`): por defecto
  `filtro=activas` (Activa y disponible); tarjetas «No disponibles», «Por revisar», «Sin
  agente». Una Reservada o Pausada no cae en ninguna tarjeta: no se ve nunca (en la base local
  hay dos Reservadas en MOYZA).
- «Resto de {empresa}» (`others_query`) y pestañas de la otra empresa (`other_company_base`):
  solo Activa y disponible.
- El resultado de la consulta no enlaza a nada.

El agente ve «ya tiene 1 propiedad en cartera», busca la referencia y no la encuentra.

## 2. Decisiones (usuario, 2026-12-02, confirmadas)

- **D1** Mis propiedades y listado del admin: al entrar, **ninguna tarjeta marcada** y la lista
  muestra **toda la cartera** (status Activa, Reservada, Pausada; las Activas «No disponible»
  incluidas), con badge de estado y marca «No disponible». Vendidas, Retiradas y Archivadas
  siguen fuera. Etiqueta «Mostrando: Toda la cartera · N».
- **D2** Las tarjetas siguen siendo filtros con la misma definición y los mismos contadores que
  hoy: «Activas disponibles» (Activa y disponible), «No disponibles» (`estado_inmueble` No
  disponible, sin archivadas), «Por revisar», «Sin agente» (admin). Pulsar una filtra;
  «Quitar filtro» (en todos los filtros) vuelve a toda la cartera. Los enlaces
  `/properties?filtro=activas` etc. siguen valiendo.
- **D3** «Resto de {empresa}» y pestañas de la otra empresa: **toda la cartera** por defecto
  (mismos status que D1), con badge de estado y marca «No disponible». Sin tarjetas. Los
  contadores de las pestañas pasan a contar la cartera.
- **D4** El buscador busca sobre lo mostrado (como hoy): al entrar encuentra cualquier
  referencia de la cartera.
- **D5** «Consultar teléfono»: cada resultado lleva «Ver en Propiedades», que abre la pestaña
  que toca con la referencia ya escrita en el buscador (`search=<referencia>`), sin abrir la
  ficha (el propietario sigue enmascarado):
  - de la empresa activa y captada por el propio agente (o admin) → `/properties?search=REF`;
  - de la empresa activa y de otro agente → pestaña «Resto de {empresa}»
    (`tab=others`, con `company_id` si la vista unificada tiene varias empresas);
  - de otra empresa → `tab=other_company&company_id=X`. Comprobar primero en qué
    empresas busca `_phone_check` (hoy pasa la activa; en vista unificada puede pasar varias) y
    cubrir solo los casos que realmente se dan; si no hay pestaña donde verla, no se pinta el
    enlace.
- **D6** Contadores del Inicio y de las tarjetas: sin cambios.

## 3. Diseño

### 3.1 Ruta (`app/web/routes/properties.py`)

- `filtro: str = Query(default="")`; `filtro = filtro if filtro in allowed_filters else ""`
  (`""` = toda la cartera). Constante compartida de status de cartera: reutilizar
  `phone_lookup_service.PORTFOLIO_STATUSES` o moverla a `app/core/constants.py`
  (`PropertyStatus.PORTFOLIO`) y usarla en los dos sitios.
- `base_query`: hoy `status != ARCHIVED` y sirve a los contadores; mantener para los
  contadores de tarjetas (D2, D6) y aplicar `status.in_(PORTFOLIO)` solo a la lista sin filtro
  (`filtered_query` cuando `filtro == ""`). Con filtro, como hoy.
- `others_query` y `other_company_base`: `status.in_(PORTFOLIO)` sin `available_clause()`.
  `_readonly_property_rows`: añadir `Property.estado_inmueble` (o un booleano `is_available`)
  a `with_entities` para la marca «No disponible».
- Comprobar otros usos de `others_query` / de estas consultas (contadores de pestañas,
  `other_count`) y que nada más (compatibles, envío de propiedad, Inicio) dependa de ellas.
- `_phone_check(...)`: cada resultado con `link` (D5). `lookup_properties_by_phone` ya devuelve
  `company_id` en la fila; añadir `agent_id` y `company_id` al dict del resultado (sin datos
  del propietario). El enlace se compone en la ruta con `admin_view`, el agente del usuario,
  `multi_company`, `company_ids` y las otras empresas.

### 3.2 Plantillas (skill `moyza-ui-ux-pro`; solo clases ya presentes en `static/css/tailwind.css`)

- `properties/home.html`: tarjetas sin marcar cuando `filtro == ''` (hoy «Activas» se marca con
  `filtro == 'activas'`: ya vale); href de las tarjetas sin cambios.
- `properties/table.html`: etiqueta «Mostrando: Toda la cartera · N» cuando no hay filtro, chip
  gris; «Quitar filtro» visible con cualquier filtro; mensaje vacío «No hay propiedades en
  cartera». Comprobar que la columna de estado pinta Reservada y Pausada con tono propio (hoy
  Activa/Pausada/Vendida; añadir Reservada azul como en `phone_check.html`) y que la marca «No
  disponible» (`estado_inmueble`) se ve en la fila (si ya existe, reutilizar).
- `properties/table_others.html`: badge de estado ya existe (L171); añadir Reservada (azul) y la
  marca «No disponible»; texto de vacío «No hay propiedades en cartera en …» (hoy «activas»).
  Revisar los banners de `home.html` L178-201 que dicen «propiedades activas».
- `properties/phone_check.html`: enlace «Ver en Propiedades» por resultado (`item.link`),
  estilo de enlace secundario; texto de alcance sin cambios.

### 3.3 Tests

- `tests/test_unified_view_properties.py`, `tests/test_property_review_routes.py` (comprueba
  `sm:grid-cols-3`), `tests/test_properties_no_agent_filter.py`, `tests/test_phone_lookup.py`,
  `tests/test_company_isolation.py`: adaptar lo que asuma `filtro=activas` por defecto o
  «solo disponibles» en las pestañas de consulta.
- Nuevos (`tests/test_properties_portfolio_list.py`): sin filtro, el agente ve su Reservada, su
  Pausada y su Activa No disponible con badge; `filtro=activas` las excluye; «Resto de
  {empresa}» muestra la Reservada de otro agente y la Activa No disponible; la pestaña de la
  otra empresa, igual; Vendida y Archivada no salen en ninguna; `?search=REF` sin filtro
  encuentra la Reservada. Consulta de teléfono: `link` correcto en los tres casos de D5 y el
  listado al que lleva contiene la referencia.
- Móvil 375 px: fila con badge + «No disponible» y el enlace en el resultado de la consulta
  (Chromium headless por CDP, memoria «probar-movil-chromium-headless»).

### 3.4 Documentación

- Nota en «Estado» de `PLAN_VISTA_UNIFICADA_AGENTES.md` y de `PLAN_REVISION_PROPIEDADES_NUEVAS.md`
  remitiendo aquí. Sin migración: reinicio al desplegar.

## 4. Fases

1. Ruta + plantillas + tests (un agente).
2. Revisión del diff y suite completa.

### Estado

- [x] Fase 1 (2026-12-02)
- [x] Fase 2 (2026-12-02): diff revisado; suite completa 1588 passed, 7 skipped, 2 deselected
  (fallos ajenos conocidos), 2 failed en `tests/test_property_review_service.py` por las
  `property_reviews` reales de la base local (feature sin commitear, no relacionada).

### Fase 1, hecho

Sin commits (árbol de trabajo). Sin migración ni CSS nuevo: todas las clases usadas ya estaban
en `static/css/tailwind.css`.

- `app/core/constants.py`: `PropertyStatus.PORTFOLIO = (Activa, Reservada, Pausada)`;
  `phone_lookup_service.PORTFOLIO_STATUSES` pasa a ser ese mismo valor.
- `phone_lookup_service.lookup_properties_by_phone`: cada resultado lleva además `agent_id` y
  `company_id` (nada del propietario).
- `routes/properties.py::properties_page`: `filtro` por defecto `""` (toda la cartera; un filtro
  desconocido también cae ahí). `base_query` sigue «no archivadas» para las tarjetas (D2, D6);
  la lista sin filtro aplica `status.in_(PORTFOLIO)`. Nuevo `portfolio_count` (cartera del
  usuario). `others_query` y `other_company_base` con `status.in_(PORTFOLIO)` sin
  `available_clause()`. `_readonly_property_rows` carga `estado_inmueble` y devuelve
  `is_available`. Nuevo `_phone_result_link` y `item["link"]` en cada resultado.
- Plantillas: `table.html` (chip «Toda la cartera · N» gris, «Quitar filtro» con cualquier
  filtro, sin `filtro` oculto ni en «Limpiar» cuando no hay filtro, estado con `ui.badge` y tono
  del mapa de `tokens.md` —Reservada azul— más la marca «No disponible» en rojo, vacío «No hay
  propiedades en cartera»); `table_others.html` (Reservada azul, marca «No disponible», vacío
  «en cartera»); `home.html` (comentario de tarjetas, contador de la pestaña «Mis propiedades» /
  «Propiedades de {empresa}» = `portfolio_count`, textos de vacío «en cartera»);
  `phone_check.html` (enlace de texto «Ver en Propiedades →», 40 px de alto).
- Tests: nuevo `tests/test_properties_portfolio_list.py` (10). Adaptados:
  `test_phone_lookup.py` (claves `agent_id`, `company_id` y `link` en la ruta),
  `test_properties_no_agent_filter.py` (filtro desconocido → toda la cartera),
  `test_company_isolation.py` (la No disponible de la otra empresa ahora sale con su marca;
  test renombrado a `test_pestana_otra_empresa_lista_la_cartera`). En verde:
  portfolio_list 10, unified_view_properties 9, property_review_routes 16,
  properties_no_agent_filter 5, phone_lookup 68, company_isolation 29, property_matches_page
  12, send_property 36, property_owner_phone 4, phone_links 22, other_company_address +
  address_street 19.
- Móvil 375 px (Chromium headless por CDP, admin en MOYZA, datos demo): listado sin filtro con
  fila Activa + «No disponible» y consulta de teléfono con dos resultados (Activa y Reservada)
  y sus enlaces: `scrollWidth` 375, ningún elemento desbordado fuera de los contenedores con
  scroll; el enlace mide 40 px de alto.

Casos de D5 que se dan de verdad: `_phone_check` recibe `work_companies` (= `company_ids`: la
empresa activa, o todas las del agente en la vista unificada), así que nunca devuelve
propiedades de una empresa sin pestaña «Resto». Casos cubiertos:
1. admin, o propiedad del propio agente → `/properties?search=REF`;
2. de otro agente o sin agente → `/properties?tab=others&search=REF`, con `company_id` en la
   vista unificada con varias empresas.
El caso `tab=other_company` no se da y no se ha implementado; un resultado de empresa fuera de
`company_ids`, o un usuario agente sin ficha de agente (sin pestaña «Resto»), no lleva enlace.

Desviaciones:
- El buscador de «Mis propiedades» no miraba la referencia: se añade `Property.referencia` a
  la búsqueda (y al placeholder), necesario para D4/D5.
- Sin referencia el enlace busca por el título.
- El contador de la pestaña «Mis propiedades» / «Propiedades de {empresa}» pasa de
  `active_count` a la cartera, por coherencia con D3 (las tarjetas no cambian).
- La marca «No disponible» va en rojo (mapa de estados de `tokens.md`: «Vendida / No
  disponible» = red), aunque la tarjeta «No disponibles» siga gris.
