import unicodedata


class CompanyCode:
    """Claves estables de las empresas internas (columna `companies.code`).

    Se usan en código y en la cookie de empresa activa. Los datos de marca
    y legales viven en la tabla `companies`, no aquí.
    """

    MOYZA = "MOYZA"
    MOES = "MOES"

    # Empresa por defecto: todo lo anterior a la separación por empresa
    # pertenece a MOYZA.
    DEFAULT = MOYZA

    # Dígito de empresa de la referencia off-market (`companies.ref_prefix`,
    # PLAN_PROPIEDADES_OFF_MARKET.md §3.1): MOYZA 10001…, MOES 20001…. Lo
    # rellenan la migración b4c5d6e7f8a9 y app/seeds/initial_data.py.
    REF_PREFIXES = {
        MOYZA: 1,
        MOES: 2,
    }


class PhoneCountryCodes:
    """Indicativos telefónicos disponibles en el selector de país de teléfonos."""

    # (código, ISO, bandera, nombre)
    OPTIONS = [
        ("34", "ES", "🇪🇸", "España"),
        ("57", "CO", "🇨🇴", "Colombia"),
        ("52", "MX", "🇲🇽", "México"),
        ("54", "AR", "🇦🇷", "Argentina"),
        ("51", "PE", "🇵🇪", "Perú"),
        ("56", "CL", "🇨🇱", "Chile"),
        ("593", "EC", "🇪🇨", "Ecuador"),
        ("58", "VE", "🇻🇪", "Venezuela"),
        ("55", "BR", "🇧🇷", "Brasil"),
        ("1", "US", "🇺🇸", "Estados Unidos"),
        ("44", "GB", "🇬🇧", "Reino Unido"),
        ("33", "FR", "🇫🇷", "Francia"),
        ("49", "DE", "🇩🇪", "Alemania"),
        ("39", "IT", "🇮🇹", "Italia"),
        ("351", "PT", "🇵🇹", "Portugal"),
        ("212", "MA", "🇲🇦", "Marruecos"),
    ]

    DEFAULT = "34"

    # Valor de la opción "Otro…" del selector: el indicativo se escribe a mano
    # en `{prefix}country_code_other` y se valida contra ALL_CODES
    OTHER = "other"

    # Todos los indicativos de país de E.164 (1 a 3 dígitos), incluidos los
    # territorios y los servicios no geográficos. Los planes de numeración
    # compartidos van con su código común (NANP = 1, Rusia/Kazajistán = 7).
    # Es un código prefijo-libre: ninguno es el inicio de otro, así que el
    # emparejamiento "más largo que coincida" es inequívoco.
    ALL_CODES = frozenset("""
        1 7
        20 27 211 212 213 216 218
        220 221 222 223 224 225 226 227 228 229
        230 231 232 233 234 235 236 237 238 239
        240 241 242 243 244 245 246 247 248 249
        250 251 252 253 254 255 256 257 258
        260 261 262 263 264 265 266 267 268 269
        290 291 297 298 299
        30 31 32 33 34 36 39
        350 351 352 353 354 355 356 357 358 359
        370 371 372 373 374 375 376 377 378 379
        380 381 382 383 385 386 387 389
        40 41 43 44 45 46 47 48 49 420 421 423
        51 52 53 54 55 56 57 58
        500 501 502 503 504 505 506 507 508 509
        590 591 592 593 594 595 596 597 598 599
        60 61 62 63 64 65 66
        670 672 673 674 675 676 677 678 679
        680 681 682 683 685 686 687 688 689
        690 691 692
        81 82 84 86
        800 808 850 852 853 855 856 870 878 880 881 882 883 886 888
        90 91 92 93 94 95 98
        960 961 962 963 964 965 966 967 968
        970 971 972 973 974 975 976 977 979
        992 993 994 995 996 998
    """.split())

    @classmethod
    def short_codes(cls):
        """Indicativos del selector (los frecuentes)."""
        return {code for code, *_ in cls.OPTIONS}

    @classmethod
    def choices(cls):
        """Lista de (código, bandera, etiqueta) para renderizar el <select>."""
        return [(code, flag, f"{flag} +{code} {name}") for code, _, flag, name in cls.OPTIONS]

    @classmethod
    def split(cls, phone):
        """Separa un teléfono guardado en (código de país, número local).

        Empareja por el indicativo conocido más largo que coincida con el
        inicio del número. Si no encuentra ninguno (teléfonos guardados antes
        de existir este selector), asume España y deja el número completo tal
        cual para que el agente lo revise.
        """
        digits = "".join(ch for ch in (phone or "") if ch.isdigit())

        if not digits:
            return cls.DEFAULT, ""

        candidates = sorted((code for code, *_ in cls.OPTIONS), key=len, reverse=True)

        for code in candidates:
            if digits.startswith(code) and len(digits) - len(code) >= 6:
                return code, digits[len(code):]

        return cls.DEFAULT, digits


class PropertyStatus:
    ACTIVE = "Activa"
    RESERVED = "Reservada"
    PAUSED = "Pausada"
    SOLD = "Vendida"
    WITHDRAWN = "Retirada"
    ARCHIVED = "Archivada"

    # En cartera: lo que el listado de Propiedades enseña sin filtro y lo que
    # consulta "Consultar teléfono" (PLAN_CARTERA_COMPLETA_LISTADO.md). Las
    # Activas marcadas "No disponible" en estado_inmueble también cuentan.
    PORTFOLIO = (ACTIVE, RESERVED, PAUSED)

    @classmethod
    def values(cls):
        return {
            cls.ACTIVE,
            cls.RESERVED,
            cls.PAUSED,
            cls.SOLD,
            cls.WITHDRAWN,
            cls.ARCHIVED,
        }

    @classmethod
    def is_valid(cls, value: str) -> bool:
        return value in cls.values()


class PropertySource:
    """Origen de una propiedad (`properties.source`, PLAN_PROPIEDADES_OFF_MARKET.md D1).

    - ``crm``: la trae la ETL del CRM (o la creó el admin con el formulario de
      siempre). Es el valor por defecto de la columna: todo lo anterior al plan.
    - ``off_market``: alta del admin en la sección Off-Market, que no está en
      el CRM. Va con `referencia` NULL (la clave de la ETL, que así ni la toca
      ni la archiva) y su referencia interna en `off_market_ref` y `title`.
    """
    CRM = "crm"
    OFF_MARKET = "off_market"

    LABELS = {
        CRM: "CRM",
        OFF_MARKET: "Off-market",
    }

    @classmethod
    def values(cls) -> tuple[str, ...]:
        return (cls.CRM, cls.OFF_MARKET)

    @classmethod
    def is_valid(cls, value: str | None) -> bool:
        return value in cls.values()

    @classmethod
    def label(cls, value: str) -> str:
        return cls.LABELS.get(value, value or "")


