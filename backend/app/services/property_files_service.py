"""Fotos y documentos de una propiedad off-market: filas y reglas (PLAN_PROPIEDADES_OFF_MARKET.md §3.4, D12).

El disco lo lleva `property_files_storage`; aquí van las filas de
`property_files` y sus reglas:

- Límites: 30 fotos y 10 documentos por propiedad, 10 archivos por envío,
  10 MB cada uno. Un envío con más de 10 se rechaza entero; dentro del
  envío, cada archivo se acepta o se rechaza por su cuenta (el resultado dice
  cuál falló y por qué).
- La primera foto que se sube es la portada; se puede cambiar. Siempre hay
  como mucho una (índice parcial único `uq_property_files_cover`): al cambiarla
  se quita primero la anterior. Si se borra la portada, pasa a serlo la
  primera foto que quede.
- `position`: orden de la galería (0, 1, 2…). Se renumera al reordenar y al
  borrar, para que las flechas siempre muevan un puesto.
- Al borrar una foto o un documento se borra su archivo del disco después
  del commit (si el commit falla, el archivo sigue ahí y la fila también).
  Si falla el commit de una subida, se borra lo que se acababa de escribir.

Quién puede hacer qué (solo el admin escribe, D5) lo comprueban las rutas.
"""
import logging
from dataclasses import dataclass
from dataclasses import field

from sqlalchemy.orm import Session

from app.core.constants import PropertyFileKind
from app.models.property_file import PropertyFile
from app.services import property_files_storage as storage
from app.services.property_files_storage import UploadError

logger = logging.getLogger(__name__)

MAX_PER_PROPERTY = {
    PropertyFileKind.PHOTO: storage.MAX_PHOTOS_PER_PROPERTY,
    PropertyFileKind.DOCUMENT: storage.MAX_DOCUMENTS_PER_PROPERTY,
}
_NOUNS = {
    PropertyFileKind.PHOTO: ("foto", "fotos"),
    PropertyFileKind.DOCUMENT: ("documento", "documentos"),
}


class PropertyFilesError(ValueError):
    """Acción no válida sobre los archivos (mensaje listo para el usuario)."""


@dataclass
class UploadResult:
    kind: str
    saved: list = field(default_factory=list)       # PropertyFile creados
    rejected: list = field(default_factory=list)    # [(nombre, motivo)]

    def noun(self, count: int) -> str:
        singular, plural = _NOUNS[self.kind]
        return singular if count == 1 else plural

    def summary(self) -> tuple[str, str, list[str]]:
        """(categoría del flash, mensaje, detalle por archivo rechazado)."""
        details = [f"«{name}»: {reason}" for name, reason in self.rejected]
        saved = len(self.saved)
        if saved and not self.rejected:
            verb = "Se subió" if saved == 1 else "Se subieron"
            return "success", f"{verb} {saved} {self.noun(saved)}", []
        if saved:
            verb = "Se subió" if saved == 1 else "Se subieron"
            failed = len(self.rejected)
            return ("warning",
                    f"{verb} {saved} {self.noun(saved)}; {failed} no se {'subió' if failed == 1 else 'subieron'}",
                    details)
        failed = len(self.rejected)
        return ("error",
                f"No se {'subió' if failed == 1 else 'subieron'} {'el archivo' if failed == 1 else f'los {failed} archivos'}",
                details)


def _is_file(upload) -> bool:
    """Un archivo elegido de verdad (el navegador manda una parte vacía si no se elige ninguno)."""
    return bool(getattr(upload, "filename", None)) and hasattr(upload, "file")


def files_of(db: Session, property_id: int, kind: str) -> list:
    return (
        db.query(PropertyFile)
        .filter(PropertyFile.property_id == property_id, PropertyFile.kind == kind)
        .order_by(PropertyFile.position, PropertyFile.id)
        .all()
    )


def get_file(db: Session, property_id: int, file_id: int):
    """El archivo de esa propiedad, o None (un id de otra propiedad no vale)."""
    return (
        db.query(PropertyFile)
        .filter(PropertyFile.id == file_id, PropertyFile.property_id == property_id)
        .first()
    )


