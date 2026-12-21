"""Fotos y documentos de una propiedad off-market.

PLAN_PROPIEDADES_OFF_MARKET.md D12 y §3.2. Fotos y documentos en la misma
tabla (`kind`: `PropertyFileKind.PHOTO` | `DOCUMENT`). Las rutas son relativas
a la carpeta de almacenamiento (`OFF_MARKET_STORAGE_DIR`, p. ej. `12/photos/ab….jpg`)
y nunca se sirven por `/storage`: solo por rutas autenticadas.

- `thumb_path`: miniatura de 400 px, solo fotos.
- `position`: orden de las fotos en la galería y en el PDF.
- `is_cover`: portada; una sola por propiedad (lo garantiza el servicio de
  archivos y, por si acaso, el índice parcial único `uq_property_files_cover`).

Disco en `services/property_files_storage.py`, reglas (cupos, portada, orden,
borrado) en `services/property_files_service.py` y rutas autenticadas en
`web/routes/property_files.py` (fase 3).
"""
from datetime import datetime

from sqlalchemy import Boolean
from sqlalchemy import Column
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import SmallInteger
from sqlalchemy import String
from sqlalchemy import text
from sqlalchemy.orm import relationship

from app.db.base import Base


class PropertyFile(Base):

    __tablename__ = "property_files"
    __table_args__ = (
        # Galería ordenada y documentos de una propiedad
        Index("ix_property_files_property_kind_position", "property_id", "kind", "position"),
        # Una sola portada por propiedad
        Index(
            "uq_property_files_cover",
            "property_id",
            unique=True,
            postgresql_where=text("is_cover"),
        ),
    )

    id = Column(Integer, primary_key=True, index=True)

    property_id = Column(
        Integer,
        ForeignKey("properties.id", ondelete="CASCADE"),
        nullable=False,
    )

    # PropertyFileKind: photo / document
    kind = Column(String(10), nullable=False)

    # Nombre con el que se subió (se enseña en los documentos)
    original_name = Column(String(255), nullable=False)

    # Rutas relativas a la carpeta de almacenamiento
    stored_path = Column(String(500), nullable=False)
    thumb_path = Column(String(500), nullable=True)

    content_type = Column(String(100), nullable=False)
    size_bytes = Column(Integer, nullable=False)

    position = Column(SmallInteger, nullable=False, default=0, server_default="0")
    is_cover = Column(Boolean, nullable=False, default=False, server_default="false")

    uploaded_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)

    property = relationship("Property", back_populates="files")
    uploaded_by_user = relationship("User", foreign_keys=[uploaded_by])
