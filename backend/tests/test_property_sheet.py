"""
Propiedades off-market, fase 4b: ficha comercial en PDF (PLAN_PROPIEDADES_OFF_MARKET.md §3.6, §5 «PDF»).

Fotos en una carpeta temporal (`tmp_path` + monkeypatch de `OFF_MARKET_STORAGE_DIR`):
nada cae en `storage/`. La ruta se llama en proceso con un `Request` armado a mano,
contra PostgreSQL dentro de una transacción externa que se deshace al terminar
(patrón de test_property_files.py). Datos con la marca PYTEST-OFFMARKET.

- Reglas puras: variante A/B, titular, ubicación sin calle, precio y €/m², datos a cero
  ocultos, certificado, nombre del archivo, acento de la marca.
- PDF real: con y sin fotos (empieza por %PDF, 1 o 2 páginas según la variante), contacto
  según quién descarga, sin calle, CP, propietario, honorarios, notas internas ni la
  palabra «off-market» / «no publicado» en el texto (decisión 17), certificado.
- Permisos: admin de otra empresa y propiedad del CRM → 404; el agente de otra empresa
  la descarga (PLAN_OFF_MARKET_PESTANA_AGENTES.md D5).

El contenedor no trae pypdf: el texto se saca de los flujos del PDF (`_pdf_text`) y las
páginas se cuentan por `/Type /Page`; si pypdf estuviera instalado, se usa.

    docker exec moyza_backend python -m pytest tests/test_property_sheet.py -q
"""
import asyncio
import base64
import io
import re
import zlib
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from PIL import Image
from starlette.requests import Request

from app.services import off_market_service as svc
from app.services import property_files_service as files_service
from app.services import property_sheet_generator as gen

MARK = "PYTEST-OFFMARKET"
CITY = f"{MARK} Villaficha"
NOW = datetime(2026, 12, 18, 10, 0)
PHONE_OWNER = "34698700131"   # inventado: los clientes reales no lo tienen
STREET = "Calle Secreta 77, 2º A"
OWNER_NAME = f"{MARK} Dueño Confidencial"
NOTES = f"{MARK} nota interna que no sale"
LONG_DESCRIPTION = f"{MARK} " + ("Vivienda amplia y luminosa con vistas despejadas. " * 20)


# ---------------------------------------------------------------------------
# Lectura del PDF
# ---------------------------------------------------------------------------

def _pdf_pages(data: bytes) -> int:
    try:
        from pypdf import PdfReader
        return len(PdfReader(io.BytesIO(data)).pages)
    except ImportError:
        return len(re.findall(rb"/Type /Page[^s]", data))


def _pdf_text(data: bytes) -> str:
    """Texto del PDF: pypdf si está; si no, las cadenas de los `Tj` de cada flujo
    (reportlab: ASCII85 + Flate, Helvetica en WinAnsi) más título, asunto y autor."""
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        meta = reader.metadata or {}
        return " ".join([page.extract_text() for page in reader.pages]
                        + [str(meta.get(k, "")) for k in ("/Title", "/Subject", "/Author")])
    except ImportError:
        pass

    def unescape(raw: bytes) -> str:
        raw = re.sub(rb"\\([0-7]{1,3})", lambda m: bytes([int(m.group(1), 8)]), raw)
        return re.sub(rb"\\(.)", rb"\1", raw, flags=re.S).decode("cp1252")

    chunks = []
    for obj in data.split(b"endobj"):
        match = re.search(rb"<<(.*?)>>\s*stream\r?\n(.*?)\s*endstream", obj, re.S)
        if not match or b"/Image" in match.group(1):
            continue
        head, body = match.group(1), match.group(2).strip()
        if b"ASCII85Decode" in head:
            body = base64.a85decode(body.removeprefix(b"<~").removesuffix(b"~>"))
        if b"FlateDecode" in head:
            body = zlib.decompress(body)
        chunks += [unescape(m.group(1)) for m in re.finditer(rb"\(((?:\\.|[^\\)])*)\)\s*T[jJ]", body, re.S)]
    chunks += [unescape(m) for m in re.findall(rb"/(?:Title|Subject|Author) \(((?:\\.|[^\\)])*)\)", data)]
    return " ".join(chunks)


