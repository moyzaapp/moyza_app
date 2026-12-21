"""
Propiedades off-market, fase 3: fotos y documentos (PLAN_PROPIEDADES_OFF_MARKET.md §3.4, §3.5, §5 «Archivos»).

Almacenamiento en una carpeta temporal (`tmp_path` + monkeypatch de
`OFF_MARKET_STORAGE_DIR`): nada cae en `storage/`. Las rutas se llaman en
proceso con un `Request` armado a mano (multipart construido aquí), contra
PostgreSQL dentro de una transacción externa que se deshace al terminar
(patrón de test_off_market_routes.py; los commit del servicio solo cierran
savepoints). Datos con la marca PYTEST-OFFMARKET.

- Disco: redimensionado a 1600 px y miniatura de 400 px, PNG transparente a
  JPEG sobre blanco, orientación EXIF, tipos y tamaño rechazados (también un
  .jpg que es texto), ruta que se sale de la carpeta, borrado de la carpeta.
- Rutas: subida con portada y orden, subida con archivos rechazados (flash con
  el nombre y el motivo), más de 10 por envío, cupo lleno, cambio de portada
  (siempre una), orden con flechas y con el JS, borrado que borra el disco y
  pasa la portada, documentos como descarga con su nombre.
- Permisos: el agente ve y no sube ni borra; otra empresa y una del CRM 404;
  /storage/off_market da 404 en AuthMiddleware.
- Ficha y listado: galería, controles solo para el admin, estado vacío, flash
  en su bloque; portada en el listado. Actividad: reglas y GET fuera del log.

    docker exec moyza_backend python -m pytest tests/test_property_files.py -q
"""
import asyncio
import io
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image
from starlette.requests import Request

from app.core.constants import PropertyFileKind
from app.services import off_market_service as svc
from app.services import property_files_storage as storage
from app.web.utils.flash import FLASH_COOKIE_NAME, decode_flash

MARK = "PYTEST-OFFMARKET"
CITY = f"{MARK} Villafotos"
NOW = datetime(2026, 12, 18, 10, 0)
PHONE_OWNER = "34698700121"   # inventado: los clientes reales no lo tienen


# ---------------------------------------------------------------------------
# Imágenes de prueba
# ---------------------------------------------------------------------------

def _jpg(size=(800, 600), color=(200, 60, 40), orientation=None) -> bytes:
    image = Image.new("RGB", size, color)
    buffer = io.BytesIO()
    if orientation:
        exif = Image.Exif()
        exif[0x0112] = orientation
        image.save(buffer, "JPEG", exif=exif)
    else:
        image.save(buffer, "JPEG")
    return buffer.getvalue()


def _png_transparent(size=(300, 200)) -> bytes:
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    for x in range(50):
        for y in range(50):
            image.putpixel((x, y), (0, 0, 255, 255))
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def _upload(name, data):
    return SimpleNamespace(filename=name, file=io.BytesIO(data))


@pytest.fixture
def store(tmp_path, monkeypatch):
    from app.core.config import settings
    folder = tmp_path / "off_market"
    monkeypatch.setattr(settings, "OFF_MARKET_STORAGE_DIR", str(folder))
    return folder


def _open(path: Path) -> Image.Image:
    image = Image.open(path)
    image.load()
    return image


# ---------------------------------------------------------------------------
# Disco
# ---------------------------------------------------------------------------

def test_foto_grande_se_redimensiona_y_genera_miniatura(store):
    stored = storage.save_photo(7, _upload("salón.JPG", _jpg((3200, 2000))))
    assert stored.original_name == "salón.JPG" and stored.content_type == "image/jpeg"
    assert stored.stored_path.startswith("7/photos/") and stored.stored_path.endswith(".jpg")
    assert stored.thumb_path.startswith("7/thumbs/")
    photo = _open(store / stored.stored_path)
    thumb = _open(store / stored.thumb_path)
    assert photo.format == "JPEG" and max(photo.size) == 1600 and photo.size == (1600, 1000)
    assert thumb.format == "JPEG" and max(thumb.size) == 400
    assert stored.size_bytes == (store / stored.stored_path).stat().st_size


def test_foto_pequena_no_se_amplia(store):
    stored = storage.save_photo(7, _upload("p.jpg", _jpg((640, 480))))
    assert _open(store / stored.stored_path).size == (640, 480)
    assert max(_open(store / stored.thumb_path).size) == 400


