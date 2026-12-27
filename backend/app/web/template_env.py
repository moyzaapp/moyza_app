import logging
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.templating import Jinja2Templates

from app.core import geo
from app.core.address import street_only
from app.core.config import settings
from app.core.constants import (AlertOrigin, BusinessType, CashPreference, CoBuyerPreference, ContractType,
                                ElevatorPreference, FinancingStatus, FlagPreference, GaragePreference, HomePurpose,
                                LoansPreference, PaymentsCount, PhoneCountryCodes, PropertyFlag, PropertyTypeGroup,
                                TerracePreference, VisitStatus, age_choices)
from app.core.phone import phone_display, split_phone, tel_href, whatsapp_url
from app.services.property_link import property_public_url

logger = logging.getLogger(__name__)

_UTC = ZoneInfo("UTC")
_MADRID = ZoneInfo("Europe/Madrid")

# CSS de Tailwind compilado (build de Docker o scripts/build_css.sh; ver TAILWIND_BUILD.md).
# Si no existe, base.html usa el compilador en navegador (/static/js/tailwind.js).
_TAILWIND_CSS = Path(__file__).resolve().parent.parent / "static" / "css" / "tailwind.css"


def _tailwind_css_version() -> int | None:
    """Versión del CSS compilado para el `?v=` (mtime), o None si no existe.

    Se calcula una vez al importar: tras regenerar el CSS hay que reiniciar la app.
    """
    try:
        return int(_TAILWIND_CSS.stat().st_mtime)
    except OSError:
        return None


_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def static_url(path: str) -> str:
    """'/static/js/x.js' -> '/static/js/x.js?v=<mtime>' para que el navegador no
    reutilice una versión antigua en caché tras un despliegue. Si el archivo no
    existe, devuelve la ruta tal cual. Se calcula en cada render (barato: un
    stat) para no tener que reiniciar al cambiar un script en desarrollo."""
    relative = path.removeprefix("/static/")
    try:
        version = int((_STATIC_DIR / relative).stat().st_mtime)
    except OSError:
        return path
    return f"{path}?v={version}"


tailwind_css_version = _tailwind_css_version()
if tailwind_css_version is None:
    logger.warning(
        "tailwind.css no encontrado (%s): se usa el compilador en navegador (lento). "
        "Ejecuta scripts/build_css.sh",
        _TAILWIND_CSS,
    )


def madrid_dt(value, fmt: str = "%d/%m/%Y %H:%M"):
    """Convert a naive UTC datetime to Europe/Madrid and format it."""
    if value is None:
        return ""
    if not isinstance(value, datetime):
        return value
    aware = value.replace(tzinfo=_UTC)
    return aware.astimezone(_MADRID).strftime(fmt)


def eur(value, empty: str = "–") -> str:
    """Importe en euros con formato de España: 120000 -> '120.000 €'."""
    if value is None or value == "":
        return empty
    try:
        return f"{int(round(float(value))):,}".replace(",", ".") + " €"
    except (TypeError, ValueError):
        return empty


def company_context(request) -> dict:
    """Expone la empresa activa a todas las plantillas.

    `active_company` puede ser None en páginas públicas (login) o si el
    usuario no tiene empresa asignada; las plantillas deben tolerarlo.
    """
    allowed = list(getattr(request.state, "allowed_companies", []) or [])
    company = getattr(request.state, "company", None)
    user = getattr(request.state, "user", None)
    role_name = (user.role.name if user is not None and user.role else "") or ""
    # Vista unificada (PLAN_VISTA_UNIFICADA_AGENTES.md): sin selector; la marca
    # es la de la empresa principal (que ya es `request.state.company`)
    unified_view = bool(getattr(request.state, "unified_view", False))
    company_ids = getattr(request.state, "company_ids", None)
    if company_ids is None:
        company_ids = [company.id] if getattr(company, "id", None) is not None else []
    company_ids = list(company_ids)
    return {
        # Rol del usuario para sidebar y navbar (las plantillas no leen request.state.user.role)
        "user_is_admin": role_name.lower() == "admin",
        "user_role_label": {"admin": "Administrador", "agent": "Agente"}.get(role_name.lower(), role_name.capitalize()),
        "active_company": company,
        "allowed_companies": allowed,
        "can_switch_company": not unified_view and len(allowed) > 1,
        "unified_view": unified_view,
        "company_ids": company_ids,
        # Distintivo de empresa en filas y detalles: solo si se ven varias a la vez
        "show_company_badges": unified_view and len(company_ids) > 1,
        # Atajos con fallback para páginas sin empresa (login)
        "brand_name": company.name if company else "MOYZA",
        "brand_color": (company.primary_color if company and company.primary_color else "#000000"),
    }


