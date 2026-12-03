"""
El admin corrige el acompañante de una visita firmada y la ficha PDF se
actualiza con seguridad (PLAN_VISITAS_EDITAR_ACOMPANANTE_ADMIN.md, fase 1).

- Unitarios (sin base de datos): `replace_visit_sheet` genera primero y solo
  sustituye la ficha anterior si la nueva sale bien.
- Integración contra la app levantada (se omite si no responde): crea agentes,
  un usuario agente, una propiedad y visitas completadas con el prefijo
  PYTEST-EDIT-ACOMP y lo borra todo al terminar, incluidos firmas y PDFs.

    docker exec moyza_backend python -m pytest tests/test_visit_edit_companion_admin.py -q
"""
import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime
from types import SimpleNamespace

import pytest

from app.models.agent import Agent
from app.models.property import Property
from app.models.property_visit import PropertyVisit
from app.web.routes import visits as visit_routes


# ---------------------------------------------------------------------------
# replace_visit_sheet (sin base de datos)
# ---------------------------------------------------------------------------

class _FakeDB:
    def __init__(self, fail_commit=False):
        self.commits = 0
        self.rollbacks = 0
        self.fail_commit = fail_commit

    def commit(self):
        if self.fail_commit:
            raise RuntimeError("commit roto")
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


@pytest.fixture
def sheet_visit(tmp_path, monkeypatch):
    """Visita con una ficha anterior en disco y la carpeta de fichas en tmp_path."""
    monkeypatch.setattr(visit_routes, "VISIT_SHEETS_DIR", tmp_path / "visit_sheets")
    old = tmp_path / "ficha_anterior.pdf"
    old.write_bytes(b"%PDF anterior")
    return SimpleNamespace(
        id=7, property_id=3, subject="propiedad", signing_agent="principal", companion_agent=None,
        visit_sheet_filename=old.name, visit_sheet_filepath=str(old), visit_sheet_generated_at=None,
    )


def _generator_writes(path_seen):
    def generate(output_path, **kwargs):
        path_seen.append(output_path)
        with open(output_path, "wb") as f:
            f.write(b"%PDF nueva")
    return generate


def test_regenerar_con_exito_sustituye_y_borra_la_anterior(sheet_visit, monkeypatch):
    old_path = sheet_visit.visit_sheet_filepath
    seen = []
    monkeypatch.setattr(visit_routes, "generate_visit_sheet", _generator_writes(seen))
    db = _FakeDB()

    output = visit_routes.replace_visit_sheet(db, sheet_visit)

    assert str(output) == seen[0] == sheet_visit.visit_sheet_filepath
    assert output.exists() and output.read_bytes() == b"%PDF nueva"
    assert sheet_visit.visit_sheet_filename == output.name
    assert sheet_visit.visit_sheet_generated_at is not None
    assert db.commits == 1
    assert not os.path.exists(old_path)


def test_si_la_generacion_falla_la_anterior_sigue(sheet_visit, monkeypatch):
    old_path = sheet_visit.visit_sheet_filepath
    seen = []

    def generate(output_path, **kwargs):
        seen.append(output_path)
        with open(output_path, "wb") as f:
            f.write(b"%PDF a medias")
        raise RuntimeError("reportlab roto")

    monkeypatch.setattr(visit_routes, "generate_visit_sheet", generate)
    db = _FakeDB()

    with pytest.raises(RuntimeError):
        visit_routes.replace_visit_sheet(db, sheet_visit)

    assert sheet_visit.visit_sheet_filepath == old_path
    assert os.path.exists(old_path)
    assert not os.path.exists(seen[0])  # el archivo a medias se borra
    assert db.commits == 0 and db.rollbacks == 1


def test_si_el_commit_falla_la_anterior_sigue(sheet_visit, monkeypatch):
    old_path = sheet_visit.visit_sheet_filepath
    seen = []
    monkeypatch.setattr(visit_routes, "generate_visit_sheet", _generator_writes(seen))
    db = _FakeDB(fail_commit=True)

    with pytest.raises(RuntimeError):
        visit_routes.replace_visit_sheet(db, sheet_visit)

    assert os.path.exists(old_path)
    assert not os.path.exists(seen[0])
    assert db.rollbacks == 1


def test_sin_ficha_anterior(sheet_visit, monkeypatch):
    sheet_visit.visit_sheet_filepath = None
    seen = []
    monkeypatch.setattr(visit_routes, "generate_visit_sheet", _generator_writes(seen))
    output = visit_routes.replace_visit_sheet(_FakeDB(), sheet_visit)
    assert output.exists() and sheet_visit.visit_sheet_filepath == str(output)