def test_png_transparente_pasa_a_jpeg_sobre_blanco(store):
    stored = storage.save_photo(7, _upload("plano.png", _png_transparent()))
    photo = _open(store / stored.stored_path)
    assert photo.format == "JPEG" and photo.mode == "RGB"
    r, g, b = photo.getpixel((250, 150))       # zona transparente
    assert min(r, g, b) > 240
    r, g, b = photo.getpixel((10, 10))         # zona azul opaca
    assert b > 200 and r < 60


def test_orientacion_exif_corregida(store):
    # 200 x 100 con orientación 6 (girada 90º): se ve de pie, 100 x 200
    stored = storage.save_photo(7, _upload("movil.jpg", _jpg((200, 100), orientation=6)))
    assert _open(store / stored.stored_path).size == (100, 200)


@pytest.mark.parametrize("name, data, reason", [
    ("plano.gif", b"GIF89a....", storage._TYPE_ERRORS[PropertyFileKind.PHOTO]),
    ("contrato.pdf", PDF, storage._TYPE_ERRORS[PropertyFileKind.PHOTO]),
    ("falsa.jpg", b"esto es texto, no una foto", storage.IMAGE_ERROR),
    ("falsa.png", _jpg(), storage.IMAGE_ERROR),            # JPEG con extensión .png
    ("rota.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 50, storage.IMAGE_ERROR),  # cabecera buena, imagen rota
    ("vacia.jpg", b"", storage.EMPTY_ERROR),
    ("sin_extension", _jpg(), storage._TYPE_ERRORS[PropertyFileKind.PHOTO]),
])
def test_fotos_rechazadas(store, name, data, reason):
    with pytest.raises(storage.UploadError) as error:
        storage.save_photo(7, _upload(name, data))
    assert str(error.value) == reason
    assert not [p for p in store.rglob("*") if p.is_file()]


def test_mas_de_10_mb_se_corta(store):
    big = b"\xff\xd8\xff" + b"\x00" * (storage.MAX_FILE_BYTES - 2)
    with pytest.raises(storage.UploadError) as error:
        storage.save_photo(7, _upload("enorme.jpg", big))
    assert str(error.value) == storage.SIZE_ERROR
    with pytest.raises(storage.UploadError):
        storage.save_document(7, _upload("enorme.pdf", b"%PDF-" + b"0" * storage.MAX_FILE_BYTES))


def test_documentos_pdf_jpg_png_tal_cual(store):
    pdf = storage.save_document(9, _upload("C:\\Users\\ana\\Nota simple.pdf", PDF))
    assert pdf.original_name == "Nota simple.pdf" and pdf.content_type == "application/pdf"
    assert pdf.thumb_path is None and pdf.stored_path.startswith("9/documents/")
    assert (store / pdf.stored_path).read_bytes() == PDF
    jpg = storage.save_document(9, _upload("dni.jpeg", _jpg()))
    assert jpg.content_type == "image/jpeg" and jpg.stored_path.endswith(".jpg")
    for name, data in (("falso.pdf", b"no soy un pdf"), ("hoja.docx", b"PK\x03\x04")):
        with pytest.raises(storage.UploadError):
            storage.save_document(9, _upload(name, data))


def test_ruta_fuera_de_la_carpeta_no_vale(store):
    assert storage.absolute_path("../../etc/passwd") is None
    assert storage.absolute_path("/etc/passwd") is None
    assert storage.absolute_path("") is None
    assert storage.absolute_path("3/photos/a.jpg") == (store / "3/photos/a.jpg").resolve()


def test_delete_property_files_borra_la_carpeta(store):
    storage.save_photo(11, _upload("a.jpg", _jpg()))
    storage.save_document(11, _upload("b.pdf", PDF))
    storage.save_photo(12, _upload("c.jpg", _jpg()))
    storage.delete_property_files(11)
    assert not (store / "11").exists() and (store / "12").exists()
    storage.delete_property_files(999)   # sin carpeta: no falla


# ---------------------------------------------------------------------------
# Escenario con base de datos
# ---------------------------------------------------------------------------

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
    """MOYZA y MOES; admin de MOYZA, admin solo de MOES, Ana (agente de MOYZA,
    captadora); una off-market de MOYZA sin fotos y una propiedad del CRM."""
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

    admin = User(email="pytest.offmf.admin@example.com", full_name="Admin OFFMF", hashed_password="x",
                 is_active=True, role=admin_role)
    admin.companies.append(moyza)
    admin_moes = User(email="pytest.offmf.adminmoes@example.com", full_name="Admin MOES OFFMF",
                      hashed_password="x", is_active=True, role=admin_role)
    admin_moes.companies.append(moes)
    ana_user = User(email="pytest.offmf.ana@example.com", full_name="Ana", hashed_password="x",
                    is_active=True, role=agent_role)
    ana_user.companies.append(moyza)
    ana = Agent(name=f"{MARK} Ana", email="pytest.offmf.ana@example.com", is_active=True)
    ana.companies.append(moyza)
    owner = Client(name=f"{MARK} Dueño", phone=PHONE_OWNER, status="Activo")
    owner.companies.append(moyza)
    db.add_all([admin, admin_moes, ana_user, ana, owner])
    db.flush()

    crm = Property(title=f"{MARK} CRM 2224", referencia="92224", address="Calle CRM 2", city=CITY,
                   property_type="Piso", business_type="Venta", price=99000, status="Activa",
                   company_id=moyza.id, agent_id=ana.id, client_id=owner.id)
    db.add(crm)
    db.flush()

    form = {
        "property_type": "Piso", "business_type": "Venta", "price": "180.000", "moneda": "EUR",
        "address": "Calle Fotos 3", "city": CITY, "zona": "Centro", "cod_postal": "23001", "pais": "España",
        "m2_construidos": "90", "num_dormitorios": "3", "num_banos_aseos": "2",
        "description": f"{MARK} Piso con fotos", "agent_id": str(ana.id), "owner_mode": "list",
        "client_id": str(owner.id),
    }
    prop = svc.create(db, moyza, admin, form, now=NOW)
    db.commit()
    return SimpleNamespace(db=db, store=store, moyza=moyza, moes=moes, admin=admin, admin_moes=admin_moes,
                           ana_user=ana_user, ana=ana, owner=owner, crm=crm, prop=prop)


def _request(user, path, company, method="GET", body=b"", content_type=None, query="", headers=None,
             flash_messages=None):
    raw_headers = [(b"host", b"testserver")]
    if content_type:
        raw_headers.append((b"content-type", content_type.encode()))
    for key, value in (headers or {}).items():
        raw_headers.append((key.lower().encode(), value.encode()))

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    state = {"user": user, "company": company, "allowed_companies": [company],
             "company_ids": [company.id], "unified_view": False}
    if flash_messages is not None:
        state["flash_messages"] = flash_messages
    return Request({
        "type": "http", "method": method, "scheme": "http", "server": ("testserver", 80),
        "path": path, "root_path": "", "query_string": query.encode(), "headers": raw_headers,
        "state": state,
    }, receive)


def _multipart(fields=(), files=()):
    boundary = "pytestOffMarketBoundary"
    parts = []
    for name, value in fields:
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    for filename, data, content_type in files:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="files"; filename="{filename}"\r\n'
            f'Content-Type: {content_type}\r\n\r\n'.encode() + data + b"\r\n"
        )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _urlencoded(fields):
    from urllib.parse import urlencode
    return urlencode(fields).encode(), "application/x-www-form-urlencoded"


