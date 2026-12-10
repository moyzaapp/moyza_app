"""
Aviso «Inmueble nuevo» a todos los agentes (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §C).

Con PostgreSQL dentro de una transacción externa que se deshace al terminar
(patrón de test_property_review_service.py). Los agentes reales de la base
también reciben el aviso dentro de la transacción: las comprobaciones miran
solo a los usuarios del escenario.

- `notify_pending` avisa al captador (revisión) y, en la misma pasada, a los
  agentes activos de las dos empresas: no al captador, ni al admin, ni a los
  de baja. Cada aviso en una empresa que el destinatario ve (la de la
  propiedad si es suya), con enlace que puede abrir.
- Histórica, no activa o interruptor apagado: sin aviso. Sin duplicados.
- Un fallo del aviso masivo no impide el del captador.
- El agente solo de MOES lo ve en su `recent` con sus empresas.

    docker exec moyza_backend python -m pytest tests/test_property_new_notice.py -q
"""
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from app.core.constants import PropertyReviewStatus as S
from app.models.notification import Notification
from app.models.property_review import PropertyReview
from app.services import notification_service as ns
from app.services import property_review_service as svc
from app.services.notification_service import NotificationKind

NOW = datetime(2026, 12, 9, 9, 0)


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
def ctx(db, monkeypatch):
    """MOYZA y MOES. Laura (agente de las dos, captadora), Carlos (MOYZA),
    Mónica (solo MOES), Baja (agente de baja), un admin y Pepe (agente sin usuario)."""
    from app.core.config import settings
    from app.models.agent import Agent
    from app.models.company import Company
    from app.models.property import Property
    from app.models.role import Role
    from app.models.user import User

    monkeypatch.setattr(settings, "PROPERTY_REVIEW_MAX_AGE_DAYS", 15)
    monkeypatch.setattr(settings, "PROPERTY_NEW_NOTIFY_ENABLED", True)

    # Nada real sin revisión ni pendiente de aviso debe entrar en las pasadas del test
    orphans = (
        db.query(Property.id)
        .outerjoin(PropertyReview, PropertyReview.property_id == Property.id)
        .filter(PropertyReview.id.is_(None))
        .all()
    )
    for (pid,) in orphans:
        db.add(PropertyReview(property_id=pid, status=S.SKIPPED, rounds=0, created_at=NOW))
    db.query(PropertyReview).filter(PropertyReview.status.in_(list(S.OPEN))).update(
        {PropertyReview.status: S.SKIPPED}, synchronize_session=False)
    db.flush()

    moyza = db.query(Company).filter_by(code="MOYZA").one()
    moes = db.query(Company).filter_by(code="MOES").one()
    admin_role = db.query(Role).filter(Role.name.ilike("admin")).first()
    agent_role = db.query(Role).filter(Role.name.ilike("agent")).first()

    people = {}
    agents = {}
    for key, companies, active in (("laura", [moyza, moes], True), ("carlos", [moyza], True),
                                   ("monica", [moes], True), ("baja", [moyza], False)):
        email = f"pytest.new.{key}@example.com"
        agents[key] = Agent(name=f"PYTEST-NEW {key.title()}", email=email, is_active=active)
        agents[key].companies.extend(companies)
        people[key] = User(email=email, full_name=key.title(), hashed_password="x", is_active=active, role=agent_role)
        people[key].companies.extend(companies)
    agents["pepe"] = Agent(name="PYTEST-NEW Pepe", email="pytest.new.pepe@example.com")
    agents["pepe"].companies.append(moyza)
    admin = User(email="pytest.new.admin@example.com", full_name="Admin NEW", hashed_password="x",
                 is_active=True, role=admin_role)
    admin.companies.extend([moyza, moes])
    db.add_all([*agents.values(), *people.values(), admin])
    db.flush()
    return SimpleNamespace(db=db, moyza=moyza, moes=moes, users=people, agents=agents, admin=admin)