def upload(db: Session, prop, kind: str, uploads, user) -> UploadResult:
    """Guarda los archivos elegidos de un envío (fotos o documentos).

    Lanza PropertyFilesError si el tipo no vale, si no se eligió ninguno o si
    son más de 10. Cada archivo no válido (tipo, bytes, tamaño, cupo de la
    propiedad lleno) queda en `rejected` con su motivo y el resto se guarda.
    """
    if not PropertyFileKind.is_valid(kind):
        raise PropertyFilesError("Tipo de archivo no válido.")
    files = [item for item in (uploads or []) if _is_file(item)]
    if not files:
        raise PropertyFilesError(
            "Elige al menos una foto." if kind == PropertyFileKind.PHOTO else "Elige al menos un documento."
        )
    if len(files) > storage.MAX_FILES_PER_UPLOAD:
        raise PropertyFilesError(
            f"Se pueden subir como mucho {storage.MAX_FILES_PER_UPLOAD} archivos de una vez "
            f"(has elegido {len(files)}). No se ha subido ninguno."
        )

    existing = files_of(db, prop.id, kind)
    limit = MAX_PER_PROPERTY[kind]
    room = max(limit - len(existing), 0)
    next_position = max((f.position or 0 for f in existing), default=-1) + 1
    has_cover = any(f.is_cover for f in existing)

    result = UploadResult(kind=kind)
    stored_now = []
    try:
        for item in files:
            name = storage.original_name(item.filename) or "archivo"
            if room <= 0:
                result.rejected.append((name, f"ya hay {limit} {_NOUNS[kind][1]}, el máximo por propiedad"))
                continue
            try:
                stored = storage.save_upload(prop.id, kind, item)
            except UploadError as error:
                result.rejected.append((name, str(error)))
                continue
            stored_now.append(stored)
            row = PropertyFile(
                property_id=prop.id,
                kind=kind,
                original_name=stored.original_name,
                stored_path=stored.stored_path,
                thumb_path=stored.thumb_path,
                content_type=stored.content_type,
                size_bytes=stored.size_bytes,
                position=next_position if kind == PropertyFileKind.PHOTO else 0,
                is_cover=(kind == PropertyFileKind.PHOTO and not has_cover),
                uploaded_by=getattr(user, "id", None),
            )
            has_cover = has_cover or row.is_cover
            next_position += 1
            room -= 1
            db.add(row)
            result.saved.append(row)
        if result.saved:
            db.commit()
            for row in result.saved:
                db.refresh(row)
    except Exception:
        db.rollback()
        for stored in stored_now:
            storage.remove_stored(stored)
        raise
    return result


def _renumber(photos: list) -> None:
    for index, photo in enumerate(photos):
        if photo.position != index:
            photo.position = index


def set_cover(db: Session, prop, file) -> None:
    """La foto pasa a ser la portada (la anterior deja de serlo)."""
    if file.kind != PropertyFileKind.PHOTO:
        raise PropertyFilesError("Solo una foto puede ser la portada.")
    if file.is_cover:
        return
    try:
        for photo in files_of(db, prop.id, PropertyFileKind.PHOTO):
            if photo.is_cover:
                photo.is_cover = False
        # Primero se quita la anterior: el índice parcial único no admite dos a la vez
        db.flush()
        file.is_cover = True
        db.commit()
    except Exception:
        db.rollback()
        raise


def reorder(db: Session, prop, order=None, file_id=None, direction=None) -> None:
    """Cambia el orden de las fotos.

    - `order`: los ids de todas las fotos en el orden nuevo (lo manda el JS de
      las flechas). Tiene que ser exactamente el conjunto de fotos.
    - `file_id` + `direction` ("up" / "down"): mueve una foto un puesto (las
      flechas sin JS). En el borde no hace nada.
    """
    photos = files_of(db, prop.id, PropertyFileKind.PHOTO)
    by_id = {photo.id: photo for photo in photos}
    if order is not None:
        try:
            ids = [int(value) for value in order]
        except (TypeError, ValueError):
            raise PropertyFilesError("Orden de fotos no válido.")
        if len(ids) != len(by_id) or set(ids) != set(by_id):
            raise PropertyFilesError("Las fotos han cambiado mientras ordenabas. Recarga la página.")
        new_order = [by_id[i] for i in ids]
    else:
        if file_id not in by_id or direction not in ("up", "down"):
            raise PropertyFilesError("Foto no encontrada.")
        new_order = list(photos)
        index = new_order.index(by_id[file_id])
        target = index - 1 if direction == "up" else index + 1
        if 0 <= target < len(new_order):
            new_order[index], new_order[target] = new_order[target], new_order[index]
    try:
        _renumber(new_order)
        db.commit()
    except Exception:
        db.rollback()
        raise


def delete(db: Session, prop, file) -> None:
    """Borra una foto o un documento (fila y archivos del disco).

    Si era la portada, la primera foto que queda pasa a serlo; las fotos se
    renumeran.
    """
    paths = (file.stored_path, file.thumb_path)
    was_cover = file.kind == PropertyFileKind.PHOTO and file.is_cover
    kind = file.kind
    try:
        db.delete(file)
        db.flush()
        if kind == PropertyFileKind.PHOTO:
            remaining = files_of(db, prop.id, PropertyFileKind.PHOTO)
            _renumber(remaining)
            if was_cover and remaining:
                remaining[0].is_cover = True
        db.commit()
    except Exception:
        db.rollback()
        raise
    # Fuera de la base ya no existe: se borra el disco (un fallo aquí solo deja un archivo huérfano)
    for path in paths:
        storage.remove_file(path)
    # La relación `prop.files` puede tener la fila cacheada
    db.expire(prop, ["files"])
