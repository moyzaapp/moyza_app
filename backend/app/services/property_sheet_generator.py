"""Ficha comercial en PDF de una propiedad off-market (PLAN_PROPIEDADES_OFF_MARKET.md §3.6, fase 4b).

Se genera bajo demanda (`GET /properties/{id}/sheet.pdf`, web/routes/property_sheet.py)
y no se guarda: las fotos y los datos cambian. Diseño de los bocetos de la fase 4a
(`docs/BOCETO_FICHA_OFF_MARKET_A/B.html`) con las decisiones del usuario del 2026-12-18:

- Variante elegida por la app (`choose_variant`): A, una página, con 4 fotos o menos y
  una descripción que cabe; B, dos páginas (portada a todo el ancho y, en la segunda,
  galería de las 8 fotos siguientes y tablas completas), en el resto.
- Sin calle ni código postal: zona · población · provincia. Precio siempre, €/m² debajo
  (solo en venta y con m²). Titular automático «{Tipo} en {venta|alquiler} en {zona}».
- Contacto: el agente que llega en `contact_agent` (lo decide la ruta) y siempre la
  empresa. Nunca el propietario, honorarios, exclusiva, notas internas, llaves,
  mandato, referencia catastral ni documentos.
- Marca de la empresa de la propiedad (`branding_for`): logo, nombre, datos legales y el
  acento dorado (MOYZA tiene `#000000` como color, que no se ve sobre la banda negra:
  usa `MOYZA_GOLD`).
- «Documento confidencial» en la banda del pie de cada página y en el pie legal. El
  PDF no dice en ningún sitio que el inmueble es off-market ni «no publicado»
  (decisión 17): se infiere, no se escribe.
- Datos vacíos o a cero ocultos (los Sí/No elegidos sí salen). Sin fotos, un bloque
  «Fotografías disponibles bajo petición». Certificado energético siempre: la letra,
  «En trámite», «Exento» o «Pendiente de aportar».

Helvetica estándar (WinAnsi): lleva €, ², ª, «», · y las tildes, pero no «≈»; por eso
el €/m² dice «aprox.». Iconos con formas vectoriales de reportlab (los trazos SVG de
los bocetos). Las fotos se recortan y reducen con Pillow antes de entrar en el PDF
para que pese 1–2 MB con 9 fotos (WhatsApp, correo).
"""
import io
import logging
import math
import os
import re
from datetime import datetime
from decimal import Decimal
from functools import lru_cache
from xml.sax.saxutils import escape

from PIL import Image as PILImage
from PIL import ImageOps
from reportlab.graphics.shapes import Circle
from reportlab.graphics.shapes import Drawing
from reportlab.graphics.shapes import PolyLine
from reportlab.graphics.shapes import Rect
from reportlab.graphics.shapes import String
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.enums import TA_JUSTIFY
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas as rl_canvas
from reportlab.platypus import Image
from reportlab.platypus import KeepInFrame
from reportlab.platypus import PageBreak
from reportlab.platypus import Paragraph
from reportlab.platypus import SimpleDocTemplate
from reportlab.platypus import Spacer
from reportlab.platypus import Table
from reportlab.platypus import TableStyle

from app.core.business_calendar import fmt_madrid
from app.core.constants import BusinessType
from app.core.constants import CompanyCode
from app.core.constants import EnergyRating
from app.core.constants import ExteriorKind
from app.core.constants import FurnishedState
from app.core.constants import PropertyOrientation
from app.core.numbers import format_es_decimal
from app.core.phone import phone_display
from app.services import property_files_storage as files_storage
from app.services.company_service import branding_for

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Reglas que se pueden cambiar
# ---------------------------------------------------------------------------

VARIANT_ONE_PAGE = "A"
VARIANT_TWO_PAGES = "B"
# Variante A si hay como mucho estas fotos y la descripción no pasa de estos caracteres
VARIANT_A_MAX_PHOTOS = 4
VARIANT_A_MAX_DESCRIPTION = 700
# Galería de la variante B: las fotos siguientes a la portada, en el orden de la ficha
GALLERY_MAX_PHOTOS = 8

# Dorado de MOYZA (sacado del logo): su `primary_color` es negro y no sirve de acento
MOYZA_GOLD = "#A8842C"

# Pie legal (decisión 6 del boceto). Lo debería revisar el asesor de la empresa.
# Si hiciera falta una mención al Decreto 218/2005 (Andalucía), va en LEGAL_EXTRA,
# que se añade al final del texto (hoy vacío: el texto acordado no la lleva).
LEGAL_TEXT = (
    "Información orientativa y no vinculante, sujeta a errores u omisiones, a cambios de precio y a la "
    "disponibilidad del inmueble; no constituye oferta contractual. Superficies aproximadas. {price_note} "
    "Documento confidencial dirigido a su destinatario; se ruega no difundirlo. "
    "{legal_name} · CIF {tax_id} · {fiscal_address} · Tel. {phone}. "
    "Tratamos sus datos conforme al Reglamento (UE) 2016/679 (RGPD) y la LO 3/2018; puede ejercer sus "
    "derechos de acceso, rectificación, supresión, oposición, limitación y portabilidad ante {legal_name} "
    "en la dirección indicada. Ref. {ref} · generado el {generated} (hora de España)."
)
LEGAL_EXTRA = ""
# Frase del precio según la operación (en un alquiler no hay ITP ni gastos de compraventa)
LEGAL_PRICE_SALE = (
    "El precio no incluye impuestos (ITP o IVA y AJD) ni los gastos de la compraventa "
    "(notaría, registro, gestoría)."
)
LEGAL_PRICE_RENT = (
    "La renta no incluye suministros ni, salvo indicación expresa, gastos de comunidad; fianza y "
    "garantías según la legislación vigente."
)