# ---------------------------------------------------------------------------
# Integración contra la app levantada
# ---------------------------------------------------------------------------

BASE_URL = os.getenv("MOYZA_TEST_BASE_URL", "http://localhost:8000")
ADMIN_EMAIL = os.getenv("MOYZA_TEST_ADMIN_EMAIL", "admin@moyza.com")
TAG = "PYTEST-EDIT-ACOMP"
EMAIL = "pytest.edit.acomp.{}@example.com"
AGENT_SIGNATURES_DIR = "storage/signatures/agents"
VISIT_SHEETS_DIR = "storage/visit_sheets"


def _server_up() -> bool:
    try:
        urllib.request.urlopen(BASE_URL + "/", timeout=3)
        return True
    except Exception:
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _request(email, method, path, data=None):
    from app.core.security import create_access_token
    token = create_access_token({"sub": email})
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(BASE_URL + path, data=body, method=method)
    req.add_header("Cookie", f"access_token={token}; active_company=MOYZA")
    try:
        resp = urllib.request.build_opener(_NoRedirect).open(req, timeout=60)
        return resp.status, resp.read().decode("utf-8", "replace"), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace"), dict(e.headers)


def _flash(headers) -> dict:
    """Primer mensaje del flash (cookie `moyza_flash`, lista JSON en base64 urlsafe)."""
    match = re.search(r'moyza_flash="?([^";]+)', headers.get("set-cookie", ""))
    if not match:
        return {}
    messages = json.loads(base64.urlsafe_b64decode(match.group(1)).decode("utf-8"))
    return messages[0] if messages else {}


def _session():
    from app.db.session import SessionLocal
    return SessionLocal()


def _write_file(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(content)
    return path


def _signature_png() -> bytes:
    from io import BytesIO
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (700, 250), "white")
    ImageDraw.Draw(img).line([(40, 60), (660, 190)], fill="black", width=4)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _pdf_streams(path) -> bytes:
    """Contenido de las páginas del PDF (ReportLab: ASCII85 + Flate), sin pypdf."""
    raw = open(path, "rb").read()
    out = []
    for chunk in re.findall(rb"stream\r?\n(.*?)endstream", raw, re.S):
        chunk = chunk.strip()
        if chunk.endswith(b"~>"):
            try:
                out.append(zlib.decompress(base64.a85decode(chunk[:-2])))
            except (ValueError, zlib.error):
                pass  # imágenes y otros flujos
    return b"".join(out)


def _remove_file(path):
    if path and os.path.exists(path):
        os.remove(path)


def _cleanup(db):
    from app.models.user import User

    db.rollback()
    props = db.query(Property).filter(Property.title.like(f"{TAG}%")).all()
    prop_ids = [p.id for p in props]
    visits = db.query(PropertyVisit).filter(PropertyVisit.property_id.in_(prop_ids)).all() if prop_ids else []
    for visit in visits:
        _remove_file(visit.visit_sheet_filepath)
        db.delete(visit)  # audit_logs en cascada (ORM)
    db.flush()
    for prop in props:
        db.delete(prop)
    db.query(User).filter(User.email.like(EMAIL.format("%"))).delete(synchronize_session=False)
    for agent in db.query(Agent).filter(Agent.email.like(EMAIL.format("%"))).all():
        _remove_file(agent.signature_filepath)
        db.delete(agent)
    db.commit()


@pytest.fixture(scope="module")
def data():
    if not _server_up():
        pytest.skip(f"La app no responde en {BASE_URL}; tests de integración omitidos")

    from app.models.company import Company
    from app.models.role import Role
    from app.models.user import User

    db = _session()
    _cleanup(db)
    moyza = db.query(Company).filter_by(code="MOYZA").one()
    moes = db.query(Company).filter_by(code="MOES").one()

    agents = {}
    for key, company in (("principal", moyza), ("acomp", moes), ("otro", moyza), ("sinfirma", moyza)):
        agent = Agent(name=f"{TAG} {key.upper()}", email=EMAIL.format(key))
        agent.companies.append(company)
        db.add(agent)
        agents[key] = agent
    db.flush()
    for key in ("principal", "acomp", "otro"):
        path = os.path.join(AGENT_SIGNATURES_DIR, f"pytest_edit_acomp_{agents[key].id}.png")
        agents[key].signature_filepath = _write_file(path, _signature_png())
        agents[key].signature_filename = os.path.basename(path)
        agents[key].signature_uploaded_at = datetime.utcnow()

    # El principal tiene usuario agente: con él se comprueba que no cambia nada
    role = db.query(Role).filter(Role.name.ilike("agent")).one()
    user = User(email=EMAIL.format("principal"), full_name=f"{TAG} principal",
                hashed_password="pytest-sin-login", role_id=role.id, is_active=True)
    user.companies.append(moyza)
    db.add(user)

    prop = Property(title=f"{TAG} PISO", address="Calle Acomp 1", city="Jaen",
                    company_id=moyza.id, agent_id=agents["principal"].id)
    db.add(prop)
    db.commit()

    out = {key: agent.id for key, agent in agents.items()}
    out.update(property_id=prop.id, company_id=moyza.id)
    yield out

    _cleanup(db)
    db.close()