class PropertyFlag:
    """Marcas manuales del admin sobre una propiedad (PLAN_PROPIEDADES_MARCAS_GARAJE_CUOTAS.md).

    Cada marca es una columna Boolean de `properties` con el mismo nombre que su
    valor. Única fuente de la etiqueta (bloque «Marcas» del detalle e historial
    de cambios), del nombre del filtro del listado (`?filtro=`) y del texto del
    badge de la fila y la cabecera del detalle. El ETL no las escribe.
    """
    GARAGE_OPTIONAL = "garage_optional"
    INSTALLMENT_SALE = "installment_sale"

    ALL = (GARAGE_OPTIONAL, INSTALLMENT_SALE)

    LABELS = {
        GARAGE_OPTIONAL: "Garaje opcional",
        INSTALLMENT_SALE: "Venta por cuotas",
    }

    FILTERS = {
        GARAGE_OPTIONAL: "garaje_opcional",
        INSTALLMENT_SALE: "venta_cuotas",
    }

    BADGES = {
        GARAGE_OPTIONAL: "Garaje opcional",
        INSTALLMENT_SALE: "Cuotas",
    }

    @classmethod
    def for_filter(cls, filtro: str | None) -> str | None:
        """La marca (nombre de columna) de un `filtro` del listado, o None."""
        return next((flag for flag, name in cls.FILTERS.items() if name == filtro), None)


class PropertyOrientation:
    """Orientación de un inmueble off-market (select; PLAN_PROPIEDADES_OFF_MARKET.md D9, §3.2)."""
    LABELS = {
        "N": "Norte",
        "S": "Sur",
        "E": "Este",
        "O": "Oeste",
        "NE": "Noreste",
        "NO": "Noroeste",
        "SE": "Sureste",
        "SO": "Suroeste",
    }

    @classmethod
    def values(cls) -> tuple[str, ...]:
        # Tupla ordenada: es también el orden de las opciones del select
        return tuple(cls.LABELS)

    @classmethod
    def is_valid(cls, value: str | None) -> bool:
        return value in cls.LABELS

    @classmethod
    def label(cls, value: str) -> str:
        return cls.LABELS.get(value, value or "")


class FurnishedState:
    """Amueblado de un inmueble off-market: sí / no / parcial (PLAN_PROPIEDADES_OFF_MARKET.md D9)."""
    YES = "yes"
    NO = "no"
    PARTIAL = "partial"

    LABELS = {
        YES: "Amueblado",
        NO: "Sin amueblar",
        PARTIAL: "Parcialmente amueblado",
    }

    @classmethod
    def values(cls) -> tuple[str, ...]:
        return (cls.YES, cls.NO, cls.PARTIAL)

    @classmethod
    def is_valid(cls, value: str | None) -> bool:
        return value in cls.values()

    @classmethod
    def label(cls, value: str) -> str:
        return cls.LABELS.get(value, value or "")


class ExteriorKind:
    """Exterior / interior de un inmueble off-market (PLAN_PROPIEDADES_OFF_MARKET.md D9)."""
    EXTERIOR = "exterior"
    INTERIOR = "interior"

    LABELS = {
        EXTERIOR: "Exterior",
        INTERIOR: "Interior",
    }

    @classmethod
    def values(cls) -> tuple[str, ...]:
        return (cls.EXTERIOR, cls.INTERIOR)

    @classmethod
    def is_valid(cls, value: str | None) -> bool:
        return value in cls.values()

    @classmethod
    def label(cls, value: str) -> str:
        return cls.LABELS.get(value, value or "")


class EnergyRating:
    """Certificado energético de un inmueble off-market (`property_off_market_details.energy_rating`).

    Letra de la calificación (A…G), «En trámite» o «Exento». Añadido en la
    fase 4b de PLAN_PROPIEDADES_OFF_MARKET.md (decisión 10): el RD 390/2021
    pide la calificación en la publicidad y la ficha PDF la enseña.
    """
    PENDING = "pending"
    EXEMPT = "exempt"

    LABELS = {
        "A": "A",
        "B": "B",
        "C": "C",
        "D": "D",
        "E": "E",
        "F": "F",
        "G": "G",
        PENDING: "En trámite",
        EXEMPT: "Exento",
    }

    @classmethod
    def values(cls) -> tuple[str, ...]:
        # Tupla ordenada: es también el orden de las opciones del select
        return tuple(cls.LABELS)

    @classmethod
    def is_valid(cls, value: str | None) -> bool:
        return value in cls.LABELS

    @classmethod
    def label(cls, value: str) -> str:
        return cls.LABELS.get(value, value or "")

    @classmethod
    def is_letter(cls, value: str | None) -> bool:
        return value in cls.LABELS and value not in (cls.PENDING, cls.EXEMPT)


class PropertyFileKind:
    """Tipo de archivo de una propiedad off-market (`property_files.kind`, PLAN_PROPIEDADES_OFF_MARKET.md §3.2)."""
    PHOTO = "photo"
    DOCUMENT = "document"

    LABELS = {
        PHOTO: "Foto",
        DOCUMENT: "Documento",
    }

    @classmethod
    def values(cls) -> tuple[str, ...]:
        return (cls.PHOTO, cls.DOCUMENT)

    @classmethod
    def is_valid(cls, value: str | None) -> bool:
        return value in cls.values()

    @classmethod
    def label(cls, value: str) -> str:
        return cls.LABELS.get(value, value or "")