def legal_price_note(prop) -> str:
    return LEGAL_PRICE_RENT if prop.business_type == BusinessType.ALQUILER else LEGAL_PRICE_SALE


def legal_text(prop, brand, now) -> str:
    """Pie legal completo, el mismo en el PDF y en la ficha HTML (`now` en UTC naive)."""
    text = LEGAL_TEXT.format(
        price_note=legal_price_note(prop),
        legal_name=brand.legal_name, tax_id=brand.tax_id, fiscal_address=brand.fiscal_address,
        phone=brand.phone, ref=sheet_reference(prop), generated=fmt_madrid(now, "%d/%m/%Y a las %H:%M"),
    )
    return f"{text} {LEGAL_EXTRA}" if LEGAL_EXTRA else text


CONFIDENTIAL_TEXT = "DOCUMENTO CONFIDENCIAL"
NO_PHOTOS_TEXT = "Fotografías disponibles bajo petición"
ENERGY_MISSING_TEXT = "Pendiente de aportar"


# ---------------------------------------------------------------------------
# Medidas y colores
# ---------------------------------------------------------------------------

PAGE_W, PAGE_H = A4
MARGIN = 36
CONTENT_W = PAGE_W - 2 * MARGIN
BAND_H = 62           # banda negra de arriba
ACCENT_LINE_H = 2.5   # línea dorada bajo la banda
FOOTER_H = 24         # banda negra del pie
TOP_MARGIN = BAND_H + ACCENT_LINE_H + 16
BOTTOM_MARGIN = FOOTER_H + 12
FRAME_H = PAGE_H - TOP_MARGIN - BOTTOM_MARGIN
PHOTO_SCALE = 2.0     # píxeles por punto de las fotos recortadas (~144 ppp)
PHOTO_QUALITY = 78

INK = colors.HexColor("#111111")
TEXT = colors.HexColor("#333333")
MUTED = colors.HexColor("#6B6B6B")
SOFT = colors.HexColor("#8A8A8A")
RULE = colors.HexColor("#E3E3E3")
PLACEHOLDER = colors.HexColor("#EFEDE8")
CREAM = colors.HexColor("#F6F1E7")
BAND = colors.HexColor("#111111")

ENERGY_COLORS = {
    "A": ("#00A651", "#FFFFFF"),
    "B": ("#50B848", "#FFFFFF"),
    "C": ("#BED630", "#111111"),
    "D": ("#FFF200", "#111111"),
    "E": ("#FDB913", "#111111"),
    "F": ("#F37021", "#FFFFFF"),
    "G": ("#ED1C24", "#FFFFFF"),
}


# ---------------------------------------------------------------------------
# Reglas de contenido (puras, con test)
# ---------------------------------------------------------------------------

def choose_variant(prop) -> str:
    """«A» (una página) o «B» (dos páginas): A con `VARIANT_A_MAX_PHOTOS` fotos o menos y
    una descripción de `VARIANT_A_MAX_DESCRIPTION` caracteres o menos; B en el resto."""
    photos = len(getattr(prop, "photos", None) or [])
    description = (getattr(prop, "description", None) or "").strip()
    if photos <= VARIANT_A_MAX_PHOTOS and len(description) <= VARIANT_A_MAX_DESCRIPTION:
        return VARIANT_ONE_PAGE
    return VARIANT_TWO_PAGES


def sheet_reference(prop) -> str:
    return (getattr(prop, "off_market_ref", None) or getattr(prop, "title", None) or str(prop.id)).strip()


def sheet_filename(prop) -> str:
    """«Ficha-10007.pdf» (solo dígitos, letras, guion y guion bajo en la referencia)."""
    ref = "".join(ch for ch in sheet_reference(prop) if ch.isalnum() or ch in "-_") or str(prop.id)
    return f"Ficha-{ref}.pdf"


_SPACES = re.compile(r"[ \t]{2,}")


def pdf_safe(text: str) -> str:
    """Quita lo que Helvetica (WinAnsi) no puede pintar: emojis, selectores de variante,
    «≈»… En el PDF saldrían como cuadros negros. Junta los espacios que quedan dobles."""
    def paintable(ch):
        if ch in "\n\r\t":
            return True
        if ord(ch) < 32:
            return False
        try:
            ch.encode("cp1252")
        except UnicodeEncodeError:
            return False
        return True

    kept = "".join(ch for ch in text if paintable(ch))
    return _SPACES.sub(" ", kept) if kept != text else kept


def _clean(value) -> str:
    """Texto de un dato para el PDF: sin espacios en los bordes y solo lo que se puede pintar."""
    return pdf_safe(str(value)).strip() if value not in (None, "") else ""


def _positive(value) -> bool:
    try:
        return value is not None and Decimal(str(value)) > 0
    except (ArithmeticError, ValueError):
        return False


def _same_text(a: str, b: str) -> bool:
    return a.strip().lower() == b.strip().lower()


def operation_word(prop) -> str:
    return "alquiler" if prop.business_type == BusinessType.ALQUILER else "venta"


def headline(prop) -> str:
    """«Piso en venta en El Limonar»: tipo, operación y la zona (o la población)."""
    kind = _clean(prop.property_type) or "Inmueble"
    kind = kind[0].upper() + kind[1:]
    place = _clean(prop.zona) or _clean(prop.city)
    text = f"{kind} en {operation_word(prop)}"
    return f"{text} en {place}" if place else text


def location_parts(prop) -> list:
    """[zona, población, «Provincia de X»] sin repetidos ni vacíos. Nunca calle ni CP."""
    parts = []
    for value in (_clean(prop.zona), _clean(prop.city)):
        if value and not any(_same_text(value, p) for p in parts):
            parts.append(value)
    provincia = _clean(getattr(prop, "provincia", None))
    if provincia:
        parts.append(f"Provincia de {provincia}")
    return parts