def _completed_visit(data, companion_agent_id=None, confirmed=False, with_pdf=False, name="CLIENTE"):
    db = _session()
    try:
        visit = PropertyVisit(
            property_id=data["property_id"], company_id=data["company_id"],
            visitor_name=f"{TAG} {name}", phone="34600000009", purchase_fees="2500", notes="test",
            agent_id=data["principal"], companion_agent_id=companion_agent_id, visit_status="completed",
            signature_captured_at=datetime.utcnow(), data_consent_accepted=True,
        )
        if confirmed:
            visit.agent_signatures_confirmed_at = datetime(2026, 11, 30, 9, 0)
            visit.agent_signatures_confirmed_ip = "10.0.0.1"
        db.add(visit)
        db.flush()
        if with_pdf:
            filename = f"pytest_edit_acomp_{visit.id}.pdf"
            visit.visit_sheet_filename = filename
            visit.visit_sheet_filepath = _write_file(os.path.join(VISIT_SHEETS_DIR, filename), b"%PDF anterior")
        db.commit()
        return visit.id
    finally:
        db.close()


def _form(**overrides):
    form = {
        "visitor_name": f"{TAG} CLIENTE",
        "phone_country_code": "34",
        "phone_number": "600000009",
        "purchase_fees": "2500",
        "notes": "test",
        "visit_mode": "solo",
    }
    form.update(overrides)
    return form


def _load(visit_id):
    db = _session()
    try:
        return db.get(PropertyVisit, visit_id)
    finally:
        db.close()


def _events(visit_id, event_type):
    from app.models.visit_audit_log import VisitAuditLog
    db = _session()
    try:
        return (
            db.query(VisitAuditLog)
            .filter(VisitAuditLog.visit_id == visit_id, VisitAuditLog.event_type == event_type)
            .order_by(VisitAuditLog.id)
            .all()
        )
    finally:
        db.close()


def _admin_id():
    from app.models.user import User
    db = _session()
    try:
        return db.query(User).filter(User.email == ADMIN_EMAIL).one().id
    finally:
        db.close()


def test_admin_anade_acompanante_y_se_actualiza_el_pdf(data):
    visit_id = _completed_visit(data, with_pdf=True, name="AÑADIR")
    old_pdf = _load(visit_id).visit_sheet_filepath

    status, _, _ = _request(ADMIN_EMAIL, "GET", f"/visits/edit/{visit_id}")
    assert status == 200

    status, _, headers = _request(ADMIN_EMAIL, "POST", f"/visits/update/{visit_id}", _form(
        agent_id=data["otro"],  # el principal no cambia aunque el admin lo envíe
        visit_mode="acompanado",
        companion_agent_id=data["acomp"],
    ))
    assert status == 302
    flash = _flash(headers)
    assert flash.get("category") == "success"
    assert flash.get("message") == "Visita actualizada y ficha PDF actualizada"

    visit = _load(visit_id)
    assert visit.agent_id == data["principal"]
    assert visit.companion_agent_id == data["acomp"]
    assert visit.agent_signatures_confirmed_at is None
    # PDF nuevo en disco y el anterior borrado
    assert visit.visit_sheet_filepath != old_pdf
    assert open(visit.visit_sheet_filepath, "rb").read().startswith(b"%PDF-")
    assert not os.path.exists(old_pdf)
    # El pie de la ficha nueva lleva el cambio del admin (sale de la auditoría)
    pages = _pdf_streams(visit.visit_sheet_filepath)
    assert b"por el administrador el" in pages and b"AGENTE ACOMPA" in pages

    [event] = _events(visit_id, "companion_changed_by_admin")
    assert event.user_id == _admin_id()
    assert event.event_data == {
        "previous_companion_agent_id": None,
        "companion_agent_id": data["acomp"],
        "action": "added",
        "by_user_id": _admin_id(),
        "previous_agent_signatures_confirmed_at": None,
    }
    assert len(_events(visit_id, "agents_updated")) == 1


