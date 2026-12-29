"""
Ficha comercial en HTML de una off-market (PLAN_OFF_MARKET_PESTANA_AGENTES.md §7, F1–F5).

- Un agente abre la de otra inmobiliaria con su propio contacto y sin nada interno; el
  admin, solo la de su empresa activa; archivada ajena, CRM y empresa inactiva → 404.
- La página no dice «off-market» ni «no publicado», como el PDF.
- Fotos de otra empresa: sí (con un nombre de archivo neutro); documentos: 404.
- «Registrar visita» solo si la propiedad la admite.
- La ficha completa no se abre a otra empresa y enlaza a la comercial.

Mismo escenario que test_property_sheet.py (transacción que se deshace, fotos en una
carpeta temporal), con la propiedad pasada a MOES y captada por Carla.

    docker exec moyza_backend python -m pytest tests/test_property_sheet_html.py -q
"""
import asyncio
import io
import re
from types import SimpleNamespace

import pytest

from app.core.constants import PropertyStatus
from app.services import property_files_service as files_service
from tests import test_property_sheet as base

# Fixtures compartidas
db = base.db
store = base.store
env = base.env


@pytest.fixture
def foreign(env):
    """La off-market del escenario, de MOES y captada por Carla. Ana y Bea son de MOYZA."""
    env.prop.company_id = env.moes.id
    env.prop.agent_id = env.agents["carla"].id
    env.db.commit()
    env.db.expire_all()
    return env


def _open(env, user, company=None, prop=None):
    from app.web.routes.property_sheet import property_sheet_page
    prop = prop or env.prop
    request = base._request(user, f"/properties/{prop.id}/sheet", company or env.moyza)
    return asyncio.run(property_sheet_page(prop.id, request, db=env.db))


def _html(env, user, **kw):
    response = _open(env, user, **kw)
    assert response.status_code == 200
    return response.body.decode("utf-8")


def _main(html):
    """Contenido de la página, sin menú ni cabecera de la app."""
    return html[html.index("<main"):html.index("</main>")]


def _file(env, user, file_id, company=None, size=""):
    from app.web.routes.property_files import property_file
    request = base._request(user, f"/properties/{env.prop.id}/files/{file_id}", company or env.moyza)
    return asyncio.run(property_file(env.prop.id, file_id, request, size=size, db=env.db))


# ---------------------------------------------------------------------------
# Contenido
# ---------------------------------------------------------------------------

def test_agente_abre_la_de_otra_inmobiliaria_sin_nada_interno(foreign):
    env = foreign
    html = _html(env, env.users["bea"])
    main = _main(html)
    assert "Piso en venta en Centro" in main and "150.000 €" in main
    assert "Provincia de Jaén" in main and f"Ref. {env.prop.off_market_ref}" in main
    assert "Fotografías disponibles bajo petición" in main and "Certificado energético" in main
    assert "Documento confidencial" in main and "ITP" in main
    # Contacto: quien la abre, con la marca de la empresa de la propiedad
    assert env.agents["bea"].name in main and "+34 600 333 444" in main
    assert env.agents["carla"].name not in html
    assert "Inmueble de MOES PREMIUM." in main and "la gestión la lleva MOES PREMIUM" in main
    # Nada interno ni la palabra «off-market», tampoco en el código de la página
    base._assert_confidential(html)
    # Sin salida a la ficha completa, que no puede abrir
    assert f'href="/properties/{env.prop.id}"' not in html
    assert f'href="/properties/{env.prop.id}/sheet.pdf"' in main
    assert 'href="/properties?tab=off_market"' in main


def test_admin_en_su_empresa_ve_al_captador_y_vuelve_a_la_ficha(env):
    main = _main(_html(env, env.admin))
    assert env.agents["ana"].name in main and "Vista previa de la ficha comercial." in main
    assert f'href="/properties/{env.prop.id}"' in main
    base._assert_confidential(main)


def test_sin_captador_activo_sale_solo_la_empresa(env):
    env.agents["ana"].is_active = False
    env.db.commit()
    main = _main(_html(env, env.admin))
    assert env.agents["ana"].name not in main
    assert "visitas a través de MOYZA." in main


def test_descripcion_escapada(foreign):
    foreign.prop.description = "<script>alert(1)</script> Bonito"
    foreign.db.commit()
    main = _main(_html(foreign, foreign.users["bea"]))
    assert "<script>alert(1)" not in main and "&lt;script&gt;alert(1)" in main


# ---------------------------------------------------------------------------
# Permisos
# ---------------------------------------------------------------------------