def _currency_suffix(prop) -> str:
    moneda = (_clean(getattr(prop, "moneda", None)) or "EUR").upper()
    return "€" if moneda == "EUR" else moneda


def price_text(prop) -> str:
    if not _positive(prop.price):
        return ""
    text = f"{format_es_decimal(prop.price, max_decimals=0)} {_currency_suffix(prop)}"
    if prop.business_type == BusinessType.ALQUILER:
        text += "/mes"
    return text


def price_per_m2_text(prop) -> str:
    """«aprox. 3.438 €/m² construido»: solo en venta, con precio y m² construidos."""
    if prop.business_type == BusinessType.ALQUILER or not (_positive(prop.price) and _positive(prop.m2_construidos)):
        return ""
    value = (Decimal(str(prop.price)) / Decimal(str(prop.m2_construidos))).quantize(Decimal(1))
    return f"aprox. {format_es_decimal(value, max_decimals=0)} {_currency_suffix(prop)}/m² construido"


def _m2(value) -> str:
    return f"{format_es_decimal(value, max_decimals=2)} m²"


def _floor(value) -> str:
    text = _clean(value)
    return f"{text}ª" if text.isdigit() else text


def _count(value):
    try:
        number = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def _plural(number: int, one: str, many: str) -> str:
    return one if number == 1 else many


def key_features(prop) -> list:
    """[(icono, valor, etiqueta)] de la fila de características; solo las que tienen valor."""
    features = []
    if _positive(prop.m2_construidos):
        features.append(("m2", _m2(prop.m2_construidos), "construidos"))
    rooms = _count(prop.num_dormitorios)
    if rooms:
        features.append(("bed", str(rooms), _plural(rooms, "dormitorio", "dormitorios")))
    baths = _count(prop.num_banos_aseos)
    if baths:
        features.append(("bath", str(baths), _plural(baths, "baño", "baños")))
    if _clean(prop.planta):
        features.append(("floor", _floor(prop.planta), "planta"))
    if _count(prop.num_ascensores):
        features.append(("lift", "Sí", "ascensor"))
    garage = _count(prop.num_garaje_aparcam)
    if garage:
        features.append(("car", f"{garage} {_plural(garage, 'plaza', 'plazas')}", "garaje"))
    terraces = _count(prop.num_terrazas)
    if terraces:
        features.append(("terrace", str(terraces), _plural(terraces, "terraza", "terrazas")))
    return features


def _yes_no(value):
    return None if value is None else ("Sí" if value else "No")


def _amount(value, unit):
    return None if value is None else f"{format_es_decimal(value, pad=True)} {unit}"


def property_rows(prop) -> list:
    """Tabla «El inmueble» de la variante B: [(etiqueta, valor)] con valor."""
    rows = [
        ("Tipo", _clean(prop.property_type)),
        ("Operación", "Alquiler" if prop.business_type == BusinessType.ALQUILER else "Venta"),
        ("Precio", price_text(prop)),
        ("Estado", _clean(prop.estado_inmueble)),
        ("Situación", _clean(prop.situacion)),
        ("Superficie construida", _m2(prop.m2_construidos) if _positive(prop.m2_construidos) else ""),
        ("Superficie útil", _m2(prop.m2_utiles) if _positive(prop.m2_utiles) else ""),
        ("Planta", _floor(prop.planta)),
        ("Dormitorios", _count(prop.num_dormitorios) or ""),
        ("Baños", _count(prop.num_banos_aseos) or ""),
        ("Salones", _count(prop.num_salones) or ""),
        ("Terrazas", _count(prop.num_terrazas) or ""),
        ("Armarios empotrados", _count(prop.num_armarios) or ""),
        ("Garaje", (lambda n: f"{n} {_plural(n, 'plaza', 'plazas')}" if n else "")(_count(prop.num_garaje_aparcam))),
        ("Ascensor", "Sí" if _count(prop.num_ascensores) else ""),
        ("Despachos", _count(prop.num_despachos) or ""),
        ("Locales", _count(prop.num_locales) or ""),
    ]
    return [(label, str(value)) for label, value in rows if value not in (None, "")]


def extra_rows(prop) -> list:
    """Equipamiento y gastos (D9) con valor: [(etiqueta, valor)]. Sin el certificado."""
    detail = getattr(prop, "details", None)
    if detail is None:
        return []
    rows = [
        ("Año de construcción", detail.year_built),
        ("Orientación", PropertyOrientation.label(detail.orientation) if detail.orientation else None),
        ("Exterior / interior", ExteriorKind.label(detail.exterior) if detail.exterior else None),
        ("Calefacción", _clean(detail.heating)),
        ("Aire acondicionado", _yes_no(detail.has_air_conditioning)),
        ("Amueblado", FurnishedState.label(detail.furnished) if detail.furnished else None),
        ("Piscina", _yes_no(detail.has_pool)),
        ("Jardín", _yes_no(detail.has_garden)),
        ("Trastero", _yes_no(detail.has_storage)),
        ("Comunidad", _amount(detail.community_fee, "€/mes")),
        ("IBI", _amount(detail.ibi, "€/año")),
    ]
    return [(label, str(value)) for label, value in rows if value not in (None, "")]


def energy_rating_of(prop):
    detail = getattr(prop, "details", None)
    value = getattr(detail, "energy_rating", None) if detail is not None else None
    return value if EnergyRating.is_valid(value) else None


def energy_text(prop) -> str:
    """«B», «En trámite», «Exento» o «Pendiente de aportar»."""
    value = energy_rating_of(prop)
    return EnergyRating.label(value) if value else ENERGY_MISSING_TEXT