def _flash(response):
    cookie = response.headers.get("set-cookie", "")
    if f"{FLASH_COOKIE_NAME}=" not in cookie:
        return None
    raw = cookie.split(f"{FLASH_COOKIE_NAME}=", 1)[1].split(";", 1)[0].strip('"')
    return decode_flash(raw)[0]


def _upload_route(env, files, kind="photo", user=None, company=None, prop=None):
    from app.web.routes.property_files import upload_property_files
    prop = prop or env.prop
    body, content_type = _multipart([("kind", kind)], files)
    request = _request(user or env.admin, f"/properties/{prop.id}/files", company or env.moyza, "POST",
                       body, content_type)
    return asyncio.run(upload_property_files(prop.id, request, db=env.db)), request


def _post(env, handler_name, path, *args, fields=None, user=None, company=None, headers=None):
    from app.web.routes import property_files
    body, content_type = _urlencoded(fields or {})
    request = _request(user or env.admin, path, company or env.moyza, "POST", body, content_type,
                       headers=headers)
    return asyncio.run(getattr(property_files, handler_name)(*args, request, db=env.db)), request


def _get_file(env, file_id, size="", user=None, company=None, prop=None):
    from app.web.routes.property_files import property_file
    prop = prop or env.prop
    request = _request(user or env.admin, f"/properties/{prop.id}/files/{file_id}", company or env.moyza,
                       query=f"size={size}" if size else "")
    return asyncio.run(property_file(prop.id, file_id, request, size=size, db=env.db))