def test_permisos(foreign):
    env = foreign
    # Admin: solo su empresa activa
    assert _open(env, env.admin).status_code == 404
    assert _open(env, env.admin, company=env.moes).status_code == 200
    # Del CRM: 404 para todos
    assert _open(env, env.users["ana"], prop=env.crm).status_code == 404
    assert _open(env, env.users["carla"], company=env.moes, prop=env.crm).status_code == 404

    # Fuera de cartera (Vendida o archivada) de otra empresa: tampoco por URL
    for status in (PropertyStatus.SOLD, PropertyStatus.ARCHIVED):
        env.prop.status = status
        env.db.commit()
        response = _open(env, env.users["bea"])
        assert response.status_code == 404 and response.body.decode() == "Propiedad no encontrada."
        # Pero suya: como la ficha completa
        assert _open(env, env.users["carla"], company=env.moes).status_code == 200


def test_empresa_inactiva_404(foreign):
    foreign.moes.is_active = False
    foreign.db.commit()
    assert _open(foreign, foreign.users["bea"]).status_code == 404


def test_la_ficha_completa_sigue_cerrada_para_otra_empresa(foreign):
    from app.web.routes.properties import property_detail
    env = foreign
    request = base._request(env.users["bea"], f"/properties/{env.prop.id}", env.moyza)
    response = asyncio.run(property_detail(env.prop.id, request, db=env.db))
    assert response.status_code != 200


@pytest.mark.parametrize("status, visit", [
    (PropertyStatus.ACTIVE, True), (PropertyStatus.RESERVED, False), (PropertyStatus.PAUSED, False),
])
def test_registrar_visita_en_la_ajena_solo_activa(foreign, status, visit):
    env = foreign
    env.prop.status = status
    env.db.commit()
    main = _main(_html(env, env.users["bea"]))
    assert (f'href="/visits/new/{env.prop.id}"' in main) is visit
    assert ("no se pueden registrar visitas" in main) is not visit
    # En la propia, cualquiera que no esté archivada
    assert f'href="/visits/new/{env.prop.id}"' in _main(_html(env, env.users["carla"], company=env.moes))


# ---------------------------------------------------------------------------
# Fotos y documentos
# ---------------------------------------------------------------------------

def test_fotos_de_la_ajena_si_documentos_no(foreign):
    env = foreign
    base._add_photos(env, 3)
    upload = SimpleNamespace(filename="nota.jpg", file=io.BytesIO(base._jpg((10, 10, 10))))
    assert len(files_service.upload(env.db, env.prop, "document", [upload], env.admin).saved) == 1
    env.db.expire_all()
    photo, document = env.prop.photos[0], env.prop.documents[0]

    html = _html(env, env.users["bea"])
    assert f'src="/properties/{env.prop.id}/files/{photo.id}"' in html and 'id="photoViewer"' in html
    assert len(re.findall(r"data-photo-id=", html)) == 3
    assert f"/files/{document.id}" not in html
    base._assert_confidential(html)

    for size in ("", "thumb"):
        response = _file(env, env.users["bea"], photo.id, size=size)
        assert response.status_code == 200 and response.media_type == "image/jpeg"
        # El nombre original (podría llevar la calle) no sale de la empresa
        assert f"foto-{photo.id}.jpg" in response.headers["content-disposition"]
    assert "foto0.jpg" in _file(env, env.users["carla"], photo.id, company=env.moes).headers["content-disposition"]

    assert _file(env, env.users["bea"], document.id).status_code == 404
    assert _file(env, env.admin, photo.id).status_code == 404   # admin de MOYZA: solo su empresa

    env.prop.status = PropertyStatus.ARCHIVED
    env.db.commit()
    assert _file(env, env.users["bea"], photo.id).status_code == 404


def test_aviso_de_las_fotos_que_no_caben_en_el_pdf(env):
    base._add_photos(env, 9)
    assert "El PDF lleva" not in _html(env, env.admin)
    base._add_photos(env, 1)
    assert "El PDF lleva 9 de las 10 fotos." in _html(env, env.admin)


# ---------------------------------------------------------------------------
# Enlace desde la ficha completa y registro de actividad
# ---------------------------------------------------------------------------

def test_la_ficha_completa_enlaza_a_la_comercial(env):
    from app.web.routes.properties import property_detail
    for user in (env.admin, env.users["ana"]):
        request = base._request(user, f"/properties/{env.prop.id}", env.moyza)
        html = asyncio.run(property_detail(env.prop.id, request, db=env.db)).body.decode("utf-8")
        assert f'href="/properties/{env.prop.id}/sheet"' in html and "Ver ficha comercial" in html


def test_registro_de_actividad():
    from app.services.activity_log_view import describe
    row = describe("GET", "/properties/42/sheet", 200)
    assert row["label"] == "Abrió la ficha comercial de una propiedad off-market"
    assert row["module"] == "Propiedades Off-Market" and row["href"] == "/properties/42"