def accent_color(brand) -> str:
    """Dorado de la empresa: su `primary_color` si se ve sobre negro; si no (MOYZA), MOYZA_GOLD."""
    value = (brand.primary_color or "").strip()
    if brand.code != CompanyCode.MOYZA and len(value) == 7 and value.startswith("#"):
        try:
            r, g, b = (int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))
        except ValueError:
            return MOYZA_GOLD

        def linear(c):
            return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

        if 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b) >= 0.08:
            return value
    return MOYZA_GOLD


def initials(name: str) -> str:
    words = [w for w in (name or "").replace(".", " ").split() if w[:1].isalpha()]
    if not words:
        return "?"
    if len(words) == 1:
        return words[0][:2].upper()
    # Nombre y primer apellido («Lucía Fernández García» → «LF»)
    return (words[0][0] + words[1][0]).upper()


# ---------------------------------------------------------------------------
# Iconos (trazos de los SVG de los bocetos, en una caja de 24 × 24 con y hacia abajo)
# ---------------------------------------------------------------------------

def _arc(cx, cy, rx, ry, start, end, steps=10):
    return [(cx + rx * math.cos(math.radians(a)), cy - ry * math.sin(math.radians(a)))
            for a in (start + (end - start) * i / steps for i in range(steps + 1))]


ICONS = {
    "m2": [("rect", 4, 4, 16, 16), ("line", [(8, 8), (16, 16)]), ("line", [(16, 12), (16, 8), (12, 8)])],
    "bed": [("line", [(3, 18), (3, 8)]), ("line", [(21, 18), (21, 13), (20.1, 10.9), (18, 10), (10, 10), (10, 18)]),
            ("line", [(3, 14), (21, 14)]), ("circle", 6.5, 11, 1.6)],
    "bath": [("line", [(4, 12), (20, 12), (20, 15), (19, 17.5), (16, 19), (8, 19), (5, 17.5), (4, 15), (4, 12)]),
             ("line", [(6, 12), (6, 6), (7, 4.3), (8, 4), (9, 4.3), (10, 6)]),
             ("line", [(7, 19), (6, 21)]), ("line", [(17, 19), (18, 21)])],
    "floor": [("line", [(4, 20), (8, 20), (8, 16), (12, 16), (12, 12), (16, 12), (16, 8), (20, 8)]),
              ("line", [(4, 20), (20, 20)])],
    "lift": [("rect", 5, 3, 14, 18), ("line", [(9.5, 9.5), (12, 7), (14.5, 9.5)]),
             ("line", [(9.5, 14.5), (12, 17), (14.5, 14.5)])],
    "car": [("line", [(5, 16), (5, 12), (7, 7), (17, 7), (19, 12), (19, 16), (5, 16)]), ("line", [(5, 12), (19, 12)]),
            ("circle", 8, 16.5, 1.5), ("circle", 16, 16.5, 1.5)],
    "terrace": [("line", [(12, 4), (12, 20)]), ("line", _arc(12, 10, 8, 6, 180, 0) + [(4, 10)]),
                ("line", [(8, 20), (16, 20)])],
    "pin": [("line", [(12, 21), (8.6, 16.8), (6.4, 12.8)] + _arc(12, 10, 6, 6, 205, -25) + [(15.4, 16.8), (12, 21)]),
            ("circle", 12, 10, 2.2)],
    "phone": [("line", [(5, 4), (9, 4), (11, 9), (8.5, 10.5), (10.5, 13.5), (13.5, 15.5), (15, 13), (20, 15),
                        (20, 19), (19, 20), (14, 19.3), (9.5, 16.5), (6.5, 13), (4.5, 8.5), (4, 5), (5, 4)])],
    "mail": [("rect", 3, 5, 18, 14), ("line", [(3, 7), (12, 13), (21, 7)])],
}


def icon(name: str, size: float, color) -> Drawing:
    """Icono vectorial de `ICONS` a `size` puntos, trazo del color dado."""
    scale = size / 24.0
    drawing = Drawing(size, size)
    width = 1.6 * scale

    def point(x, y):
        return x * scale, size - y * scale

    for shape in ICONS[name]:
        kind = shape[0]
        if kind == "rect":
            _, x, y, w, h = shape
            px, py = point(x, y + h)
            drawing.add(Rect(px, py, w * scale, h * scale, rx=1.2 * scale, ry=1.2 * scale,
                             strokeColor=color, strokeWidth=width, fillColor=None))
        elif kind == "circle":
            _, cx, cy, r = shape
            px, py = point(cx, cy)
            drawing.add(Circle(px, py, r * scale, strokeColor=color, strokeWidth=width, fillColor=None))
        else:
            points = []
            for x, y in shape[1]:
                points.extend(point(x, y))
            drawing.add(PolyLine(points, strokeColor=color, strokeWidth=width, strokeLineCap=1, strokeLineJoin=1))
    return drawing


def energy_chip(value: str, height: float = 14) -> Drawing:
    """Letra del certificado sobre su color de la escala (A verde … G rojo)."""
    fill, ink = ENERGY_COLORS[value]
    width = height * 1.5
    drawing = Drawing(width, height)
    drawing.add(Rect(0, 0, width, height, rx=2.5, ry=2.5, fillColor=colors.HexColor(fill), strokeColor=None))
    drawing.add(String(width / 2, height * 0.27, value, fontName="Helvetica-Bold", fontSize=height * 0.68,
                       fillColor=colors.HexColor(ink), textAnchor="middle"))
    return drawing


def avatar(text: str, accent, size: float = 34) -> Drawing:
    drawing = Drawing(size, size)
    drawing.add(Circle(size / 2, size / 2, size / 2, fillColor=BAND, strokeColor=None))
    drawing.add(String(size / 2, size / 2 - 4, text, fontName="Helvetica-Bold", fontSize=11.5,
                       fillColor=accent, textAnchor="middle"))
    return drawing