templates = Jinja2Templates(
    directory="app/web/templates",
    context_processors=[company_context],
)
templates.env.filters["madrid_dt"] = madrid_dt
# Enlace wa.me del teléfono (None si no es utilizable): {{ phone | whatsapp_url }}
templates.env.filters["whatsapp_url"] = whatsapp_url
# Enlace a la ficha en la web de la empresa (None si no tiene): {{ prop | public_url }}
# (PLAN_ENVIO_PROPIEDAD_COMPRADOR.md §4.1)
templates.env.filters["public_url"] = property_public_url
# Teléfono para mostrar ('+34 600 112 233'), enlace tel: y (código, local) del
# selector de país (PLAN_TELEFONO_COMPRADOR.md)
templates.env.filters["phone_display"] = phone_display
templates.env.filters["tel_href"] = tel_href
templates.env.filters["split_phone"] = split_phone
# Precios: {{ prop.price | eur }} -> '120.000 €'
templates.env.filters["eur"] = eur
# Dirección sin número (solo lo anterior a la primera coma): {{ prop.address | street }}
templates.env.filters["street"] = street_only
# Opciones del selector de país; globales para que las vea el macro phone_field
templates.env.globals["phone_country_choices"] = PhoneCountryCodes.choices()
templates.env.globals["phone_default_country"] = PhoneCountryCodes.DEFAULT
templates.env.globals["phone_other_country"] = PhoneCountryCodes.OTHER
templates.env.globals["current_year"] = lambda: datetime.now().year
# Envío de la ficha de visita por WhatsApp (ver config.VISIT_SHEET_WHATSAPP_ENABLED)
templates.env.globals["visit_sheet_whatsapp_enabled"] = settings.VISIT_SHEET_WHATSAPP_ENABLED
# Operaciones fijas (Venta / Alquiler) para los selects: BusinessType.values()
templates.env.globals["BusinessType"] = BusinessType
# Origen de una alerta: con referencia ('property') o búsqueda general ('search')
templates.env.globals["AlertOrigin"] = AlertOrigin
# Select "Ascensor" del perfil del comprador (PLAN_PERFIL_ZONAS.md, fase C)
templates.env.globals["ElevatorPreference"] = ElevatorPreference
templates.env.globals["GaragePreference"] = GaragePreference
# Select "Terraza" del perfil (PLAN_PERFIL_DORMITORIOS_TERRAZA.md)
templates.env.globals["TerracePreference"] = TerracePreference
# Selects "Garaje opcional" y "Venta por cuotas" del perfil, con las etiquetas de
# las marcas de la propiedad (PLAN_PERFIL_GARAJE_OPCIONAL_CUOTAS.md)
templates.env.globals["FlagPreference"] = FlagPreference
templates.env.globals["PropertyFlag"] = PropertyFlag
# Grupos de tipos del formulario del perfil y sus ayudas: sin dormitorios
# (terrenos, locales, garajes…; PLAN_PERFIL_TERRENOS_LOCALES.md) y con ascensor
# (pisos, áticos…; PLAN_PERFIL_FILTROS_POR_TIPO.md)
templates.env.globals["PropertyTypeGroup"] = PropertyTypeGroup
# Selects de la situación económica del comprador (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §B)
templates.env.globals["ContractType"] = ContractType
templates.env.globals["FinancingStatus"] = FinancingStatus
templates.env.globals["LoansPreference"] = LoansPreference
# Nº de pagas, edad y «Al contado» Sí/No (PLAN_SITUACION_ECONOMICA_NOMINA_EDAD.md)
templates.env.globals["PaymentsCount"] = PaymentsCount
templates.env.globals["CashPreference"] = CashPreference
templates.env.globals["age_choices"] = age_choices()
# «Otro comprador» Sí/No y «Vivienda» (PLAN_OTRO_COMPRADOR_SELECT_VIVIENDA.md)
templates.env.globals["CoBuyerPreference"] = CoBuyerPreference
templates.env.globals["HomePurpose"] = HomePurpose
# Estados de la hoja de visita: borrador, firmada… (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §E)
templates.env.globals["VisitStatus"] = VisitStatus


def finance_summary(finance) -> list:
    """{{ buyer.finance | finance_summary }} -> [(etiqueta, valor)] solo con datos.

    Import diferido: buyer_finance_service importa `eur` de este módulo."""
    from app.services.buyer_finance_service import summary
    return summary(finance)


templates.env.filters["finance_summary"] = finance_summary
# Provincia según el código postal (PLAN_PERFIL_UBICACION.md): tabla para la
# ayuda "Provincia (según CP)" del formulario de propiedad
templates.env.globals["geo_cp"] = {"provincias": geo.PROVINCIAS_POR_CP, "spain_aliases": geo.SPAIN_ALIASES,
                                   "no_province": geo.NO_PROVINCE}
# Tailwind: <link> al CSS compilado si existe; si es None, base.html carga tailwind.js
templates.env.globals["tailwind_css_version"] = tailwind_css_version
# Sello de versión para scripts/estilos propios: {{ static_url('/static/js/x.js') }}
templates.env.globals["static_url"] = static_url