def _prop(ctx, title="PYTEST-NEW Piso", agent="laura", company=None, status="Activa",
          entry=NOW - timedelta(days=1), ref="PYTEST-NEW-REF-1"):
    from app.models.property import Property
    prop = Property(title=title, address="Calle Real 12", city="Jaén", zona="Centro", property_type="Piso",
                    business_type="Venta", price=120000, status=status, market_entry_date=entry, referencia=ref,
                    company_id=(company or ctx.moyza).id, agent_id=ctx.agents[agent].id)
    ctx.db.add(prop)
    ctx.db.flush()
    return prop


def _notices(ctx, prop, user=None):
    query = ctx.db.query(Notification).filter(
        Notification.kind == NotificationKind.PROPERTY_NEW,
        Notification.entity_type == svc.NEW_ENTITY,
        Notification.entity_id == prop.id,
    )
    if user is not None:
        query = query.filter(Notification.user_id == user.id)
    return query.order_by(Notification.id).all()


def _run(ctx, now=NOW):
    svc.register_new_properties(ctx.db, now=now)
    return svc.notify_pending(ctx.db, now=now)


# ---------------------------------------------------------------------------
# Destinatarios
# ---------------------------------------------------------------------------

def test_active_agent_users_solo_agentes_activos_con_sus_empresas(ctx):
    found = {user.id: ids for user, ids in ns.active_agent_users(ctx.db)}
    u = ctx.users
    assert found[u["laura"].id] == [ctx.moyza.id, ctx.moes.id]
    assert found[u["carlos"].id] == [ctx.moyza.id]
    assert found[u["monica"].id] == [ctx.moes.id]
    assert u["baja"].id not in found and ctx.admin.id not in found

    # La empresa principal va primero
    u["laura"].primary_company_id = ctx.moes.id
    ctx.db.flush()
    found = {user.id: ids for user, ids in ns.active_agent_users(ctx.db)}
    assert found[u["laura"].id] == [ctx.moes.id, ctx.moyza.id]


def test_avisa_a_las_dos_empresas_salvo_captador_admin_y_baja(ctx):
    prop = _prop(ctx)
    # El total devuelto sigue siendo el del aviso de revisión al captador
    assert _run(ctx) == 1
    u = ctx.users

    [carlos] = _notices(ctx, prop, u["carlos"])
    assert carlos.company_id == ctx.moyza.id
    assert carlos.url == f"/properties/{prop.id}"
    assert carlos.title == "Inmueble nuevo en MOYZA · PYTEST-NEW Piso"
    assert carlos.body == "Piso en Centro, Jaén · 120.000 €"
    data = ns.serialize(carlos)
    assert (data["icon"], data["tone"]) == ("home", "violet")

    # Mónica solo ve MOES: el aviso se crea en MOES y lleva a la pestaña de solo
    # lectura de MOYZA con la referencia en el buscador
    [monica] = _notices(ctx, prop, u["monica"])
    assert monica.company_id == ctx.moes.id
    url = urlsplit(monica.url)
    assert url.path == "/properties"
    assert parse_qs(url.query) == {"tab": ["other_company"], "company_id": [str(ctx.moyza.id)],
                                   "search": ["PYTEST-NEW-REF-1"]}

    assert _notices(ctx, prop, u["laura"]) == []      # la captadora ya tiene el de revisión
    assert _notices(ctx, prop, u["baja"]) == []
    assert _notices(ctx, prop, ctx.admin) == []

    # Un aviso por agente: otra pasada (o llamarlo otra vez) no repite
    assert _run(ctx, NOW + timedelta(minutes=10)) == 0
    assert svc.notify_new_property_to_all(ctx.db, prop, now=NOW + timedelta(minutes=20)) == 0
    assert len(_notices(ctx, prop, u["carlos"])) == 1 and len(_notices(ctx, prop, u["monica"])) == 1


