import os
from datetime import date
from typing import Optional

from dotenv import load_dotenv

load_dotenv()


def _parse_date(value: Optional[str]) -> Optional[date]:
    """'YYYY-MM-DD' -> date; vacía o inválida -> None."""
    try:
        return date.fromisoformat(value.strip()) if value and value.strip() else None
    except ValueError:
        return None


class Settings:
    PROJECT_NAME: str = "MOYZA API"

    DB_HOST: str = os.getenv("DB_HOST")
    DB_PORT: str = os.getenv("DB_PORT")
    DB_USER: str = os.getenv("DB_USER")
    DB_PASSWORD: str = os.getenv("DB_PASSWORD")
    DB_NAME: str = os.getenv("DB_NAME")

    EVOLUTION_URL_SENDMEDIA: str = os.getenv("EVOLUTION_URL_SENDMEDIA")
    EVOLUTION_URL_SENDPRESENCE: str = os.getenv("EVOLUTION_URL_SENDPRESENCE")
    WHATSAPP_API_KEY: str = os.getenv("WHATSAPP_API_KEY")
    PUBLIC_BASE_URL: str = os.getenv("PUBLIC_BASE_URL", "https://moyza.duckdns.org")

    # Envío de la ficha de visita firmada por WhatsApp al comprador (al finalizar
    # la visita y con el botón "Enviar" del detalle de la propiedad). Desactivado
    # por decisión del usuario el 2026-10-18; se reactiva con
    # VISIT_SHEET_WHATSAPP_ENABLED=true sin tocar código. El PDF se genera igual.
    VISIT_SHEET_WHATSAPP_ENABLED: bool = os.getenv("VISIT_SHEET_WHATSAPP_ENABLED", "false").lower() in {"1", "true", "yes", "on"}

    AI_ENABLED: bool = os.getenv("AI_ENABLED", "true").lower() in {"1", "true", "yes", "on"}
    AI_PROVIDER: str = os.getenv("AI_PROVIDER", "openai")

    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY")
    OPENAI_MODEL: str = os.getenv("OPENAI_MODEL", "gpt-4o")
    OPENAI_MAX_TOKENS: int = int(os.getenv("OPENAI_MAX_TOKENS", "2000"))
    OPENAI_TEMPERATURE: float = float(os.getenv("OPENAI_TEMPERATURE", "0.3"))

    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY")
    GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-1.5-flash")

    # Gmail OAuth — recordatorio de compradores
    GMAIL_CREDENTIALS_PATH: str = os.getenv(
        "GMAIL_CREDENTIALS_PATH",
        "app/credentials/gmail_credentials.json"
    )
    GMAIL_TOKEN_PATH: str = os.getenv(
        "GMAIL_TOKEN_PATH",
        "app/credentials/gmail_token.json"
    )

    # Avisos de compradores en horas hábiles (PLAN_ALERTAS_DIAS_HABILES.md,
    # ajustado por PLAN_RECORDATORIO_SIN_RESPUESTA.md). Las horas se cuentan
    # solo en días hábiles de Jaén (24 h por día hábil,
    # app/core/business_calendar.py): 48 = dos días hábiles completos.
    # R1 "sin gestión": horas hábiles desde la última gestión real o la asignación
    BUYER_REMINDER_HOURS: int = int(os.getenv("BUYER_REMINDER_HOURS", "48"))
    # R1, aviso in-app: al cruzar el umbral y, si N > 0, de nuevo cada N días
    # hábiles mientras siga igual. 0 (por defecto desde PLAN_RUIDO_CAMPANA.md D5)
    # = un solo aviso por vencimiento; la ventana de inicio y el email ya
    # recuerdan lo que sigue pendiente. Vuelve a avisar si vuelve a vencer
    # (nueva asignación o gestión y otra vez 48 h hábiles sin nada).
    BUYER_REMINDER_REPEAT_BUSINESS_DAYS: int = int(os.getenv("BUYER_REMINDER_REPEAT_BUSINESS_DAYS", "0"))
    # R3 "volver a llamar": horas hábiles tras un seguimiento «Sin respuesta»
    # (un aviso por intento, sin repetición) y número máximo de intentos que
    # avisan; el último pide cerrar la alerta. La antigua R2 "sin avance"
    # (BUYER_STAGE_STALL_HOURS) ya no existe.
    BUYER_CALLBACK_HOURS: int = int(os.getenv("BUYER_CALLBACK_HOURS", "24"))
    BUYER_CALLBACK_MAX_ATTEMPTS: int = int(os.getenv("BUYER_CALLBACK_MAX_ATTEMPTS", "3"))
    # Corte de los avisos R1 y R3: solo cuentan las alertas cuya ventana de
    # asignación (`assigned_at`, o `created_at` si falta) empieza este día o
    # después, a las 00:00 de Madrid. Las anteriores llenaban la campana, el
    # email y el Inicio de ruido (decisión del 2026-10-26): siguen existiendo y
    # se cierran a mano; si se reasignan después del corte vuelven a avisar.
    # Formato YYYY-MM-DD; vacía o inválida = sin corte.
    BUYER_ATTENTION_SINCE: Optional[date] = _parse_date(os.getenv("BUYER_ATTENTION_SINCE", "2026-10-20"))

    # Mínimos nuevos del perfil del comprador (PLAN_PERFIL_ZONAS.md §4-4):
    # población concreta, zona si la población tiene zonas y dormitorios
    # máximos. Solo cuentan para los perfiles creados este día o después (00:00
    # de Madrid); los anteriores siguen con la regla antigua (tipo, precio
    # máximo y ubicación) y no pasan a incompletos. El formulario exige los
    # nuevos siempre que se guarda. Se pone en el .env si el despliegue no es
    # el 2026-10-29. Formato YYYY-MM-DD; vacía o inválida = sin corte (todos
    # los perfiles con la regla nueva).
    PROFILE_MINIMUMS_SINCE: Optional[date] = _parse_date(os.getenv("PROFILE_MINIMUMS_SINCE", "2026-10-29"))

    # Hora del día (Europe/Madrid) del email diario y los avisos in-app; solo
    # en días hábiles. Antes era 6 en UTC: revisar el .env al desplegar.
    BUYER_REMINDER_HOUR: int = int(os.getenv("BUYER_REMINDER_HOUR", "8"))

    # Habilitar/deshabilitar el recordatorio sin necesidad de eliminar el job
    BUYER_REMINDER_ENABLED: bool = os.getenv("BUYER_REMINDER_ENABLED", "true").lower() in {"1", "true", "yes", "on"}

    # Reserva de compradores (PLAN_RESERVA_COMPRADORES.md D5): una reserva sin
    # ningún cruce durante estos días recibe el aviso «¿Sigue buscando?» (y se
    # repite cada tanto si nadie hace nada). El job diario se puede apagar.
    BUYER_RESERVE_REVIEW_DAYS: int = int(os.getenv("BUYER_RESERVE_REVIEW_DAYS", "60"))
    BUYER_RESERVE_ENABLED: bool = os.getenv("BUYER_RESERVE_ENABLED", "true").lower() in {"1", "true", "yes", "on"}

    # Revisión de las propiedades nuevas por el captador
    # (PLAN_REVISION_PROPIEDADES_NUEVAS.md §4.6). La ETL del CRM escribe en
    # `properties` desde fuera de la app: el job `register_property_reviews`
    # registra cada POLL_MINUTES las propiedades sin revisión y avisa al
    # captador. Un solo recordatorio a las N horas hábiles sin revisar (P5);
    # el admin lo ve además en «Requiere atención». false = ni registro ni
    # avisos ni recordatorio (lo ya registrado se sigue viendo y se puede marcar).
    PROPERTY_REVIEW_ENABLED: bool = os.getenv("PROPERTY_REVIEW_ENABLED", "true").lower() in {"1", "true", "yes", "on"}
    PROPERTY_REVIEW_POLL_MINUTES: int = int(os.getenv("PROPERTY_REVIEW_POLL_MINUTES", "10"))
    PROPERTY_REVIEW_REMINDER_BUSINESS_HOURS: int = int(os.getenv("PROPERTY_REVIEW_REMINDER_BUSINESS_HOURS", "48"))
    # P7: una propiedad sin revisión cuyo `market_entry_date` (fecha de alta en
    # el CRM) tiene más de N días es una carga histórica, no una propiedad
    # nueva: queda `skipped` sin avisar. Sin fecha se trata como nueva.
    PROPERTY_REVIEW_MAX_AGE_DAYS: int = int(os.getenv("PROPERTY_REVIEW_MAX_AGE_DAYS", "15"))
    # Aviso «Inmueble nuevo» a todos los agentes activos de las dos empresas
    # (salvo el captador) en la misma pasada que el aviso de revisión
    # (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §C). Depende también de
    # PROPERTY_REVIEW_ENABLED: sin registro de propiedades nuevas no hay aviso.
    PROPERTY_NEW_NOTIFY_ENABLED: bool = os.getenv("PROPERTY_NEW_NOTIFY_ENABLED", "true").lower() in {"1", "true", "yes", "on"}

    # Semana comercial (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §A): empieza el día
    # WEEK_START_WEEKDAY (0 = lunes … 4 = viernes) a la hora WEEK_START_HOUR,
    # siempre en hora de Madrid. Por defecto, de viernes 14:00 a viernes 14:00.
    # El cron de congelación semanal (jobs/scheduler.py) lee los mismos valores.
    WEEK_START_WEEKDAY: int = int(os.getenv("WEEK_START_WEEKDAY", "4"))
    WEEK_START_HOUR: int = int(os.getenv("WEEK_START_HOUR", "14"))

    # Fotos y documentos de las propiedades off-market
    # (PLAN_PROPIEDADES_OFF_MARKET.md §3.4). Relativa al directorio de trabajo
    # (/app en el contenedor): cuelga de `storage`, que docker-compose monta
    # fuera del contenedor, así que persiste entre despliegues. Nunca se sirve
    # en abierto (AuthMiddleware da 404 en /storage/off_market): solo por las
    # rutas autenticadas de `web/routes/property_files.py`. Los tests la
    # cambian a `tmp_path`. Las fotos no se regeneran: entra en la copia de
    # seguridad de `storage/`.
    OFF_MARKET_STORAGE_DIR: str = os.getenv("OFF_MARKET_STORAGE_DIR", "storage/off_market")

    # Correo de bienvenida con credenciales al crear un usuario
    WELCOME_EMAIL_ENABLED: bool = os.getenv("WELCOME_EMAIL_ENABLED", "true").lower() in {"1", "true", "yes", "on"}

    @property
    def DATABASE_URL(self):
        return (
            f"postgresql+psycopg2://"
            f"{self.DB_USER}:{self.DB_PASSWORD}"
            f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"
        )

    def public_url(self, path: str) -> str:
        return f"{self.PUBLIC_BASE_URL.rstrip('/')}/{path.lstrip('/')}"

settings = Settings()