class PropertyReviewStatus:
    """Revisión de una propiedad nueva por su captador (PLAN_REVISION_PROPIEDADES_NUEVAS.md §4.1).

    - ``pending``: la app la registró y espera a que el captador la lea.
    - ``issues``: el captador pidió revisar algo (comentario); le toca al admin.
    - ``fixed``: el admin la corrigió; vuelve al captador para el OK.
    - ``ok``: revisada (OK del captador o del admin, P4).
    - ``skipped``: no pide revisión (existía antes del despliegue o entró no activa).

    Etiqueta y color siguen el mapa de estados de tokens.md (dominio `review`):
    violet = «propiedades nuevas» (P6), amber = observaciones pendientes del admin.
    """
    PENDING = "pending"
    ISSUES = "issues"
    FIXED = "fixed"
    OK = "ok"
    SKIPPED = "skipped"

    # Abiertas: aún no tienen el OK
    OPEN = (PENDING, ISSUES, FIXED)
    # Esperan al captador (las de `issues` esperan al admin)
    AWAITING_AGENT = (PENDING, FIXED)

    LABELS = {
        PENDING: "Por revisar",
        ISSUES: "Con observaciones",
        FIXED: "Corregida · pendiente de OK",
        OK: "Revisada",
        SKIPPED: "Sin revisión",
    }

    TONES = {
        PENDING: "violet",
        ISSUES: "amber",
        FIXED: "violet",
        OK: "green",
        SKIPPED: "gray",
    }

    @classmethod
    def values(cls):
        return {cls.PENDING, cls.ISSUES, cls.FIXED, cls.OK, cls.SKIPPED}

    @classmethod
    def label(cls, value: str) -> str:
        return cls.LABELS.get(value, value or "")

    @classmethod
    def tone(cls, value: str) -> str:
        return cls.TONES.get(value, "gray")


class VisitStatus:
    """Estado de una hoja de visita (`property_visits.visit_status`).

    Flujo legal: ``draft`` (alta) → ``preview`` (el cliente ve el documento)
    → ``signed`` (firma del cliente) → ``completed`` (PDF generado y enviado).
    El alta antigua sin ficha pasa directa a ``completed``.

    PLAN_SEIS_CAMBIOS_DICIEMBRE.md §E:
    - ``UNSIGNED``: borradores (badge «Borrador», filtro, KPI). Se editan, con
      los agentes, hasta la firma.
    - ``COUNTED``: las únicas que cuentan en contadores, objetivos,
      tendencias, Resultados comerciales y snapshots (`counted_visits_filter`).
    - ``LOCKED`` (= ``COUNTED``): agentes fijados (`visit_agents_locked`).
    """
    DRAFT = "draft"
    PREVIEW = "preview"
    SIGNED = "signed"
    COMPLETED = "completed"

    UNSIGNED = (DRAFT, PREVIEW)
    COUNTED = (SIGNED, COMPLETED)
    LOCKED = COUNTED

    LABELS = {
        DRAFT: "Borrador",
        PREVIEW: "Vista previa",
        SIGNED: "Firmada",
        COMPLETED: "Completada",
    }

    # Badge del listado: los dos estados sin firmar son «Borrador» (ámbar)
    DRAFT_BADGE_LABEL = "Borrador"
    DRAFT_BADGE_TONE = "amber"

    # Filtro «Estado» del listado de visitas (`?estado=`)
    FILTER_ALL = "todas"
    FILTER_DRAFT = "borrador"
    FILTER_SIGNED = "firmada"
    FILTER_CHOICES = (
        (FILTER_ALL, "Todas"),
        (FILTER_DRAFT, "Borradores"),
        (FILTER_SIGNED, "Firmadas"),
    )

    @classmethod
    def values(cls):
        return {cls.DRAFT, cls.PREVIEW, cls.SIGNED, cls.COMPLETED}

    @classmethod
    def label(cls, value: str) -> str:
        return cls.LABELS.get(value, value or "")

    @classmethod
    def is_unsigned(cls, value: str) -> bool:
        return value in cls.UNSIGNED

    @classmethod
    def is_counted(cls, value: str) -> bool:
        return value in cls.COUNTED

    @classmethod
    def normalize_filter(cls, value: str | None) -> str:
        """`estado` de la URL: uno de los tres valores; cualquier otro, «todas»."""
        return value if value in (cls.FILTER_DRAFT, cls.FILTER_SIGNED) else cls.FILTER_ALL


class BusinessType:
    """Operación de una propiedad o de lo que busca un comprador.

    Valores tal cual se guardan en `properties.business_type` y
    `buyer_search_criteria.business_type`. En el alta y la edición de
    criterios de un comprador es obligatoria y solo admite estos dos.
    """
    VENTA = "Venta"
    ALQUILER = "Alquiler"

    @classmethod
    def values(cls) -> tuple[str, ...]:
        # Tupla ordenada: es también el orden de las opciones en los selects
        return (cls.VENTA, cls.ALQUILER)

    @classmethod
    def is_valid(cls, value: str | None) -> bool:
        return value in cls.values()


class ManualResultKind:
    """Tipo de un resultado registrado a mano por el admin (`closings.kind`).

    PLAN_CAPTACIONES_BAJADAS_MANUALES.md: además de los cierres, el admin
    registra captaciones y bajadas de precio con el mismo mecanismo (un
    registro por operación y agente). Cada tipo alimenta un indicador de
    Rendimiento (`INDICATORS`); `performance_report_service.MANUAL_INDICATORS`
    decide qué indicadores se cuentan con estos registros.
    """
    CAPTACION = "captacion"
    BAJADA = "bajada"
    CIERRE = "cierre"

    LABELS = {
        CAPTACION: "Captación",
        BAJADA: "Bajada de precio",
        CIERRE: "Cierre",
    }

    # Tipo -> clave del indicador de Rendimiento que cuenta sus registros
    INDICATORS = {
        CAPTACION: "captaciones_crm",
        BAJADA: "bajadas",
        CIERRE: "cierres",
    }

    @classmethod
    def values(cls) -> tuple[str, ...]:
        # Tupla ordenada: es también el orden de las opciones del modal
        return (cls.CAPTACION, cls.BAJADA, cls.CIERRE)

    @classmethod
    def is_valid(cls, value: str | None) -> bool:
        return value in cls.values()

    @classmethod
    def label(cls, value: str) -> str:
        return cls.LABELS.get(value, value or "")

    @classmethod
    def indicator(cls, value: str) -> str:
        return cls.INDICATORS[value]