def _photos(env, prop=None):
    from app.services.property_files_service import files_of
    return files_of(env.db, (prop or env.prop).id, PropertyFileKind.PHOTO)


def _three_photos(env):
    response, _ = _upload_route(env, [(f"f{i}.jpg", _jpg(color=(i * 60, 10, 10)), "image/jpeg") for i in range(3)])
    assert response.status_code == 303
    return _photos(env)


# ---------------------------------------------------------------------------
# Subida
# ---------------------------------------------------------------------------

def test_admin_sube_fotos_primera_portada_y_en_orden(env):
    response, request = _upload_route(env, [
        ("fachada.jpg", _jpg((2400, 1600)), "image/jpeg"),
        ("plano.png", _png_transparent(), "image/png"),
    ])
    assert response.status_code == 303
    assert response.headers["location"] == f"/properties/{env.prop.id}#off-market-photos"
    assert _flash(response) == {"category": "success", "message": "Se subieron 2 fotos",
                                "target": "off-market-photos"}
    assert request.state.activity_path == f"/properties/{env.prop.id}/files/photos"

    photos = _photos(env)
    assert [p.original_name for p in photos] == ["fachada.jpg", "plano.png"]
    assert [p.position for p in photos] == [0, 1]
    assert [p.is_cover for p in photos] == [True, False]
    assert all(p.uploaded_by == env.admin.id and p.content_type == "image/jpeg" for p in photos)
    for photo in photos:
        assert (env.store / photo.stored_path).is_file() and (env.store / photo.thumb_path).is_file()
        assert photo.stored_path.startswith(f"{env.prop.id}/photos/")
    assert max(_open(env.store / photos[0].stored_path).size) == 1600

    # La segunda tanda sigue el orden y no cambia la portada
    _upload_route(env, [("cocina.jpg", _jpg(), "image/jpeg")])
    photos = _photos(env)
    assert [p.position for p in photos] == [0, 1, 2] and sum(p.is_cover for p in photos) == 1
    assert photos[0].is_cover


def test_subida_con_archivos_rechazados_dice_cual_y_por_que(env):
    response, request = _upload_route(env, [
        ("buena.jpg", _jpg(), "image/jpeg"),
        ("falsa.jpg", b"texto que no es una foto", "image/jpeg"),
        ("plano.gif", b"GIF89a", "image/gif"),
    ])
    flash = _flash(response)
    assert flash["category"] == "warning" and flash["target"] == "off-market-photos"
    assert flash["message"] == "Se subió 1 foto; 2 no se subieron"
    assert flash["details"] == [
        f"«falsa.jpg»: {storage.IMAGE_ERROR}",
        f"«plano.gif»: {storage._TYPE_ERRORS[PropertyFileKind.PHOTO]}",
    ]
    assert [p.original_name for p in _photos(env)] == ["buena.jpg"]
    # Solo quedan en disco la foto buena y su miniatura
    assert len([p for p in env.store.rglob("*") if p.is_file()]) == 2

    response, request = _upload_route(env, [("mala.jpg", b"nada", "image/jpeg")])
    flash = _flash(response)
    assert flash["category"] == "error" and flash["message"] == "No se subió el archivo"
    assert flash["details"] == [f"«mala.jpg»: {storage.IMAGE_ERROR}"]
    # Sin nada guardado, la actividad queda como intento
    assert getattr(request.state, "activity_path", None) is None


def test_mas_de_10_por_envio_no_sube_ninguno(env):
    files = [(f"f{i}.jpg", _jpg((100, 100)), "image/jpeg") for i in range(11)]
    response, _ = _upload_route(env, files)
    flash = _flash(response)
    assert flash["category"] == "error" and "como mucho 10" in flash["message"]
    assert _photos(env) == []
    assert not [p for p in env.store.rglob("*") if p.is_file()]