def _jpg(color, size=(1200, 800)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG")
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Reglas puras
# ---------------------------------------------------------------------------

def _fake(**kw):
    base = dict(id=1, off_market_ref="10007", title="10007", property_type="piso", business_type="Venta",
                price=Decimal("385000"), moneda="EUR", m2_construidos=Decimal("112"), m2_utiles=None,
                num_dormitorios=3, num_banos_aseos=2, planta="4", num_ascensores=0, num_garaje_aparcam=0,
                num_terrazas=None, num_salones=0, num_armarios=0, num_despachos=0, num_locales=0,
                estado_inmueble="Buen estado", situacion="", zona="El Limonar", city="Málaga",
                provincia="Málaga", address=STREET, cod_postal="29016", description="Bonito.",
                photos=[], details=None)
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.parametrize("photos, length, variant", [
    (0, 10, "A"), (4, 700, "A"), (5, 10, "B"), (2, 701, "B"), (9, 2000, "B"),
])
def test_choose_variant(photos, length, variant):
    prop = _fake(photos=[object()] * photos, description="x" * length)
    assert gen.choose_variant(prop) == variant


def test_titular_ubicacion_y_precio():
    prop = _fake()
    assert gen.headline(prop) == "Piso en venta en El Limonar"
    assert gen.headline(_fake(zona="", business_type="Alquiler")) == "Piso en alquiler en Málaga"
    assert gen.headline(_fake(zona=None, city=None)) == "Piso en venta"
    # Sin calle ni CP; sin repetir la población si la zona se llama igual
    assert gen.location_parts(prop) == ["El Limonar", "Málaga", "Provincia de Málaga"]
    assert gen.location_parts(_fake(zona="málaga")) == ["málaga", "Provincia de Málaga"]
    assert gen.price_text(prop) == "385.000 €"
    assert gen.price_per_m2_text(prop) == "aprox. 3.438 €/m² construido"
    rent = _fake(business_type="Alquiler", price=Decimal("950"))
    assert gen.price_text(rent) == "950 €/mes" and gen.price_per_m2_text(rent) == ""
    # Pie legal: en alquiler no se habla de ITP ni de gastos de compraventa
    assert "compraventa" in gen.legal_price_note(prop) and "ITP" in gen.legal_price_note(prop)
    assert "compraventa" not in gen.legal_price_note(rent) and "renta" in gen.legal_price_note(rent)
    assert gen.price_per_m2_text(_fake(m2_construidos=None)) == ""


def test_caracteristicas_a_cero_ocultas():
    keys = [label for _, _, label in gen.key_features(_fake())]
    assert keys == ["construidos", "dormitorios", "baños", "planta"]
    full = gen.key_features(_fake(num_ascensores=1, num_garaje_aparcam=2, num_terrazas=1, num_dormitorios=1))
    assert ("lift", "Sí", "ascensor") in full and ("car", "2 plazas", "garaje") in full
    assert ("bed", "1", "dormitorio") in full and ("floor", "4ª", "planta") in full
    labels = [label for label, _ in gen.property_rows(_fake())]
    assert "Salones" not in labels and "Garaje" not in labels and "Situación" not in labels


def test_certificado_nombre_y_acento():
    assert gen.energy_text(_fake()) == "Pendiente de aportar"
    assert gen.energy_text(_fake(details=SimpleNamespace(energy_rating="pending"))) == "En trámite"
    assert gen.energy_text(_fake(details=SimpleNamespace(energy_rating="B"))) == "B"
    assert gen.sheet_filename(_fake()) == "Ficha-10007.pdf"
    assert gen.sheet_filename(_fake(off_market_ref=None, title="12/3")) == "Ficha-123.pdf"
    moyza = SimpleNamespace(code="MOYZA", primary_color="#000000")
    moes = SimpleNamespace(code="MOES", primary_color="#8A6D1F")
    assert gen.accent_color(moyza) == gen.MOYZA_GOLD and gen.accent_color(moes) == "#8A6D1F"
    assert gen.initials("Laura Ortega Ruiz") == "LO" and gen.initials("") == "?"


def test_pie_legal_sin_off_market_ni_no_publicado():
    text = (gen.LEGAL_TEXT + gen.CONFIDENTIAL_TEXT + gen.NO_PHOTOS_TEXT).lower()
    assert "off-market" not in text and "off market" not in text and "no publicado" not in text
    assert "generado por" not in text


# ---------------------------------------------------------------------------
# Escenario con base de datos
# ---------------------------------------------------------------------------

@pytest.fixture
def store(tmp_path, monkeypatch):
    from app.core.config import settings
    folder = tmp_path / "off_market"
    monkeypatch.setattr(settings, "OFF_MARKET_STORAGE_DIR", str(folder))
    return folder


@pytest.fixture
def db():
    from sqlalchemy.orm import Session
    from app.db.session import engine
    try:
        connection = engine.connect()
    except Exception as e:  # pragma: no cover - depende del entorno
        pytest.skip(f"Sin base de datos: {e}")
    transaction = connection.begin()
    session = Session(bind=connection, autoflush=False, join_transaction_mode="create_savepoint")
    yield session
    session.close()
    transaction.rollback()
    connection.close()


@pytest.fixture
def env(db, store, monkeypatch):
    """MOYZA y MOES; admin de MOYZA, Ana (captadora) y Bea, agentes de MOYZA; Carla,
    agente solo de MOES; una off-market de MOYZA sin fotos y una propiedad del CRM."""
    from app.core.config import settings
    from app.models.agent import Agent
    from app.models.client import Client
    from app.models.company import Company
    from app.models.property import Property
    from app.models.role import Role
    from app.models.user import User

    monkeypatch.setattr(settings, "PROPERTY_NEW_NOTIFY_ENABLED", False)

    moyza = db.query(Company).filter_by(code="MOYZA").one()
    moes = db.query(Company).filter_by(code="MOES").one()
    moyza.ref_prefix, moes.ref_prefix = 1, 2
    admin_role = db.query(Role).filter(Role.name.ilike("admin")).first()
    agent_role = db.query(Role).filter(Role.name.ilike("agent")).first()

    admin = User(email="pytest.offms.admin@example.com", full_name="Admin OFFMS", hashed_password="x",
                 is_active=True, role=admin_role)
    admin.companies.append(moyza)
    users, agents = {}, {}
    for key, company, phone in (("ana", moyza, "34600111222"), ("bea", moyza, "34600333444"),
                                ("carla", moes, "34600555666")):
        email = f"pytest.offms.{key}@example.com"
        users[key] = User(email=email, full_name=key.title(), hashed_password="x", is_active=True,
                          role=agent_role)
        users[key].companies.append(company)
        agents[key] = Agent(name=f"{MARK} {key.title()} Agente", email=email, phone=phone, is_active=True)
        agents[key].companies.append(company)
    owner = Client(name=OWNER_NAME, phone=PHONE_OWNER, status="Activo")
    owner.companies.append(moyza)
    db.add_all([admin, owner, *users.values(), *agents.values()])
    db.flush()

    crm = Property(title=f"{MARK} CRM 3334", referencia="93334", address="Calle CRM 3", city=CITY,
                   property_type="Piso", business_type="Venta", price=99000, status="Activa",
                   company_id=moyza.id, agent_id=agents["ana"].id, client_id=owner.id)
    db.add(crm)
    db.flush()

    form = {
        "property_type": "Piso", "business_type": "Venta", "price": "150.000", "moneda": "EUR",
        "address": STREET, "city": CITY, "zona": "Centro", "cod_postal": "23001", "pais": "España",
        "m2_construidos": "95", "num_dormitorios": "3", "num_banos_aseos": "2", "num_ascensores": "0",
        "description": f"{MARK} Piso para la ficha", "agent_id": str(agents["ana"].id), "owner_mode": "list",
        "client_id": str(owner.id), "fees": "3", "fees_unit": "%", "exclusive": "1", "exclusive_months": "6",
        "internal_notes": NOTES, "llaves": f"{MARK} llaves en la oficina", "mandato_acuerdo": f"{MARK} mandato",
        "ref_catastral": "9872023VH5797S0001WX", "energy_rating": "B", "has_pool": "1",
    }
    prop = svc.create(db, moyza, admin, form, now=NOW)
    db.commit()
    return SimpleNamespace(db=db, store=store, moyza=moyza, moes=moes, admin=admin, users=users,
                           agents=agents, owner=owner, crm=crm, prop=prop)


def _add_photos(env, count, prop=None):
    prop = prop or env.prop
    done = 0
    while done < count:
        batch = min(10, count - done)
        uploads = [SimpleNamespace(filename=f"foto{done + i}.jpg",
                                   file=io.BytesIO(_jpg(((done + i) * 25 % 255, 120, 90))))
                   for i in range(batch)]
        result = files_service.upload(env.db, prop, "photo", uploads, env.admin)
        assert len(result.saved) == batch
        done += batch
    env.db.expire_all()


def _request(user, path, company):
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    return Request({
        "type": "http", "method": "GET", "scheme": "http", "server": ("testserver", 80),
        "path": path, "root_path": "", "query_string": b"", "headers": [(b"host", b"testserver")],
        "state": {"user": user, "company": company, "allowed_companies": [company],
                  "company_ids": [company.id], "unified_view": False},
    }, receive)


def _download(env, user=None, company=None, prop=None):
    from app.web.routes.property_sheet import property_sheet_pdf
    prop = prop or env.prop
    request = _request(user or env.admin, f"/properties/{prop.id}/sheet.pdf", company or env.moyza)
    return asyncio.run(property_sheet_pdf(prop.id, request, db=env.db))


def _assert_confidential(text):
    """Nada que no deba salir (D8, decisiones 1, 5 y 17)."""
    lower = text.lower()
    assert "Calle Secreta" not in text and "23001" not in text
    assert OWNER_NAME not in text and PHONE_OWNER not in text.replace(" ", "")
    assert NOTES not in text and "Honorarios" not in text and "3 %" not in text and "Exclusiva" not in text
    assert "llaves en la oficina" not in text and "mandato" not in lower
    assert "9872023VH5797S0001WX" not in text and "catastral" not in lower
    assert "off-market" not in lower and "off market" not in lower and "no publicado" not in lower


def test_sin_fotos_una_pagina_con_el_bloque_y_descarga(env):
    response = _download(env)
    assert response.status_code == 200
    assert response.media_type == "application/pdf"
    ref = env.prop.off_market_ref
    assert response.headers["content-disposition"] == f'attachment; filename="Ficha-{ref}.pdf"'
    data = response.body
    assert data.startswith(b"%PDF") and _pdf_pages(data) == 1
    text = _pdf_text(data)
    assert "Fotografías disponibles bajo petición" in text
    assert "Piso en venta en Centro" in text and "150.000 €" in text
    assert f"Ref. {ref}" in text and "DOCUMENTO CONFIDENCIAL" in text
    assert "Certificado energético" in text and "Página 1 de 1" in text
    assert "Provincia de Jaén" in text
    _assert_confidential(text)


def test_con_dos_fotos_variante_a_y_con_nueve_variante_b(env):
    _add_photos(env, 2)
    data = _download(env).body
    assert gen.choose_variant(env.prop) == "A"
    assert _pdf_pages(data) == 1
    assert "Fotografías disponibles bajo petición" not in _pdf_text(data)

    _add_photos(env, 7)
    env.db.refresh(env.prop)
    assert len(env.prop.photos) == 9 and gen.choose_variant(env.prop) == "B"
    data = _download(env).body
    assert data.startswith(b"%PDF") and _pdf_pages(data) == 2
    assert len(data) < 2 * 1024 * 1024
    text = _pdf_text(data)
    assert "Galería · 9 fotografías".upper() in text.upper() and "Página 2 de 2" in text
    _assert_confidential(text)


def test_descripcion_larga_variante_b_sin_fotos(env):
    from app.models.property import Property
    env.db.query(Property).filter_by(id=env.prop.id).update({"description": LONG_DESCRIPTION})
    env.db.commit()
    env.db.expire_all()
    data = _download(env).body
    assert _pdf_pages(data) == 2
    text = _pdf_text(data)
    assert "Fotografías disponibles bajo petición" in text and "Pendiente de aportar" not in text
    _assert_confidential(text)


def test_contacto_segun_quien_descarga(env):
    ana, bea = env.agents["ana"].name, env.agents["bea"].name
    # Admin: el captador
    text = _pdf_text(_download(env).body)
    assert ana in text and "+34 600 111 222" in text and bea not in text
    # Agente que descarga: él, aunque no sea el captador
    text = _pdf_text(_download(env, user=env.users["bea"]).body)
    assert bea in text and ana not in text
    # Captador de baja y descarga el admin: solo la empresa (su teléfono siempre)
    env.agents["ana"].is_active = False
    env.db.commit()
    text = _pdf_text(_download(env).body)
    assert ana not in text and bea not in text
    assert "Información y visitas" in text and "Tel." in text


def test_contacto_sin_ficha_de_agente_usa_el_captador(env):
    from app.web.routes.property_sheet import contact_agent_for
    nobody = SimpleNamespace(email="pytest.offms.nadie@example.com",
                             role=SimpleNamespace(name="agent"))
    assert contact_agent_for(env.db, env.prop, nobody).id == env.agents["ana"].id
    assert contact_agent_for(env.db, env.prop, env.users["bea"]).id == env.agents["bea"].id
    assert contact_agent_for(env.db, env.prop, env.admin).id == env.agents["ana"].id


def test_certificado_en_tramite_y_vacio(env):
    env.prop.details.energy_rating = "pending"
    env.db.commit()
    assert "En trámite" in _pdf_text(_download(env).body)
    env.prop.details.energy_rating = None
    env.db.commit()
    assert "Pendiente de aportar" in _pdf_text(_download(env).body)


def test_admin_de_otra_empresa_y_crm_dan_404(env):
    assert _download(env, company=env.moes).status_code == 404
    assert _download(env, prop=env.crm).status_code == 404
    assert _download(env, user=env.users["carla"], company=env.moes, prop=env.crm).status_code == 404
    assert _download(env, user=env.users["ana"]).status_code == 200


def test_agente_de_otra_empresa_la_descarga_con_su_contacto(env):
    # Pestaña «Off-market» de los agentes (PLAN_OFF_MARKET_PESTANA_AGENTES.md D5)
    response = _download(env, user=env.users["carla"], company=env.moes)
    assert response.status_code == 200
    text = _pdf_text(response.body)
    assert env.agents["carla"].name in text and env.agents["ana"].name not in text
    _assert_confidential(text)


def test_propiedad_sin_detalles_se_genera(env):
    from app.models.property_off_market_detail import PropertyOffMarketDetail
    env.db.query(PropertyOffMarketDetail).filter_by(property_id=env.prop.id).delete()
    env.db.commit()
    env.db.expire_all()
    assert env.prop.details is None
    data = _download(env).body
    assert data.startswith(b"%PDF") and "Pendiente de aportar" in _pdf_text(data)


def test_generador_directo_con_la_marca_de_moes(env):
    _add_photos(env, 1)
    data = gen.build_property_sheet(env.prop, contact_agent=None, company=env.moes, now=NOW)
    text = _pdf_text(data)
    assert "MOES PREMIUM" in text and "18/12/2026 a las 11:00" in text
    _assert_confidential(text)


# ---------------------------------------------------------------------------
# Fase 5: textos que Helvetica no pinta y fotos que faltan en disco
# ---------------------------------------------------------------------------

def test_pdf_safe_quita_emojis_y_conserva_acentos():
    assert gen.pdf_safe("Ático 😀🏠✨ con «vistas» — 3 > 2 & más") == "Ático con «vistas» — 3 > 2 & más"
    assert gen.pdf_safe("línea 1\nlínea\t2") == "línea 1\nlínea\t2"
    assert gen.pdf_safe("a\x0bb ≈ c") == "ab c"
    assert gen.headline(_fake(property_type="Piso ✨", zona="Playa 🌊")) == "Piso en venta en Playa"
    assert gen.location_parts(_fake(zona="🌊", city="Málaga")) == ["Málaga", "Provincia de Málaga"]


def test_emojis_y_caracteres_especiales_no_rompen_el_pdf(env):
    env.prop.description = "Precioso piso & terraza <grande> 😀🏠 con «vistas»\nSegunda línea ✨ fin"
    env.prop.zona = "Centro & <Río> 🌊"
    env.db.commit()
    data = _download(env).body
    # El extractor parte el texto justificado en trozos: se compara sin espacios
    compact = "".join(_pdf_text(data).split())
    assert data.startswith(b"%PDF")
    assert "Preciosopiso&terraza<grande>con«vistas»" in compact
    assert "Segundalíneafin" in compact and "Centro&<Río>" in compact


def test_foto_borrada_a_mano_no_rompe_el_pdf(env, store):
    _add_photos(env, 3)
    cover = env.prop.cover_photo
    (store / cover.stored_path).unlink()
    data = _download(env).body
    assert data.startswith(b"%PDF") and _pdf_pages(data) == 1
    assert "Foto no disponible" in _pdf_text(data)