class ElevatorPreference:
    """Ascensor en el perfil del comprador (PLAN_PERFIL_ZONAS.md, fase C).

    Valores del select "Ascensor" (opcional, "Indiferente" por defecto). En la
    base de datos `buyer_search_criteria.elevator` es NULL / True / False
    (`buyer_matching.parse_elevator` y `elevator_value` traducen). Solo se
    evalúa en tipos con ascensor (`PropertyTypeGroup.with_elevator`).
    """
    ANY = ""
    YES = "yes"
    NO = "no"

    @classmethod
    def choices(cls) -> tuple[tuple[str, str], ...]:
        # Orden de las opciones del select
        return ((cls.ANY, "Indiferente"), (cls.YES, "Con ascensor"), (cls.NO, "Sin ascensor"))


class GaragePreference:
    """Garaje en el perfil del comprador.

    Valores del select "Garaje" (opcional, "Indiferente" por defecto). Solo
    dos opciones: nadie busca expresamente un inmueble sin plaza. En la base
    de datos `buyer_search_criteria.garage` es NULL (indiferente) o True
    (`buyer_matching.parse_garage` y `garage_value` traducen).
    """
    ANY = ""
    YES = "yes"

    @classmethod
    def choices(cls) -> tuple[tuple[str, str], ...]:
        return ((cls.ANY, "Indiferente"), (cls.YES, "Con garaje"))


class TerracePreference:
    """Terraza en el perfil del comprador (PLAN_PERFIL_DORMITORIOS_TERRAZA.md, decisión 4).

    Valores del select "Terraza" (opcional, "Indiferente" por defecto). Como el
    garaje, sin opción "Sin terraza". En la base de datos
    `buyer_search_criteria.terrace` es NULL (indiferente) o True
    (`buyer_matching.parse_terrace` y `terrace_value` traducen).
    """
    ANY = ""
    YES = "yes"

    @classmethod
    def choices(cls) -> tuple[tuple[str, str], ...]:
        return ((cls.ANY, "Indiferente"), (cls.YES, "Con terraza"))


class FlagPreference:
    """Marcas manuales de la propiedad en el perfil del comprador (PLAN_PERFIL_GARAJE_OPCIONAL_CUOTAS.md, D3).

    Valores de los selects «Garaje opcional» y «Venta por cuotas» (opcionales,
    "Indiferente" por defecto; sin opción "sin"). Una sola clase para todas las
    marcas de `PropertyFlag`: la columna de `buyer_search_criteria` se llama
    igual que la de `properties` y es NULL (indiferente) o True
    (`buyer_matching.parse_flag` y `flag_value` traducen).
    """
    ANY = ""
    YES = "yes"

    @classmethod
    def choices(cls, flag: str) -> tuple[tuple[str, str], ...]:
        """Opciones del select de una marca: «Indiferente» / «Requerido».

        Texto corto para que no se corte en el select a 375 px; la etiqueta de
        encima ya dice qué marca es (`PropertyFlag.LABELS[flag]`).
        """
        PropertyFlag.LABELS[flag]  # la marca debe existir
        return ((cls.ANY, "Indiferente"), (cls.YES, "Requerido"))


class PropertyTypeGroup:
    """Grupos de tipos de inmueble: sin dormitorios y con ascensor
    (PLAN_PERFIL_TERRENOS_LOCALES.md, D1; PLAN_PERFIL_FILTROS_POR_TIPO.md, D1 y D2).

    Los tipos del perfil son los valores de `properties.property_type` que
    escribe el CRM (no hay lista fija), así que cada grupo se reconoce por
    palabra clave: un tipo es del grupo si su nombre contiene alguna de sus
    palabras, sin distinguir mayúsculas ni acentos («Local Com.», «Terreno
    Rústico», «Atico», «LOCAL»). Si el CRM usa otra palabra, basta ampliar la
    tupla.

    - Sin dormitorios (`without_bedrooms`): terrenos, solares, locales,
      garajes, naves, oficinas y negocios. «parc» cubre «Parc. Ind.» (y
      también «parcela», que se deja por claridad). Garaje, nave, oficina y
      negocio entran desde el 2026-12-26 (decisión del usuario; antes no). NO
      entran finca (muchas llevan casa), edificio, hotel, habitación ni
      trastero. Lo usan `buyer_matching` (regla relajada de mínimos y m²) y el
      formulario del perfil (`data-no-bedrooms`, modo «grupo»).
    - Con ascensor (`with_elevator`): viviendas en altura. Solo en estos tipos
      se evalúa el filtro «Ascensor» del perfil; el resto (casa, chalet,
      villa, adosado, edificio, hotel…) no tiene ascensor que valorar y lo
      cumple siempre. Lo usan las tres copias del cruce
      (`buyer_matching.elevator_type_clause` es su versión SQL) y el
      formulario (`data-elevator`).
    """
    NO_BEDROOMS_KEYWORDS = ("terreno", "suelo", "parcela", "parc", "solar", "local", "garaje", "nave",
                            "oficina", "negocio")
    # Texto de las ayudas «Datos mínimos: …» y «Opcional para …»
    NO_BEDROOMS_TEXT = "terrenos, solares, locales, garajes, naves, oficinas y negocios"
    # Sin acentos y en minúsculas (se comparan con `_fold` y, en SQL, con `translate` + `lower`)
    ELEVATOR_KEYWORDS = ("piso", "atico", "duplex", "apartamento", "estudio", "loft", "planta baja", "habitacion")

    @staticmethod
    def _fold(text) -> str:
        """Minúsculas y sin acentos (NFKD), para comparar con las palabras clave."""
        decomposed = unicodedata.normalize("NFKD", str(text or ""))
        return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).casefold()

    @classmethod
    def _matches(cls, name, keywords) -> bool:
        folded = cls._fold(name)
        return any(keyword in folded for keyword in keywords)

    @classmethod
    def without_bedrooms(cls, name) -> bool:
        """¿El tipo `name` es de los que no tienen dormitorios? Vacío o None → False."""
        return cls._matches(name, cls.NO_BEDROOMS_KEYWORDS)

    @classmethod
    def with_elevator(cls, name) -> bool:
        """¿El tipo `name` es una vivienda en altura (se valora el ascensor)? Vacío o None → False."""
        return cls._matches(name, cls.ELEVATOR_KEYWORDS)


class ContractType:
    """Contrato de trabajo del comprador y del otro comprador
    (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B; `buyer_finances.contract` y
    `co_buyer_contract`). Dato económico de la persona: no entra en el cruce."""
    INDEFINIDO = "indefinido"
    TEMPORAL = "temporal"
    EN_PARO = "en_paro"

    @classmethod
    def choices(cls) -> tuple[tuple[str, str], ...]:
        return ((cls.INDEFINIDO, "Indefinido"), (cls.TEMPORAL, "Temporal"), (cls.EN_PARO, "En paro"))

    @classmethod
    def labels(cls) -> dict:
        return dict(cls.choices())

    @classmethod
    def is_valid(cls, value) -> bool:
        return value in cls.labels()