def test_sin_archivo_elegido(env):
    response, _ = _upload_route(env, [("", b"", "application/octet-stream")])
    assert _flash(response)["message"] == "Elige al menos una foto."


def test_cupo_de_fotos_lleno(env, monkeypatch):
    from app.services import property_files_service as files_service
    monkeypatch.setitem(files_service.MAX_PER_PROPERTY, PropertyFileKind.PHOTO, 2)
    response, _ = _upload_route(env, [(f"f{i}.jpg", _jpg((100, 100)), "image/jpeg") for i in range(3)])
    flash = _flash(response)
    assert flash["category"] == "warning"
    assert flash["details"] == ["«f2.jpg»: ya hay 2 fotos, el máximo por propiedad"]
    assert len(_photos(env)) == 2


def test_documentos_se_suben_y_se_descargan_con_su_nombre(env):
    response, request = _upload_route(env, [("Nota simple.pdf", PDF, "application/pdf"),
                                            ("hoja.docx", b"PK\x03\x04", "application/octet-stream")],
                                      kind="document")
    flash = _flash(response)
    assert response.headers["location"].endswith("#off-market-documents")
    assert flash["target"] == "off-market-documents" and flash["category"] == "warning"
    assert flash["details"] == [f"«hoja.docx»: {storage._TYPE_ERRORS[PropertyFileKind.DOCUMENT]}"]
    assert request.state.activity_path == f"/properties/{env.prop.id}/files/documents"
    env.db.expire_all()
    doc = env.prop.documents[0]
    assert doc.original_name == "Nota simple.pdf" and doc.thumb_path is None and not doc.is_cover
    assert env.prop.photos == []

    response = _get_file(env, doc.id)
    assert response.status_code == 200 and response.media_type == "application/pdf"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith("attachment") and "Nota%20simple.pdf" in disposition


def test_foto_se_ve_inline_y_la_miniatura_con_size_thumb(env):
    photo = _three_photos(env)[0]
    full = _get_file(env, photo.id)
    thumb = _get_file(env, photo.id, size="thumb")
    assert full.status_code == 200 and full.media_type == "image/jpeg"
    assert full.headers["content-disposition"].startswith("inline")
    assert Path(full.path) == (env.store / photo.stored_path).resolve()
    assert Path(thumb.path) == (env.store / photo.thumb_path).resolve()
    assert "private" in full.headers["cache-control"]


# ---------------------------------------------------------------------------
# Portada, orden y borrado
# ---------------------------------------------------------------------------

def test_cambiar_portada_deja_una_sola(env):
    photos = _three_photos(env)
    third = photos[2]
    response, request = _post(env, "set_property_cover", f"/properties/{env.prop.id}/files/{third.id}/cover",
                              env.prop.id, third.id)
    assert response.status_code == 303
    assert _flash(response) == {"category": "success", "message": "Portada cambiada", "target": "off-market-photos"}
    env.db.expire_all()
    photos = _photos(env)
    assert [p.is_cover for p in photos] == [False, False, True]
    assert env.prop.cover_photo.id == third.id
    # Un documento no puede ser portada
    _upload_route(env, [("a.pdf", PDF, "application/pdf")], kind="document")
    doc = env.prop.documents[0]
    response, _ = _post(env, "set_property_cover", "/x", env.prop.id, doc.id)
    assert _flash(response)["category"] == "error"
    env.db.expire_all()
    assert sum(p.is_cover for p in _photos(env)) == 1