# ---------------------------------------------------------------------------
# Imágenes
# ---------------------------------------------------------------------------

@lru_cache(maxsize=8)
def _logo_png(path: str, mtime: float, max_px: int = 260) -> bytes:
    """Logo reducido en memoria (`logo_moes.png` pesa 1,3 MB a 1254 px)."""
    with PILImage.open(path) as image:
        image.load()
        image = image.convert("RGBA")
        image.thumbnail((max_px, max_px), PILImage.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, "PNG", optimize=True)
        return buffer.getvalue()


def _logo_reader(brand):
    path = brand.logo_fs_path
    if not path:
        return None, (0, 0)
    try:
        data = _logo_png(os.path.abspath(path), os.path.getmtime(path))
        reader = ImageReader(io.BytesIO(data))
        return reader, reader.getSize()
    except Exception:
        logger.exception("No se pudo cargar el logo %s para la ficha comercial", path)
        return None, (0, 0)


def _photo_bytes(photo, width: float, height: float):
    """La foto recortada a la proporción del hueco (como `object-fit: cover`) y
    reducida a `PHOTO_SCALE` px por punto, en JPEG; None si no se puede leer."""
    path = files_storage.absolute_path(getattr(photo, "stored_path", None))
    if path is None or not path.is_file():
        logger.warning("Foto %s sin archivo en disco para la ficha comercial", getattr(photo, "id", None))
        return None
    try:
        with PILImage.open(path) as image:
            image.load()
            image = image.convert("RGB")
            target = (max(1, round(width * PHOTO_SCALE)), max(1, round(height * PHOTO_SCALE)))
            fitted = ImageOps.fit(image, target, PILImage.LANCZOS)
            buffer = io.BytesIO()
            fitted.save(buffer, "JPEG", quality=PHOTO_QUALITY, optimize=True, progressive=True)
            buffer.seek(0)
            return buffer
    except Exception:
        logger.exception("No se pudo leer la foto %s para la ficha comercial", getattr(photo, "id", None))
        return None