class FinancingStatus:
    """Estado de la financiación del comprador (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B;
    `buyer_finances.financing`). No entra en el cruce."""
    EN_ESTUDIO = "en_estudio"
    NO_HA_COMENZADO = "no_ha_comenzado"

    @classmethod
    def choices(cls) -> tuple[tuple[str, str], ...]:
        return ((cls.EN_ESTUDIO, "En estudio"), (cls.NO_HA_COMENZADO, "No ha comenzado"))

    @classmethod
    def labels(cls) -> dict:
        return dict(cls.choices())

    @classmethod
    def is_valid(cls, value) -> bool:
        return value in cls.labels()


class LoansPreference:
    """Select «Préstamos» de la situación económica: sin indicar / no tiene / sí
    tiene. En la base de datos `buyer_finances.has_loans` es NULL / False / True
    (`buyer_finance_service` traduce)."""
    ANY = ""
    NO = "no"
    YES = "yes"

    @classmethod
    def choices(cls) -> tuple[tuple[str, str], ...]:
        return ((cls.ANY, "Sin indicar"), (cls.NO, "No tiene"), (cls.YES, "Sí tiene"))


class PaymentsCount:
    """Select «Nº de pagas» de la nómina del comprador y del otro comprador
    (PLAN_SITUACION_ECONOMICA_NOMINA_EDAD.md, decisión 2; `buyer_finances.payments`
    y `co_buyer_payments`, 12 o 14). No entra en el cruce."""
    ANY = ""
    TWELVE = "12"
    FOURTEEN = "14"

    @classmethod
    def choices(cls) -> tuple[tuple[str, str], ...]:
        return ((cls.ANY, "Sin indicar"), (cls.TWELVE, "12"), (cls.FOURTEEN, "14"))

    @classmethod
    def values(cls) -> tuple:
        return (cls.TWELVE, cls.FOURTEEN)


class CashPreference:
    """Select «Al contado» de la situación económica: sin indicar / no / sí
    (PLAN_SITUACION_ECONOMICA_NOMINA_EDAD.md, decisión 5). En la base de datos
    `buyer_finances.pays_cash` es NULL / False / True (`buyer_finance_service`
    traduce)."""
    ANY = ""
    NO = "no"
    YES = "yes"

    @classmethod
    def choices(cls) -> tuple[tuple[str, str], ...]:
        return ((cls.ANY, "Sin indicar"), (cls.NO, "No"), (cls.YES, "Sí"))


class CoBuyerPreference:
    """Select «Otro comprador» de la situación económica: sin indicar / no / sí
    (PLAN_OTRO_COMPRADOR_SELECT_VIVIENDA.md, decisión 1). En la base de datos
    `buyer_finances.has_co_buyer` es NULL / False / True (`buyer_finance_service`
    traduce). Con «Sí» se despliegan y guardan los datos del otro comprador."""
    ANY = ""
    NO = "no"
    YES = "yes"

    @classmethod
    def choices(cls) -> tuple[tuple[str, str], ...]:
        return ((cls.ANY, "Sin indicar"), (cls.NO, "No"), (cls.YES, "Sí"))


class HomePurpose:
    """Select «Vivienda» de la situación económica: primera o segunda vivienda
    (PLAN_OTRO_COMPRADOR_SELECT_VIVIENDA.md, decisión 5;
    `buyer_finances.home_purpose`, NULL = sin indicar). Dato de la persona: no
    entra en el cruce ni en los mínimos del perfil."""
    ANY = ""
    FIRST = "first"
    SECOND = "second"

    @classmethod
    def choices(cls) -> tuple[tuple[str, str], ...]:
        return ((cls.ANY, "Sin indicar"), (cls.FIRST, "Primera vivienda"), (cls.SECOND, "Segunda vivienda"))

    @classmethod
    def labels(cls) -> dict:
        return {value: label for value, label in cls.choices() if value}

    @classmethod
    def is_valid(cls, value) -> bool:
        return value in cls.labels()


# Edad del comprador y del otro comprador (PLAN_SITUACION_ECONOMICA_NOMINA_EDAD.md,
# decisión 3; `buyer_finances.age` y `co_buyer_age`)
AGE_MIN = 18
AGE_MAX = 70


def age_choices() -> list[tuple[str, str]]:
    """Opciones del select «Edad»: de AGE_MIN a AGE_MAX (sin la opción vacía)."""
    return [(str(age), str(age)) for age in range(AGE_MIN, AGE_MAX + 1)]


class ExternalPropertySource:
    """Origen de una propiedad externa visitada (visitas a inmuebles que no
    están en el inventario; `property_visits.external_source`)."""
    PRIVATE = "Particular"
    AGENCY = "Otra agencia"
    PORTAL = "Portal inmobiliario"
    OTHER = "Otro"

    @classmethod
    def values(cls) -> tuple:
        return (cls.PRIVATE, cls.AGENCY, cls.PORTAL, cls.OTHER)

    @classmethod
    def is_valid(cls, value) -> bool:
        return value in cls.values()


class PropertyInteractionType:
    INQUIRY = "CONSULTA"
    VISIT = "VISITA"
    INTERESTED = "INTERESADO"
    OFFER = "OFERTA"

    @classmethod
    def values(cls):
        return {
            cls.INQUIRY,
            cls.VISIT,
            cls.INTERESTED,
            cls.OFFER,
        }

    @classmethod
    def is_valid(cls, value: str) -> bool:
        return value in cls.values()


class ReportType:
    AUTOMATIC = "AUTOMATICO"
    GENERAL = "GENERAL"
    FOLLOW_UP = "SEGUIMIENTO"
    VALUATION = "VALORACION"

    @classmethod
    def upload_values(cls):
        return {
            cls.GENERAL,
            cls.FOLLOW_UP,
            cls.VALUATION,
        }

    @classmethod
    def values(cls):
        return cls.upload_values() | {cls.AUTOMATIC}

    @classmethod
    def is_valid(cls, value: str) -> bool:
        return value in cls.values()

    @classmethod
    def is_valid_upload(cls, value: str) -> bool:
        return value in cls.upload_values()