def test_ordenar_con_flechas_y_con_el_js(env):
    a, b, c = _three_photos(env)
    path = f"/properties/{env.prop.id}/files/reorder"
    # Flecha (sin JS): c sube un puesto
    response, _ = _post(env, "reorder_property_files", path, env.prop.id,
                        fields={"file_id": c.id, "direction": "up"})
    assert response.status_code == 303 and response.headers["location"].endswith("#off-market-photos")
    env.db.expire_all()
    assert [p.id for p in _photos(env)] == [a.id, c.id, b.id]
    # En el borde no hace nada
    _post(env, "reorder_property_files", path, env.prop.id, fields={"file_id": a.id, "direction": "up"})
    env.db.expire_all()
    assert [p.id for p in _photos(env)] == [a.id, c.id, b.id]
    # El JS manda el orden completo y recibe JSON
    response, request = _post(env, "reorder_property_files", path, env.prop.id,
                              fields={"order": f"{b.id},{a.id},{c.id}"}, headers={"X-Requested-With": "fetch"})
    assert response.status_code == 200 and json.loads(response.body) == {"ok": True}
    env.db.expire_all()
    photos = _photos(env)
    assert [p.id for p in photos] == [b.id, a.id, c.id] and [p.position for p in photos] == [0, 1, 2]
    # La portada no cambia al ordenar
    assert [p.is_cover for p in photos] == [False, True, False]
    # Un orden que no es el conjunto de fotos se rechaza
    response, _ = _post(env, "reorder_property_files", path, env.prop.id,
                        fields={"order": f"{b.id},{a.id}"}, headers={"X-Requested-With": "fetch"})
    assert response.status_code == 400 and json.loads(response.body)["ok"] is False


def test_borrar_foto_borra_el_disco_y_pasa_la_portada(env):
    a, b, c = _three_photos(env)
    files_a = (env.store / a.stored_path, env.store / a.thumb_path)
    assert all(p.is_file() for p in files_a)
    response, request = _post(env, "delete_property_file", f"/properties/{env.prop.id}/files/{a.id}/delete",
                              env.prop.id, a.id)
    assert response.status_code == 303
    assert _flash(response)["message"] == "Foto borrada"
    assert request.state.activity_path == f"/properties/{env.prop.id}/photos/{a.id}/delete"
    assert not any(p.exists() for p in files_a)
    env.db.expire_all()
    photos = _photos(env)
    assert [p.id for p in photos] == [b.id, c.id] and [p.position for p in photos] == [0, 1]
    assert photos[0].is_cover and sum(p.is_cover for p in photos) == 1
    # Ya no existe
    assert _get_file(env, a.id).status_code == 404


def test_borrar_documento_borra_el_disco(env):
    _upload_route(env, [("contrato.pdf", PDF, "application/pdf")], kind="document")
    doc = env.prop.documents[0]
    path = env.store / doc.stored_path
    assert path.is_file()
    response, request = _post(env, "delete_property_file", "/x", env.prop.id, doc.id)
    assert _flash(response)["message"] == "Documento «contrato.pdf» borrado"
    assert request.state.activity_path == f"/properties/{env.prop.id}/documents/{doc.id}/delete"
    assert not path.exists()
    env.db.expire_all()
    assert env.prop.documents == []


# ---------------------------------------------------------------------------
# Permisos
# ---------------------------------------------------------------------------

def test_agente_ve_las_fotos_y_no_sube_ni_borra(env):
    photo = _three_photos(env)[0]
    assert _get_file(env, photo.id, user=env.ana_user).status_code == 200
    assert _get_file(env, photo.id, size="thumb", user=env.ana_user).status_code == 200
    # Los documentos son solo del admin por ahora: para el agente no existen
    _upload_route(env, [("Nota simple.pdf", PDF, "application/pdf")], kind="document")
    doc = env.prop.documents[0]
    assert _get_file(env, doc.id).status_code == 200
    assert _get_file(env, doc.id, user=env.ana_user).status_code == 404

    response, _ = _upload_route(env, [("x.jpg", _jpg(), "image/jpeg")], user=env.ana_user)
    assert response.status_code == 302 and response.headers["location"] == f"/properties/{env.prop.id}"
    assert _flash(response)["category"] == "error"
    for handler, args, fields in (
        ("delete_property_file", (env.prop.id, photo.id), {}),
        ("set_property_cover", (env.prop.id, photo.id), {}),
        ("reorder_property_files", (env.prop.id,), {"file_id": photo.id, "direction": "down"}),
    ):
        response, _ = _post(env, handler, "/x", *args, fields=fields, user=env.ana_user)
        assert response.status_code == 302, handler
    response, _ = _post(env, "reorder_property_files", "/x", env.prop.id, fields={"order": "1"},
                        user=env.ana_user, headers={"X-Requested-With": "fetch"})
    assert response.status_code == 403
    env.db.expire_all()
    assert len(_photos(env)) == 3 and _photos(env)[0].id == photo.id


