import os
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.core.logging_config import setup_logging
from app.db.base import Base
from app.db.session import engine
from app.api.v1.router import api_router
from app.web.routes import dashboard, clients, agents, auth, properties, reports, report_logs, ai_logs, visits, alerts, activity_logs, commercial_results, company, notifications
from app.web.routes import property_review_audit
from app.web.routes import off_market
from app.web.routes import property_files
from app.web.routes import property_sheet
from app.web.middleware.auth import AuthMiddleware
from app.web.middleware.flash import FlashMiddleware
from app.web.middleware.activity import ActivityMiddleware
from app.core.request_metrics import RequestMetricsMiddleware, install_query_counter
from app.jobs.scheduler import start_scheduler, shutdown_scheduler

# Configurar logging antes de inicializar la app
setup_logging()
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Maneja el ciclo de vida de la aplicación."""
    # Startup
    logger.info("Iniciando aplicación MOYZA")
    start_scheduler()
    yield
    # Shutdown
    logger.info("Deteniendo aplicación MOYZA")
    shutdown_scheduler()


app = FastAPI(title="MOYZA API", lifespan=lifespan)

if os.getenv("DB_AUTOCREATE", "false").lower() == "true":
    Base.metadata.create_all(bind=engine)

app.add_middleware(AuthMiddleware)
app.add_middleware(FlashMiddleware)
app.add_middleware(ActivityMiddleware)
# El último añadido es el más externo: mide la petición completa
app.add_middleware(RequestMetricsMiddleware)
install_query_counter(engine)

app.include_router(api_router, prefix="/api/v1")
app.mount("/static", StaticFiles(directory="app/static"), name="static")
app.mount("/storage", StaticFiles(directory="storage"), name="storage")
app.include_router(dashboard.router)
app.include_router(clients.router)
app.include_router(agents.router)
app.include_router(auth.router)
# Antes que properties: /properties/seguimiento-nuevas no debe caer en /properties/{property_id}
app.include_router(property_review_audit.router)
app.include_router(properties.router)
# Propiedades off-market, solo admin (PLAN_PROPIEDADES_OFF_MARKET.md §3.5)
app.include_router(off_market.router)
# Fotos y documentos de las off-market por rutas autenticadas (fase 3, §3.4)
app.include_router(property_files.router)
# Ficha comercial en PDF de las off-market, admin y agente (fase 4b, §3.6)
app.include_router(property_sheet.router)
app.include_router(visits.router)
app.include_router(reports.router)
app.include_router(report_logs.router)
app.include_router(ai_logs.router)
app.include_router(alerts.router)
app.include_router(activity_logs.router)
app.include_router(commercial_results.router)
app.include_router(company.router)
app.include_router(notifications.router)


@app.get("/")
def root():
    return {"message": "MOYZA API"}