class AlertType:
    LEAD_INTERES = "LEAD_INTERES"
    CAMBIO_PRECIO = "CAMBIO_PRECIO"
    VISITA_SOLICITADA = "VISITA_SOLICITADA"
    OTRO = "OTRO"

    @classmethod
    def values(cls):
        return {
            cls.LEAD_INTERES,
            cls.CAMBIO_PRECIO,
            cls.VISITA_SOLICITADA,
            cls.OTRO,
        }

    @classmethod
    def is_valid(cls, value: str) -> bool:
        return value in cls.values()


class AlertPriority:
    ALTA = "ALTA"
    NORMAL = "NORMAL"
    BAJA = "BAJA"

    @classmethod
    def values(cls):
        return {
            cls.ALTA,
            cls.NORMAL,
            cls.BAJA,
        }

    @classmethod
    def is_valid(cls, value: str) -> bool:
        return value in cls.values()


class AlertStatus:
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    CANCELLED = "CANCELLED"
    # En reserva (PLAN_RESERVA_COMPRADORES.md D2): comprador apartado a
    # propósito. Ni abierta ni cerrada: fuera de la cola, de «Sin gestionar»,
    # de R1/R3, del badge y de los recordatorios; dentro del cruce con
    # propiedades nuevas, de la reasignación, de la baja de agentes y de los
    # duplicados. Lo cambia solo `alert_reserve_service`.
    RESERVED = "RESERVED"

    @classmethod
    def values(cls):
        return {
            cls.PENDING,
            cls.IN_PROGRESS,
            cls.COMPLETED,
            cls.CANCELLED,
            cls.RESERVED,
        }

    @classmethod
    def is_valid(cls, value: str) -> bool:
        return value in cls.values()


class AlertOrigin:
    """Cómo nació una alerta de comprador (PLAN_ALERTA_SIN_REFERENCIA.md).

    - ``property``: creada con referencia (interés en un inmueble concreto).
    - ``search``: creada sin referencia (búsqueda general). La propiedad se
      asocia después, a la misma alerta.

    Desde PLAN_PERFIL_OBLIGATORIO.md el origen es solo un dato (cómo entró el
    comprador, para etiquetas y analítica): ya no condiciona el flujo. Todas
    las alertas tienen Perfil, Propuesta y "Cambiar propiedad".
    """
    PROPERTY = "property"
    SEARCH = "search"

    @classmethod
    def values(cls):
        return (cls.PROPERTY, cls.SEARCH)