def test_admin_cambia_acompanante_y_anula_la_confirmacion(data):
    visit_id = _completed_visit(data, companion_agent_id=data["acomp"], confirmed=True, name="CAMBIAR")

    status, _, headers = _request(ADMIN_EMAIL, "POST", f"/visits/update/{visit_id}", _form(
        visit_mode="acompanado", companion_agent_id=data["otro"],
    ))
    assert status == 302 and _flash(headers).get("category") == "success"

    visit = _load(visit_id)
    assert visit.companion_agent_id == data["otro"]
    assert visit.agent_signatures_confirmed_at is None
    assert visit.agent_signatures_confirmed_ip is None
    [event] = _events(visit_id, "companion_changed_by_admin")
    assert event.event_data["action"] == "changed"
    assert event.event_data["previous_companion_agent_id"] == data["acomp"]
    assert event.event_data["previous_agent_signatures_confirmed_at"] == "2026-11-30T09:00:00"


def test_admin_quita_acompanante(data):
    visit_id = _completed_visit(data, companion_agent_id=data["acomp"], confirmed=True, name="QUITAR")

    status, _, _ = _request(ADMIN_EMAIL, "POST", f"/visits/update/{visit_id}", _form(visit_mode="solo"))
    assert status == 302

    visit = _load(visit_id)
    assert visit.companion_agent_id is None
    assert visit.agent_signatures_confirmed_at is None
    [event] = _events(visit_id, "companion_changed_by_admin")
    assert event.event_data["action"] == "removed"


def test_admin_sin_cambios_en_el_acompanante_conserva_la_confirmacion(data):
    visit_id = _completed_visit(data, companion_agent_id=data["acomp"], confirmed=True, name="SIN CAMBIO")

    status, _, _ = _request(ADMIN_EMAIL, "POST", f"/visits/update/{visit_id}", _form(
        visit_mode="acompanado", companion_agent_id=data["acomp"], notes="otra nota",
    ))
    assert status == 302

    visit = _load(visit_id)
    assert visit.notes == "otra nota"
    assert visit.agent_signatures_confirmed_at is not None
    assert _events(visit_id, "companion_changed_by_admin") == []


def test_admin_con_el_formulario_de_solo_lectura_no_quita_al_acompanante(data):
    """Sin `visit_mode` en el form (bloque con candado) los agentes no cambian."""
    visit_id = _completed_visit(data, companion_agent_id=data["acomp"], confirmed=True, name="SOLO LECTURA")
    form = _form(notes="nota nueva")
    del form["visit_mode"]

    status, _, headers = _request(ADMIN_EMAIL, "POST", f"/visits/update/{visit_id}", form)
    assert status == 302 and _flash(headers).get("category") == "success"

    visit = _load(visit_id)
    assert visit.notes == "nota nueva"
    assert visit.companion_agent_id == data["acomp"]
    assert visit.agent_signatures_confirmed_at is not None
    assert _events(visit_id, "companion_changed_by_admin") == []


def test_admin_elige_acompanante_sin_firma(data):
    visit_id = _completed_visit(data, with_pdf=True, name="SIN FIRMA")
    old_pdf = _load(visit_id).visit_sheet_filepath

    status, _, headers = _request(ADMIN_EMAIL, "POST", f"/visits/update/{visit_id}", _form(
        visit_mode="acompanado", companion_agent_id=data["sinfirma"], notes="no se guarda",
    ))
    assert status == 302 and headers.get("location") == f"/visits/edit/{visit_id}"
    flash = _flash(headers)
    assert flash.get("category") == "error"
    assert flash.get("message") == (
        f"{TAG} SINFIRMA no tiene firma registrada. Regístrala desde Agentes o elige otro acompañante"
    )

    visit = _load(visit_id)
    assert visit.companion_agent_id is None and visit.notes == "test"
    assert visit.visit_sheet_filepath == old_pdf and os.path.exists(old_pdf)
    assert _events(visit_id, "companion_changed_by_admin") == []


def test_usuario_agente_no_cambia_el_acompanante_de_una_visita_bloqueada(data):
    visit_id = _completed_visit(data, name="AGENTE")
    agent_email = EMAIL.format("principal")

    status, _, headers = _request(agent_email, "POST", f"/visits/update/{visit_id}", _form(
        visit_mode="acompanado", companion_agent_id=data["acomp"], notes="nota del agente",
    ))
    assert status == 302 and _flash(headers).get("category") == "success"

    visit = _load(visit_id)
    assert visit.notes == "nota del agente"  # el resto sí se guarda
    assert visit.companion_agent_id is None
    assert _events(visit_id, "companion_changed_by_admin") == []
    assert _events(visit_id, "agents_updated") == []