class _Sheet:
    """Estado de una ficha mientras se construye (estilos, marca, fotos)."""

    def __init__(self, prop, contact_agent, company, now):
        self.prop = prop
        self.agent = contact_agent
        self.brand = branding_for(company if company is not None else getattr(prop, "company", None))
        self.accent_hex = accent_color(self.brand)
        self.accent = colors.HexColor(self.accent_hex)
        self.ref = sheet_reference(prop)
        self.now = now or datetime.utcnow()
        self.variant = choose_variant(prop)
        photos = list(getattr(prop, "photos", None) or [])
        cover = getattr(prop, "cover_photo", None) if photos else None
        self.cover = cover
        self.rest = [p for p in photos if p is not cover]
        self._styles()

    # -- estilos ------------------------------------------------------------
    def _styles(self):
        def style(name, **kw):
            base = dict(fontName="Helvetica", fontSize=9, leading=12, textColor=TEXT)
            base.update(kw)
            return ParagraphStyle(name, **base)

        self.s_eyebrow = style("eyebrow", fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=self.accent)
        self.s_headline = style("headline", fontName="Helvetica-Bold", fontSize=19, leading=23, textColor=INK)
        self.s_location = style("location", fontSize=9.5, leading=12, textColor=MUTED)
        self.s_price = style("price", fontName="Helvetica-Bold", fontSize=24, leading=28, textColor=INK,
                             alignment=TA_RIGHT)
        self.s_price_m2 = style("price_m2", fontSize=8, leading=10, textColor=MUTED, alignment=TA_RIGHT)
        self.s_heading = style("heading", fontName="Helvetica-Bold", fontSize=8.5, leading=11, textColor=INK)
        self.s_body = style("body", fontSize=9, leading=13, alignment=TA_JUSTIFY)
        self.s_note = style("note", fontName="Helvetica-Oblique", fontSize=8, leading=10, textColor=SOFT)
        self.s_label = style("label", fontSize=8.3, leading=10.5, textColor=MUTED)
        self.s_value = style("value", fontName="Helvetica-Bold", fontSize=8.3, leading=10.5, textColor=INK,
                             alignment=TA_RIGHT)
        self.s_key_value = style("key_value", fontName="Helvetica-Bold", fontSize=11.5, leading=14, textColor=INK,
                                 alignment=TA_CENTER)
        self.s_key_label = style("key_label", fontSize=7.3, leading=9, textColor=MUTED, alignment=TA_CENTER)
        self.s_contact_name = style("contact_name", fontName="Helvetica-Bold", fontSize=11.5, leading=14,
                                    textColor=INK)
        self.s_contact = style("contact", fontSize=8.5, leading=11.5, textColor=TEXT)
        self.s_contact_muted = style("contact_muted", fontSize=8, leading=10.5, textColor=MUTED)
        self.s_company = style("company", fontName="Helvetica-Bold", fontSize=10.5, leading=13, textColor=INK,
                               alignment=TA_RIGHT)
        self.s_company_line = style("company_line", fontSize=8, leading=11, textColor=TEXT, alignment=TA_RIGHT)
        self.s_legal = style("legal", fontSize=6.3, leading=8.2, textColor=SOFT, alignment=TA_JUSTIFY)
        self.s_placeholder = style("placeholder", fontName="Helvetica-Bold", fontSize=10, leading=13,
                                   textColor=MUTED, alignment=TA_CENTER)
        self.s_gallery_note = style("gallery_note", fontSize=8, leading=10, textColor=MUTED, alignment=TA_LEFT)

    # -- piezas -------------------------------------------------------------
    @staticmethod
    def p(text, style):
        return Paragraph(text, style)

    @staticmethod
    def esc(value) -> str:
        return escape(_clean(value))

    def photo(self, photo, width, height):
        data = _photo_bytes(photo, width, height) if photo is not None else None
        if data is None:
            return self.placeholder(width, height, "Foto no disponible" if photo is not None else NO_PHOTOS_TEXT)
        image = Image(data, width=width, height=height)
        return image

    def placeholder(self, width, height, text):
        cell = Table([[self.p(escape(text), self.s_placeholder)]], colWidths=[width], rowHeights=[height])
        cell.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), PLACEHOLDER),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ]))
        return cell

    def heading(self, text, width):
        table = Table([[self.p(escape(text.upper()), self.s_heading)]], colWidths=[width])
        table.setStyle(TableStyle([
            ("LINEBELOW", (0, 0), (-1, -1), 0.6, RULE),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        return table

    def rows_table(self, rows, width, extra_rows=()):
        """Tabla etiqueta | valor con línea fina debajo de cada fila."""
        data = [[self.p(escape(label), self.s_label),
                 value if not isinstance(value, str) else self.p(escape(value), self.s_value)]
                for label, value in list(rows) + list(extra_rows)]
        if not data:
            return None
        table = Table(data, colWidths=[width * 0.5, width * 0.5])
        table.setStyle(TableStyle([
            ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (1, 0), (1, -1), "RIGHT"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 2.6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.6),
        ]))
        return table

    def energy_value(self):
        value = energy_rating_of(self.prop)
        if value and EnergyRating.is_letter(value):
            chip = energy_chip(value)
            chip.hAlign = "RIGHT"
            return chip
        return energy_text(self.prop)

    # -- bloques ------------------------------------------------------------
    def title_block(self):
        prop = self.prop
        eyebrow = " · ".join(x for x in (_clean(prop.property_type).upper(), operation_word(prop).upper()) if x)
        location = " · ".join(escape(p) for p in location_parts(prop))
        left = [self.p(escape(eyebrow), self.s_eyebrow), Spacer(1, 3),
                self.p(escape(headline(prop)), self.s_headline)]
        if location:
            pin = icon("pin", 10, MUTED)
            loc = Table([[pin, self.p(location, self.s_location)]], colWidths=[14, CONTENT_W * 0.62 - 14])
            loc.setStyle(_flat(valign="MIDDLE"))
            left += [Spacer(1, 3), loc]
        right = [self.p(escape(price_text(prop)), self.s_price)]
        per_m2 = price_per_m2_text(prop)
        if per_m2:
            right.append(self.p(escape(per_m2), self.s_price_m2))
        table = Table([[left, right]], colWidths=[CONTENT_W * 0.64, CONTENT_W * 0.36])
        table.setStyle(_flat(valign="BOTTOM"))
        return table

    def features_block(self):
        features = key_features(self.prop)
        if not features:
            return None
        gap = 7
        count = len(features)
        card_w = (CONTENT_W - gap * (count - 1)) / count
        cells, widths = [], []
        for index, (name, value, label) in enumerate(features):
            ic = icon(name, 15, self.accent)
            ic.hAlign = "CENTER"
            card = Table([[ic], [self.p(escape(value), self.s_key_value)], [self.p(escape(label), self.s_key_label)]],
                         colWidths=[card_w])
            card.setStyle(TableStyle([
                ("BOX", (0, 0), (-1, -1), 0.6, RULE),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("LEFTPADDING", (0, 0), (-1, -1), 2),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ("TOPPADDING", (0, 0), (-1, 0), 7),
                ("BOTTOMPADDING", (0, -1), (-1, -1), 7),
            ]))
            if index:
                cells.append("")
                widths.append(gap)
            cells.append(card)
            widths.append(card_w)
        row = Table([cells], colWidths=widths)
        row.setStyle(_flat())
        return row

    def description_paragraph(self):
        text = _clean(self.prop.description)
        if not text:
            return None
        html = "<br/>".join(escape(line) for line in text.splitlines())
        return self.p(html, self.s_body)

    def location_block(self, width):
        parts = location_parts(self.prop)
        if not parts:
            return []
        text = f"<b>{escape(parts[0])}</b>"
        if len(parts) > 1:
            text += " · " + " · ".join(escape(p) for p in parts[1:])
        pin = icon("pin", 11, self.accent)
        line = Table([[pin, self.p(text, self.s_contact)]], colWidths=[15, width - 15])
        line.setStyle(_flat(valign="MIDDLE"))
        if self.agent is not None:
            note = "Dirección exacta y visitas a través del agente"
            if self.variant == VARIANT_TWO_PAGES:
                who = ", ".join(x for x in (_clean(self.agent.name),
                                            phone_display(self.agent.phone) if self.agent.phone else "") if x)
                note += f": {who}" if who else ""
            note += "."
        else:
            note = f"Dirección exacta y visitas a través de {self.brand.name}."
        return [self.heading("Ubicación", width), Spacer(1, 6), line, Spacer(1, 2),
                self.p(escape(note), self.s_note)]

    def contact_block(self):
        brand = self.brand
        company_lines = [self.p(escape(brand.name), self.s_company),
                         self.p(escape(brand.fiscal_address), self.s_company_line),
                         self.p(escape(f"Tel. {brand.phone}"), self.s_company_line)]
        agent = self.agent
        if agent is not None:
            info = [self.p(escape(_clean(agent.name)), self.s_contact_name),
                    self.p("Agente inmobiliario", self.s_contact_muted), Spacer(1, 2)]
            for name, value in (("phone", phone_display(agent.phone) if agent.phone else ""),
                                ("mail", _clean(agent.email))):
                if value:
                    line = Table([[icon(name, 9, self.accent), self.p(escape(value), self.s_contact)]],
                                 colWidths=[13, 200])
                    line.setStyle(_flat(valign="MIDDLE"))
                    info.append(line)
            left = Table([[avatar(initials(agent.name), self.accent), info]], colWidths=[46, 230])
            left.setStyle(_flat(valign="MIDDLE"))
            inner_w = CONTENT_W - 3 - 28
            table = Table([[left, company_lines]], colWidths=[inner_w * 0.55, inner_w * 0.45])
        else:
            lines = [self.p("Información y visitas", self.s_contact_muted), Spacer(1, 1),
                     self.p(escape(brand.name), self.s_contact_name),
                     self.p(escape(f"Tel. {brand.phone}"), self.s_contact),
                     self.p(escape(brand.fiscal_address), self.s_contact)]
            table = Table([[lines]], colWidths=[CONTENT_W - 3 - 28])
        table.setStyle(_flat(valign="MIDDLE"))
        box = Table([[table]], colWidths=[CONTENT_W])
        box.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), CREAM),
            ("LINEBEFORE", (0, 0), (0, -1), 3, self.accent),
            ("LEFTPADDING", (0, 0), (-1, -1), 16),
            ("RIGHTPADDING", (0, 0), (-1, -1), 12),
            ("TOPPADDING", (0, 0), (-1, -1), 11),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 11),
        ]))
        return box

    def legal_paragraph(self):
        return self.p(escape(legal_text(self.prop, self.brand, self.now)), self.s_legal)

    def energy_box(self, width):
        value = self.energy_value()
        label = self.p("<b>Certificado energético</b>", self.s_contact)
        cell = value if not isinstance(value, str) else self.p(escape(value), self.s_value)
        box = Table([[label, cell]], colWidths=[width * 0.6, width * 0.4])
        box.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.6, RULE),
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#FAFAF8")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ALIGN", (1, 0), (1, -1), "RIGHT"),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        return box

    # -- variantes ----------------------------------------------------------
    def photos_one_page(self):
        height = 205
        if self.cover is None:
            return self.placeholder(CONTENT_W, 110, NO_PHOTOS_TEXT)
        thumbs = self.rest[:VARIANT_A_MAX_PHOTOS - 1]
        if not thumbs:
            return self.photo(self.cover, CONTENT_W, height + 20)
        gap = 8
        thumb_w = round(CONTENT_W * 0.3)
        cover_w = CONTENT_W - gap - thumb_w
        thumb_h = (height - gap * (len(thumbs) - 1)) / len(thumbs)
        column, heights = [], []
        for index, photo in enumerate(thumbs):
            if index:
                column.append([""])
                heights.append(gap)
            column.append([self.photo(photo, thumb_w, thumb_h)])
            heights.append(thumb_h)
        side = Table(column, colWidths=[thumb_w], rowHeights=heights)
        side.setStyle(_flat())
        table = Table([[self.photo(self.cover, cover_w, height), "", side]], colWidths=[cover_w, gap, thumb_w],
                      rowHeights=[height])
        table.setStyle(_flat())
        return table

    def story_one_page(self):
        story = [self.photos_one_page(), Spacer(1, 12), self.title_block(), Spacer(1, 10)]
        features = self.features_block()
        if features is not None:
            story += [features, Spacer(1, 14)]

        gap = 22
        right_w = round(CONTENT_W * 0.36)
        left_w = CONTENT_W - gap - right_w
        left = []
        description = self.description_paragraph()
        if description is not None:
            left += [self.heading("Descripción", left_w), Spacer(1, 6), description, Spacer(1, 12)]
        left += self.location_block(left_w)
        rows = [("Estado", _clean(self.prop.estado_inmueble)), ("Situación", _clean(self.prop.situacion)),
                ("Superficie útil", _m2(self.prop.m2_utiles) if _positive(self.prop.m2_utiles) else "")]
        rows = [(label, value) for label, value in rows if value] + extra_rows(self.prop)
        right = [self.heading("Más datos", right_w), Spacer(1, 4),
                 self.rows_table(rows, right_w, extra_rows=[("Certificado energético", self.energy_value())])]
        columns = Table([[left, "", right]], colWidths=[left_w, gap, right_w])
        columns.setStyle(_flat())
        story += [columns, Spacer(1, 14), self.contact_block(), Spacer(1, 8), self.legal_paragraph()]
        # A nunca pasa de una página: si algo no cupiera, se encoge en vez de partir
        return [KeepInFrame(CONTENT_W, FRAME_H - 2, story, mode="shrink")]

    def story_two_pages(self):
        story = []
        if self.cover is None:
            story.append(self.placeholder(CONTENT_W, 120, NO_PHOTOS_TEXT))
        else:
            story.append(self.photo(self.cover, CONTENT_W, 300))
        story += [Spacer(1, 12), self.title_block(), Spacer(1, 10)]
        features = self.features_block()
        if features is not None:
            story += [features, Spacer(1, 14)]
        description = self.description_paragraph()
        if description is not None:
            story += [self.heading("Descripción", CONTENT_W), Spacer(1, 6), description, Spacer(1, 14)]
        story += [self.contact_block(), PageBreak()]

        gallery = self.rest[:GALLERY_MAX_PHOTOS]
        if gallery:
            total = len(gallery) + 1
            story += [self.heading(f"Galería · {total} fotografías", CONTENT_W), Spacer(1, 8)]
            gap, per_row = 8, 4
            cell_w = (CONTENT_W - gap * (per_row - 1)) / per_row
            cell_h = round(cell_w * 0.75)
            rows, heights = [], []
            for start in range(0, len(gallery), per_row):
                if rows:
                    rows.append([""] * (per_row * 2 - 1))
                    heights.append(gap)
                row = []
                for index in range(per_row):
                    if index:
                        row.append("")
                    photo = gallery[start + index] if start + index < len(gallery) else None
                    row.append(self.photo(photo, cell_w, cell_h) if photo is not None else "")
                rows.append(row)
                heights.append(cell_h)
            widths = []
            for index in range(per_row):
                if index:
                    widths.append(gap)
                widths.append(cell_w)
            grid = Table(rows, colWidths=widths, rowHeights=heights)
            grid.setStyle(_flat())
            story += [grid, Spacer(1, 16)]

        gap = 24
        col_w = (CONTENT_W - gap) / 2
        left = [self.heading("El inmueble", col_w), Spacer(1, 4)]
        table = self.rows_table(property_rows(self.prop), col_w)
        if table is not None:
            left.append(table)
        right = [self.heading("Equipamiento y gastos", col_w), Spacer(1, 4)]
        table = self.rows_table(extra_rows(self.prop), col_w)
        if table is not None:
            right += [table, Spacer(1, 10)]
        right.append(self.energy_box(col_w))
        columns = Table([[left, "", right]], colWidths=[col_w, gap, col_w])
        columns.setStyle(_flat())
        story += [columns, Spacer(1, 16)]
        location = self.location_block(CONTENT_W)
        if location:
            story += location + [Spacer(1, 14)]
        story += [self.contact_block(), Spacer(1, 10), self.legal_paragraph()]
        return story

    def story(self):
        return self.story_one_page() if self.variant == VARIANT_ONE_PAGE else self.story_two_pages()