class FollowUpActionType:
    # Etapas de progresión (avanzan la etapa visible del comprador)
    CONTACTADO = "CONTACTADO"
    VISITA_PROGRAMADA = "VISITA_PROGRAMADA"
    OFERTA = "OFERTA"

    # Etapas heredadas (PLAN_RECORDATORIO_SIN_RESPUESTA.md §3.3): ya no se
    # ofrecen en el formulario e `is_valid` las rechaza, pero los registros
    # antiguos se siguen mostrando con su etiqueta y color y ordenando.
    PRIMERA_LLAMADA = "PRIMERA_LLAMADA"
    CALIFICADO = "CALIFICADO"
    LEGACY_STAGES = {"PRIMERA_LLAMADA", "CALIFICADO"}

    # Acción repetible (no avanza etapa; indica intento fallido de contacto)
    SIN_RESPUESTA = "SIN_RESPUESTA"

    # Cierres: auto-completan la alerta (éxito o descarte)
    CERRADO = "CERRADO"
    SIN_INTERES = "SIN_INTERES"
    SIN_SOLVENCIA_ECONOMICA = "SIN_SOLVENCIA_ECONOMICA"
    NO_APTO_PROPIETARIO = "NO_APTO_PROPIETARIO"

    # Etapas que cierran la alerta automáticamente al registrarlas
    CLOSING_STAGES = {"CERRADO", "SIN_INTERES", "SIN_SOLVENCIA_ECONOMICA", "NO_APTO_PROPIETARIO"}

    # Reserva (PLAN_RESERVA_COMPRADORES.md D1): aparta la alerta
    # (`AlertStatus.RESERVED`) sin cerrarla. Nota obligatoria (el motivo) y
    # perfil completo obligatorio; solo en operaciones con perfil (Venta).
    # Cuenta como gestión real y no avanza la etapa visible (orden 0, como
    # «Sin respuesta»). Sobre una alerta ya reservada = «Seguir en reserva».
    EN_RESERVA = "EN_RESERVA"
    RESERVE_STAGES = {"EN_RESERVA"}

    # Etapas con nota obligatoria: los cierres y la reserva
    NOTE_REQUIRED_STAGES = CLOSING_STAGES | RESERVE_STAGES

    # Nota automática del sistema (PLAN_ASIGNACION_ALERTAS.md §2.2): la escribe
    # la reasignación, nunca el formulario de seguimiento (no está en
    # STAGE_ORDER, así que `is_valid` la rechaza). No avanza etapa y no cuenta
    # como gestión del agente: no desbloquea la cola, no permite cerrar la
    # alerta ni marca actividad.
    REASIGNADA = "REASIGNADA"

    # Envío de una propiedad al comprador por WhatsApp (PLAN_ENVIO_PROPIEDAD_COMPRADOR.md).
    # Lo escriben /alerts/{id}/send-property y /buyers/{id}/send-property al
    # pulsar "Enviar por WhatsApp" (no se sabe si el agente llegó a enviar el
    # mensaje), nunca el formulario de seguimiento (no está en STAGE_ORDER).
    # Solo informativo, como REASIGNADA: no avanza etapa y no cuenta como
    # gestión (no desbloquea la cola, no permite cerrar, no marca actividad ni
    # saca al comprador de "sin gestionar"). `property_id` guarda qué se envió.
    PROPIEDAD_ENVIADA = "PROPIEDAD_ENVIADA"

    # Vuelta de la reserva (PLAN_RESERVA_COMPRADORES.md D3 y D4): la escribe
    # `alert_reserve_service.wake`, nunca el formulario (no está en
    # STAGE_ORDER). Acción del sistema que el agente sí ve: no cuenta como
    # gestión, así el reloj «Sin gestionar» corre desde el nuevo `assigned_at`.
    RETOMADA = "RETOMADA"

    # Asociar o cambiar la propiedad de una búsqueda (PLAN_ALERTA_SIN_REFERENCIA.md).
    # Lo escribe la ruta /alerts/{id}/link-property, nunca el formulario de
    # seguimiento (no está en STAGE_ORDER). Es una gestión real: desbloquea la
    # cola y permite cerrar, pero no avanza la etapa visible.
    PROPIEDAD_ASOCIADA = "PROPIEDAD_ASOCIADA"

    # Guardar el perfil de búsqueda desde la alerta (PLAN_RECORDATORIO_SIN_RESPUESTA.md
    # §3.3). Lo escribe la ruta /alerts/{id}/search-profile, nunca el formulario
    # de seguimiento (no está en STAGE_ORDER). Gestión real: desbloquea la cola
    # y permite cerrar, pero no avanza la etapa visible. Sustituye al CALIFICADO
    # automático que se creaba antes. Desde PLAN_PERFIL_OBLIGATORIO.md solo
    # registra las EDICIONES del perfil: la primera vez que el perfil del
    # comprador queda completo se registra CONTACTADO (perfil = contactado).
    PERFIL_GUARDADO = "PERFIL_GUARDADO"

    # Etapas que exigen el perfil del comprador completo (PLAN_PERFIL_OBLIGATORIO.md,
    # decisión 2): sin los mínimos del perfil (buyer_matching.missing_profile_fields;
    # PLAN_PERFIL_ZONAS.md) no se pueden registrar. Sin respuesta y los cierres negativos sí se registran sin
    # perfil (decisión 3); Contactado lleva el perfil dentro.
    PROFILE_REQUIRED_STAGES = {"VISITA_PROGRAMADA", "OFERTA", "CERRADO", "EN_RESERVA"}

    # Acciones que no avanzan la etapa de progresión visible
    REPEATABLE_ACTIONS = {"SIN_RESPUESTA", "PROPIEDAD_ASOCIADA", "PERFIL_GUARDADO", "EN_RESERVA"}

    # Acciones del sistema: se muestran en el historial pero no son seguimientos
    # (no cuentan como gestión en ningún indicador: cola, cierre, etapa,
    # actividad, "sin gestionar", agenda, avisos, duplicados)
    SYSTEM_ACTIONS = {"REASIGNADA", "PROPIEDAD_ENVIADA", "RETOMADA"}

    # Acciones del sistema que el agente sí ve en su historial (desde su
    # asignación): las registra él mismo. La nota de reasignación la sigue
    # viendo solo el admin (alert_view.visible_follow_ups).
    AGENT_VISIBLE_SYSTEM_ACTIONS = {"PROPIEDAD_ENVIADA", "RETOMADA"}

    # Orden numérico de las etapas de progresión. Las heredadas conservan un
    # orden coherente para los historiales antiguos: Primera llamada por debajo
    # de Contactado y Calificado al mismo nivel que Contactado.
    STAGE_ORDER = {
        "PRIMERA_LLAMADA": 1,
        "CONTACTADO": 2,
        "CALIFICADO": 2,
        "VISITA_PROGRAMADA": 3,
        "OFERTA": 4,
        "CERRADO": 5,
        "SIN_INTERES": 5,
        "SIN_SOLVENCIA_ECONOMICA": 5,
        "NO_APTO_PROPIETARIO": 5,
        "SIN_RESPUESTA": 0,
        "EN_RESERVA": 0,
    }

    @classmethod
    def labels(cls):
        return {
            cls.PRIMERA_LLAMADA: "Primera Llamada",
            cls.SIN_RESPUESTA: "Sin Respuesta",
            cls.CONTACTADO: "Contactado",
            cls.CALIFICADO: "Calificado",
            cls.VISITA_PROGRAMADA: "Visita Programada",
            cls.OFERTA: "Oferta/Negociación",
            cls.CERRADO: "Cerrado",
            cls.SIN_INTERES: "Sin Interés",
            cls.SIN_SOLVENCIA_ECONOMICA: "Sin Solvencia Económica",
            cls.NO_APTO_PROPIETARIO: "No apto para el propietario",
            cls.REASIGNADA: "Reasignada",
            cls.PROPIEDAD_ENVIADA: "Propiedad enviada",
            cls.EN_RESERVA: "En reserva",
            cls.RETOMADA: "Vuelve de reserva",
            cls.PROPIEDAD_ASOCIADA: "Propiedad asociada",
            cls.PERFIL_GUARDADO: "Perfil guardado",
            # Etiquetas heredadas para registros antiguos
            "LLAMADA": "Llamada",
            "EMAIL_ENVIADO": "Email Enviado",
            "OFERTA_RECIBIDA": "Oferta Recibida",
            "NEGOCIACION": "Negociación",
            "OTRO": "Otro",
        }

    @classmethod
    def progression_stages(cls):
        """Etapas de progresión + acción repetible para el formulario (sin las heredadas)."""
        return [
            (cls.SIN_RESPUESTA, "Sin Respuesta"),
            (cls.CONTACTADO, "Contactado"),
            (cls.VISITA_PROGRAMADA, "Visita Programada"),
            (cls.OFERTA, "Oferta/Negociación"),
        ]

    @classmethod
    def closing_stages(cls):
        """Etapas de cierre para el formulario."""
        return [
            (cls.CERRADO, "Cerrado (éxito)"),
            (cls.SIN_INTERES, "Sin Interés"),
            (cls.SIN_SOLVENCIA_ECONOMICA, "Sin Solvencia Económica"),
            (cls.NO_APTO_PROPIETARIO, "No apto para el propietario"),
        ]

    @classmethod
    def reserve_stages(cls):
        """Reserva (PLAN_RESERVA_COMPRADORES.md D1): grupo propio del formulario."""
        return [
            (cls.EN_RESERVA, "En reserva"),
        ]

    @classmethod
    def ordered_stages(cls):
        """Todas las etapas en orden para el formulario."""
        return cls.progression_stages() + cls.reserve_stages() + cls.closing_stages()

    @classmethod
    def stage_badge_color(cls, value: str) -> str:
        colors = {
            "PRIMERA_LLAMADA": "bg-gray-100 text-gray-700",
            "SIN_RESPUESTA": "bg-amber-100 text-amber-700",
            "CONTACTADO": "bg-blue-100 text-blue-700",
            "CALIFICADO": "bg-indigo-100 text-indigo-700",
            "VISITA_PROGRAMADA": "bg-purple-100 text-purple-700",
            "OFERTA": "bg-orange-100 text-orange-700",
            "CERRADO": "bg-green-100 text-green-700",
            "SIN_INTERES": "bg-red-100 text-red-700",
            "SIN_SOLVENCIA_ECONOMICA": "bg-red-100 text-red-700",
            "NO_APTO_PROPIETARIO": "bg-red-100 text-red-700",
            # Reserva: morado = «en reserva» (tokens.md)
            "EN_RESERVA": "bg-purple-100 text-purple-700",
            # Nota del sistema: neutro, no es una etapa
            "REASIGNADA": "bg-gray-100 text-gray-700",
            "PROPIEDAD_ENVIADA": "bg-gray-100 text-gray-700",
            # Vuelta de la reserva por una propiedad nueva: violet
            "RETOMADA": "bg-violet-100 text-violet-700",
            # Gestión que no es etapa: informativo
            "PROPIEDAD_ASOCIADA": "bg-blue-100 text-blue-700",
            "PERFIL_GUARDADO": "bg-blue-100 text-blue-700",
            # Legados
            "LLAMADA": "bg-gray-100 text-gray-700",
            "EMAIL_ENVIADO": "bg-gray-100 text-gray-700",
            "OFERTA_RECIBIDA": "bg-orange-100 text-orange-700",
            "NEGOCIACION": "bg-orange-100 text-orange-700",
            "OTRO": "bg-gray-100 text-gray-700",
        }
        return colors.get(value, "bg-gray-100 text-gray-700")

    @classmethod
    def values(cls):
        """Valores que acepta el formulario de seguimiento (sin las etapas heredadas)."""
        return set(cls.STAGE_ORDER.keys()) - cls.LEGACY_STAGES

    @classmethod
    def is_valid(cls, value: str) -> bool:
        return value in cls.values()