def test_otra_empresa_y_crm_dan_404(env):
    photo = _three_photos(env)[0]
    # Admin de la otra empresa
    assert _get_file(env, photo.id, user=env.admin_moes, company=env.moes).status_code == 404
    response, _ = _upload_route(env, [("x.jpg", _jpg(), "image/jpeg")], user=env.admin_moes, company=env.moes)
    assert response.status_code == 404
    response, _ = _post(env, "delete_property_file", "/x", env.prop.id, photo.id,
                        user=env.admin_moes, company=env.moes)
    assert response.status_code == 404
    # Una propiedad del CRM no tiene archivos
    response, _ = _upload_route(env, [("x.jpg", _jpg(), "image/jpeg")], prop=env.crm)
    assert response.status_code == 404
    assert _get_file(env, photo.id, prop=env.crm).status_code == 404
    # Un archivo de otra propiedad pedido con este id de propiedad
    other = svc.create(env.db, env.moyza, env.admin, {
        "property_type": "Piso", "business_type": "Venta", "price": "100000", "address": "Calle Otra 1",
        "city": CITY, "cod_postal": "23001", "m2_construidos": "50", "num_dormitorios": "1",
        "num_banos_aseos": "1", "description": f"{MARK} otra", "agent_id": str(env.ana.id),
        "owner_mode": "list", "client_id": str(env.owner.id)}, now=NOW)
    env.db.commit()
    assert _get_file(env, photo.id, prop=other).status_code == 404
    response, _ = _post(env, "delete_property_file", "/x", other.id, photo.id)
    assert response.status_code == 404
    assert len(_photos(env)) == 3


def test_storage_off_market_da_404_en_el_middleware():
    from app.web.middleware.auth import AuthMiddleware, is_private_storage

    assert is_private_storage("/storage/off_market/12/photos/a.jpg")
    assert is_private_storage("/storage/off_market")
    assert is_private_storage("/storage//off_market/12/photos/a.jpg")
    assert is_private_storage("/storage/visit_sheets/../off_market/12/photos/a.jpg")
    assert not is_private_storage("/storage/off_market_x/a.jpg")
    assert not is_private_storage("/storage/visit_sheets/hoja.pdf")

    calls = []

    async def call_next(request):
        calls.append(request.url.path)
        from starlette.responses import PlainTextResponse
        return PlainTextResponse("ok")

    def run(path):
        request = Request({"type": "http", "method": "GET", "scheme": "http", "server": ("testserver", 80),
                           "path": path, "root_path": "", "query_string": b"", "headers": [(b"host", b"testserver")]})
        return asyncio.run(AuthMiddleware(app=None).dispatch(request, call_next))

    # Aunque /storage sea público y no haga falta sesión: 404 sin llegar a StaticFiles
    response = run("/storage/off_market/12/photos/a.jpg")
    assert response.status_code == 404 and calls == []
    # El resto de /storage sigue igual
    assert run("/storage/visit_sheets/hoja.pdf").status_code == 200 and calls == ["/storage/visit_sheets/hoja.pdf"]


# ---------------------------------------------------------------------------
# Ficha y listado
# ---------------------------------------------------------------------------

def _detail_html(env, user, flash_messages=None):
    from app.web.routes.properties import property_detail
    request = _request(user, f"/properties/{env.prop.id}", env.moyza, flash_messages=flash_messages)
    response = asyncio.run(property_detail(env.prop.id, request, db=env.db))
    assert response.status_code == 200
    return response.body.decode("utf-8")


def test_ficha_sin_fotos_estado_vacio(env):
    html = _detail_html(env, env.admin)
    assert "Sin fotografías" in html and 'id="off-market-photos"' in html
    assert 'accept="image/jpeg,image/png"' in html and 'name="files" multiple' in html
    assert f'action="/properties/{env.prop.id}/files"' in html
    assert 'id="photoViewer"' not in html
    assert "property-files.js" in html
    agent_html = _detail_html(env, env.ana_user)
    assert "Sin fotografías" in agent_html and "todavía no ha subido fotos" in agent_html
    assert 'name="files"' not in agent_html and "Subir fotos" not in agent_html