def _flat(valign="TOP"):
    return TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ("VALIGN", (0, 0), (-1, -1), valign),
    ])


# ---------------------------------------------------------------------------
# Bandas de cada página (con «Página N de M»: canvas en dos pasadas)
# ---------------------------------------------------------------------------

def _spaced(canvas, x, y, text, font, size, color, char_space=0.0, anchor="left"):
    width = stringWidth(text, font, size) + char_space * max(len(text) - 1, 0)
    if anchor == "right":
        x -= width
    t = canvas.beginText(x, y)
    t.setFont(font, size)
    t.setCharSpace(char_space)
    t.setFillColor(color)
    t.textOut(text)
    canvas.drawText(t)
    return width


def _fit(text, font, size, char_space, max_width):
    """`text` recortado con «…» para que quepa en `max_width` (titulares largos en la banda)."""
    def width(value):
        return stringWidth(value, font, size) + char_space * max(len(value) - 1, 0)

    if width(text) <= max_width:
        return text
    while text and width(text + "…") > max_width:
        text = text[:-1]
    return (text.rstrip() + "…") if text else ""


def _canvas_class(sheet: _Sheet):
    logo, (logo_w_px, logo_h_px) = _logo_reader(sheet.brand)

    class SheetCanvas(rl_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._pages = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._pages)
            for state in self._pages:
                self.__dict__.update(state)
                self._decorate(total)
                super().showPage()
            super().save()

        def _decorate(self, total):
            page = self._pageNumber
            self.saveState()
            # Banda negra con logo, nombre y referencia
            self.setFillColor(BAND)
            self.rect(0, PAGE_H - BAND_H, PAGE_W, BAND_H, stroke=0, fill=1)
            self.setFillColor(sheet.accent)
            self.rect(0, PAGE_H - BAND_H - ACCENT_LINE_H, PAGE_W, ACCENT_LINE_H, stroke=0, fill=1)
            x = MARGIN
            if logo is not None and logo_h_px:
                logo_h = 42
                logo_w = logo_h * logo_w_px / logo_h_px
                self.drawImage(logo, x, PAGE_H - BAND_H + (BAND_H - logo_h) / 2, logo_w, logo_h, mask="auto")
                x += logo_w + 12
            name_w = _spaced(self, x, PAGE_H - 30, sheet.brand.name.upper(), "Helvetica-Bold", 16, colors.white, 1.6)
            _spaced(self, x, PAGE_H - 44, "FICHA COMERCIAL", "Helvetica-Bold", 7.5, sheet.accent, 1.3)
            right = PAGE_W - MARGIN
            label = "REFERENCIA" if page == 1 else headline(sheet.prop).upper()
            label = _fit(label, "Helvetica-Bold", 7.5, 1.3, right - (x + name_w + 24))
            _spaced(self, right, PAGE_H - 25, label, "Helvetica-Bold", 7.5, sheet.accent, 1.3, anchor="right")
            _spaced(self, right, PAGE_H - 45, f"Ref. {sheet.ref}", "Helvetica-Bold", 18, colors.white, 0.3,
                    anchor="right")
            # Banda del pie: confidencial + referencia y página
            self.setFillColor(BAND)
            self.rect(0, 0, PAGE_W, FOOTER_H, stroke=0, fill=1)
            _spaced(self, MARGIN, 9, CONFIDENTIAL_TEXT, "Helvetica-Bold", 7, sheet.accent, 1.3)
            _spaced(self, right, 9, f"Ref. {sheet.ref} · Página {page} de {total}", "Helvetica", 7,
                    colors.HexColor("#BBBBBB"), anchor="right")
            self.restoreState()

    return SheetCanvas


# ---------------------------------------------------------------------------
# Entrada
# ---------------------------------------------------------------------------

def build_property_sheet(prop, *, contact_agent=None, company=None, now=None) -> bytes:
    """PDF de la ficha comercial de `prop` (bytes). `contact_agent`: el agente del bloque
    de contacto o None (solo la empresa). `company`: la de la marca (por defecto, la de la
    propiedad). `now`: fecha del pie (UTC naive; por defecto, ahora)."""
    sheet = _Sheet(prop, contact_agent, company, now)
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=MARGIN,
        rightMargin=MARGIN,
        topMargin=TOP_MARGIN,
        bottomMargin=BOTTOM_MARGIN,
        title=f"Ficha comercial · Ref. {sheet.ref}",
        subject=headline(prop),
        author=sheet.brand.name,
        creator=sheet.brand.name,
    )
    doc.build(sheet.story(), canvasmaker=_canvas_class(sheet))
    return buffer.getvalue()