class PeriodType:
    """Tipos de período de los informes de rendimiento por agente."""

    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"
    YEARLY = "YEARLY"

    DEFAULT = WEEKLY

    @classmethod
    def values(cls):
        return (cls.WEEKLY, cls.MONTHLY, cls.YEARLY)

    @classmethod
    def is_valid(cls, value: str) -> bool:
        return value in cls.values()

    @classmethod
    def labels(cls):
        return {cls.WEEKLY: "Semana", cls.MONTHLY: "Mes", cls.YEARLY: "Año"}


class PerformanceObjectives:
    """Métricas con objetivo según el tipo de período (PLAN_RESULTADOS_COMERCIALES §2.3).

    Una sola fuente para formularios, barras de progreso y % de cumplimiento.
    El resto de métricas se muestran como resultado, sin objetivo. Los
    objetivos son totales: el desglose venta / alquiler es solo de resultados.
    """

    WEEKLY = ("captaciones_crm", "bajadas")
    MONTHLY = ("captaciones_crm", "bajadas", "cierres")
    YEARLY = ("captaciones_crm", "bajadas", "cierres")

    # Métrica -> columna de `agent_performance_targets`. Contactos y hojas de
    # visita conservan su columna como histórico (decisión §5-5).
    TARGET_FIELDS = {
        "contactos": "target_contactos",
        "bajadas": "target_bajadas",
        "captaciones_crm": "target_captaciones_crm",
        "cierres": "target_cierres",
        "hojas_visita": "target_hojas_visita",
    }

    LABELS = {
        "contactos": "Contactos",
        "bajadas": "Bajadas",
        "captaciones_crm": "Captaciones CRM",
        "cierres": "Cierres",
        "hojas_visita": "Hojas de Visita",
    }

    @classmethod
    def for_period(cls, period_type) -> tuple:
        return {
            PeriodType.WEEKLY: cls.WEEKLY,
            PeriodType.MONTHLY: cls.MONTHLY,
            PeriodType.YEARLY: cls.YEARLY,
        }.get(period_type, ())

    @classmethod
    def target_field(cls, metric_key: str) -> str:
        return cls.TARGET_FIELDS[metric_key]


class LocalHolidays:
    """Festivos locales de Jaén capital (PLAN_ALERTAS_DIAS_HABILES.md, decisión 2).

    Los fija el Ayuntamiento cada año y valen para las dos empresas. Los
    nacionales y los de Andalucía (con sus traslados al lunes) salen de la
    librería `holidays`; aquí solo van los dos locales. Si el Ayuntamiento los
    cambia, o para un año nuevo, se edita esta lista: un año que no aparece no
    tiene festivos locales.
    """

    # año -> [(mes, día, nombre)]
    BY_YEAR = {
        2026: [(6, 11, "Virgen de la Capilla"), (10, 18, "San Lucas")],
        2027: [(6, 11, "Virgen de la Capilla"), (10, 18, "San Lucas")],
        2028: [(6, 11, "Virgen de la Capilla"), (10, 18, "San Lucas")],
    }


# Atajo con el nombre del plan
LOCAL_HOLIDAYS = LocalHolidays.BY_YEAR


class DashboardThresholds:
    """Umbrales del Inicio (PLAN_DASHBOARD_INICIO.md §6-7).

    El aviso de compradores sin atender NO está aquí: reutiliza la regla de
    los recordatorios por email (`settings.BUYER_REMINDER_HOURS`, 48 h).
    """

    # Agente: propiedades activas sin ninguna visita en N días
    STALE_PROPERTY_DAYS = 30
    # Admin: compradores PENDING abandonados (misma regla que Resultados Comerciales)
    ABANDONED_BUYER_DAYS = 7
    # Admin: agente sin actividad (visita, seguimiento ni alerta leída) en N días
    INACTIVE_AGENT_DAYS = 5
    # Admin: fichas de visita con WhatsApp en ERROR en las últimas N horas
    WHATSAPP_ERROR_HOURS = 48

    # Semanas comerciales del gráfico de tendencia del Inicio (admin y agente;
    # PLAN_SEIS_CAMBIOS_DICIEMBRE.md §F)
    TREND_WEEKS = 12

    # Elementos por bloque
    AGENDA_LIMIT = 8
    FEED_LIMIT = 20
    NEWS_LIMIT = 8

    # Admin: bloque "Cesiones recientes" (PLAN_CEDER_COMPRADORES.md §7-5)
    RECENT_CESSIONS_DAYS = 7
    RECENT_CESSIONS_LIMIT = 5