def test_ficha_con_fotos_galeria_y_controles_solo_admin(env):
    a, b, c = _three_photos(env)
    _upload_route(env, [("Nota simple.pdf", PDF, "application/pdf")], kind="document")
    env.db.expire_all()
    html = _detail_html(env, env.admin)
    base = f"/properties/{env.prop.id}/files"
    assert f'src="{base}/{a.id}"' in html                          # portada grande
    for photo in (a, b, c):
        assert f'src="{base}/{photo.id}?size=thumb"' in html
    assert 'id="photoViewer"' in html and 'role="dialog"' in html
    assert f'action="{base}/{b.id}/cover"' in html and f'action="{base}/{a.id}/cover"' not in html
    assert f'action="{base}/reorder"' in html and 'id="fileDeleteModal"' in html
    assert "Es la portada" in html and "3 de 30" in html
    assert "Nota simple.pdf" in html and 'accept="application/pdf,image/jpeg,image/png"' in html

    agent_html = _detail_html(env, env.ana_user)
    assert f'src="{base}/{a.id}?size=thumb"' in agent_html and 'id="photoViewer"' in agent_html
    # Documentos solo para el admin por ahora: el agente no ve ni el bloque
    assert "Nota simple.pdf" not in agent_html and 'id="off-market-documents"' not in agent_html
    assert "/cover" not in agent_html and "/reorder" not in agent_html and "fileDeleteModal" not in agent_html
    assert 'name="files"' not in agent_html


def test_flash_de_archivos_sale_en_su_bloque_y_no_arriba(env):
    messages = [{"category": "warning", "message": "Se subió 1 foto; 1 no se subió", "target": "off-market-photos",
                 "details": ["«falsa.jpg»: no es una imagen JPG o PNG válida"]},
                {"category": "success", "message": "Otra cosa"}]
    html = _detail_html(env, env.admin, flash_messages=messages)
    block = html[html.index('id="off-market-photos"'):html.index('id="off-market-documents"')]
    assert "Se subió 1 foto; 1 no se subió" in block and "«falsa.jpg»" in block
    top = html[:html.index('id="off-market"')]
    assert "Se subió 1 foto" not in top and "Otra cosa" in top


def test_listado_off_market_con_portada(env):
    from urllib.parse import urlencode
    from app.web.routes.off_market import off_market_list
    a, b, c = _three_photos(env)
    _post(env, "set_property_cover", "/x", env.prop.id, b.id)

    def list_html():
        request = _request(env.admin, "/off-market", env.moyza, query=urlencode({"filtro": "", "search": MARK}))
        return asyncio.run(off_market_list(request, filtro="", search=CITY, db=env.db)).body.decode("utf-8")

    html = list_html()
    assert f'/properties/{env.prop.id}/files/{b.id}?size=thumb' in html
    assert f'/properties/{env.prop.id}/files/{a.id}?size=thumb' not in html


# ---------------------------------------------------------------------------
# Actividad
# ---------------------------------------------------------------------------

def test_actividad_de_archivos():
    from app.services.activity_log_view import describe, skip_log
    cases = {
        "/properties/5/files/photos": "Subió fotos a una propiedad off-market",
        "/properties/5/files/documents": "Subió documentos a una propiedad off-market",
        "/properties/5/files": "Intentó subir archivos a una propiedad off-market",
        "/properties/5/photos/9/delete": "Borró una foto de una propiedad off-market",
        "/properties/5/documents/9/delete": "Borró un documento de una propiedad off-market",
        "/properties/5/files/9/cover": "Cambió la portada de una propiedad off-market",
        "/properties/5/files/reorder": "Reordenó las fotos de una propiedad off-market",
    }
    for path, label in cases.items():
        row = describe("POST", path, 303)
        assert (row["module"], row["label"], row["detail"], row["kind"]) == (
            "Propiedades Off-Market", label, "#5", "change"), path
    # Ver una foto o una miniatura no es actividad: ni se guarda ni se describe como tal
    assert skip_log("GET", "/properties/5/files/9")
    assert not skip_log("POST", "/properties/5/files/9/delete")
    assert not skip_log("GET", "/properties/5")
    assert describe("GET", "/properties/5/files/9", 200)["kind"] == "tech"
    assert describe("GET", "/properties/5", 200)["label"] == "Abrió la ficha de una propiedad"