def test_agente_de_las_dos_recibe_en_la_empresa_de_la_propiedad(ctx):
    """Propiedad de MOES captada por Mónica: Laura (de las dos) la recibe en MOES, con la ficha."""
    prop = _prop(ctx, "PYTEST-NEW MOES", agent="monica", company=ctx.moes, ref=None)
    _run(ctx)
    [laura] = _notices(ctx, prop, ctx.users["laura"])
    assert laura.company_id == ctx.moes.id
    assert laura.url == f"/properties/{prop.id}"
    assert laura.title == "Inmueble nuevo en MOES PREMIUM · PYTEST-NEW MOES"
    # Carlos (solo MOYZA): sin referencia, busca por el título
    [carlos] = _notices(ctx, prop, ctx.users["carlos"])
    assert carlos.company_id == ctx.moyza.id
    assert parse_qs(urlsplit(carlos.url).query)["search"] == ["PYTEST-NEW MOES"]
    assert _notices(ctx, prop, ctx.users["monica"]) == []


def test_el_agente_de_moes_lo_ve_en_su_recent(ctx):
    prop = _prop(ctx)
    _run(ctx)
    monica = ctx.users["monica"]
    [(_, company_ids)] = [(user, ids) for user, ids in ns.active_agent_users(ctx.db) if user.id == monica.id]
    titles = [n.title for n in ns.recent(ctx.db, monica.id, company_ids, kinds=NotificationKind.PROPERTY_KINDS)]
    assert "Inmueble nuevo en MOYZA · PYTEST-NEW Piso" in titles
    # Fuera de «Novedades» (va al cuadro de propiedades nuevas)
    assert all(n.kind != NotificationKind.PROPERTY_NEW for n in
               ns.recent(ctx.db, monica.id, company_ids, limit=50, exclude_kinds=NotificationKind.PROPERTY_KINDS))
    assert ns.unread_count(db=ctx.db, user_id=monica.id, company_id=company_ids,
                           kinds=[NotificationKind.PROPERTY_NEW]) >= 1
    assert prop.id in {n.entity_id for n in ns.recent(ctx.db, monica.id, company_ids, limit=50)}


# ---------------------------------------------------------------------------
# Cuándo no
# ---------------------------------------------------------------------------

def test_historica_y_no_activa_no_avisan(ctx):
    old = _prop(ctx, "PYTEST-NEW antigua", entry=NOW - timedelta(days=16), ref="PYTEST-NEW-OLD")
    sold = _prop(ctx, "PYTEST-NEW vendida", status="Vendida", ref="PYTEST-NEW-SOLD")
    _run(ctx)
    assert _notices(ctx, old) == [] and _notices(ctx, sold) == []
    # Aunque se llame a mano, una no activa no avisa
    assert svc.notify_new_property_to_all(ctx.db, sold, now=NOW) == 0


def test_interruptor_apagado_no_avisa_pero_el_captador_si(ctx, monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "PROPERTY_NEW_NOTIFY_ENABLED", False)
    prop = _prop(ctx)
    assert _run(ctx) == 1
    assert _notices(ctx, prop) == []
    assert svc.review_for_property(ctx.db, prop.id).notified_at == NOW


def test_si_falla_el_aviso_masivo_el_captador_se_avisa(ctx, monkeypatch):
    def boom(db):
        raise RuntimeError("sin destinatarios")
    monkeypatch.setattr(svc, "active_agent_users", boom)
    prop = _prop(ctx)
    assert _run(ctx) == 1
    ctx.db.expire_all()
    assert svc.review_for_property(ctx.db, prop.id).notified_at == NOW
    assert _notices(ctx, prop) == []


def test_captador_sin_usuario_avisa_a_todos(ctx):
    prop = _prop(ctx, agent="pepe")
    assert _run(ctx) == 0
    notified = {n.user_id for n in _notices(ctx, prop)}
    assert {ctx.users[k].id for k in ("laura", "carlos", "monica")} <= notified


# ---------------------------------------------------------------------------
# Seguimiento
# ---------------------------------------------------------------------------

def test_recuento_para_el_seguimiento(ctx):
    prop = _prop(ctx)
    _run(ctx)
    notices = _notices(ctx, prop)
    counts = svc.new_property_notice_counts(ctx.db, [prop.id])
    assert counts[prop.id] == (len({n.user_id for n in notices}), 0)
    ns.mark_read(ctx.db, ctx.users["carlos"].id, [ctx.moyza.id], all_=True)
    assert svc.new_property_notice_counts(ctx.db, [prop.id])[prop.id][1] == 1
    assert svc.new_property_notice_counts(ctx.db, []) == {}
