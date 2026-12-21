"""Fotos y documentos de las propiedades off-market en disco (PLAN_PROPIEDADES_OFF_MARKET.md §3.4).

    {OFF_MARKET_STORAGE_DIR}/{property_id}/
        photos/{uuid4hex}.jpg       # redimensionada: lado mayor <= 1600 px
        thumbs/{uuid4hex}.jpg       # miniatura: lado mayor <= 400 px (mismo nombre que la foto)
        documents/{uuid4hex}.{pdf|jpg|png}

En la base (`property_files.stored_path` / `thumb_path`) se guardan rutas
**relativas** a `OFF_MARKET_STORAGE_DIR` ("12/photos/ab….jpg"): la carpeta se
puede mover (o cambiar en los tests) sin tocar filas. La carpeta cuelga de
`storage`, pero AuthMiddleware da 404 en /storage/off_market y todo se sirve
por las rutas autenticadas (`web/routes/property_files.py`). Aquí solo se lee
y escribe disco; las filas y quién puede hacer qué están en
`property_files_service` y en las rutas.

Subidas: se comprueban la extensión del nombre y los bytes mágicos (el
`content_type` del navegador no basta) y el tamaño se mide leyendo por
bloques, cortando en cuanto pasa de 10 MB. Las fotos pasan por Pillow:
orientación EXIF corregida, siempre JPEG (un PNG con transparencia, sobre
fondo blanco), lado mayor limitado a 1600 px y miniatura de 400 px. Los
documentos se guardan tal cual.

Copia adaptada de `app/services/acquisition_storage.py` de la rama
`90-agregar-pestaña-de-captaciones` (validación por extensión + bytes mágicos,
lectura por bloques, nombre original sin carpetas). Cuando captaciones se
mezcle, los dos módulos se unifican en uno (la validación y la lectura son
las mismas; cambian la carpeta y el tratamiento de las fotos).
"""
import io
import logging
import shutil
import warnings
from dataclasses import dataclass
from pathlib import Path
from pathlib import PureWindowsPath
from uuid import uuid4

from PIL import Image
from PIL import ImageOps
from PIL import UnidentifiedImageError

from app.core.config import settings
from app.core.constants import PropertyFileKind

logger = logging.getLogger(__name__)

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_FILES_PER_UPLOAD = 10
MAX_PHOTOS_PER_PROPERTY = 30
MAX_DOCUMENTS_PER_PROPERTY = 10

PHOTO_MAX_SIDE = 1600
THUMB_MAX_SIDE = 400
JPEG_QUALITY = 85
THUMB_QUALITY = 80

_CHUNK_BYTES = 64 * 1024

# Extensión del nombre original -> (tipo MIME, extensión guardada, bytes mágicos)
_JPEG = ("image/jpeg", "jpg", b"\xff\xd8\xff")
_PNG = ("image/png", "png", b"\x89PNG\r\n\x1a\n")
_PDF = ("application/pdf", "pdf", b"%PDF-")
_ALLOWED = {
    PropertyFileKind.PHOTO: {".jpg": _JPEG, ".jpeg": _JPEG, ".png": _PNG},
    PropertyFileKind.DOCUMENT: {".jpg": _JPEG, ".jpeg": _JPEG, ".png": _PNG, ".pdf": _PDF},
}
_TYPE_ERRORS = {
    PropertyFileKind.PHOTO: "solo se admiten fotos JPG o PNG",
    PropertyFileKind.DOCUMENT: "solo se admiten documentos PDF, JPG o PNG",
}
SIZE_ERROR = "pesa más de 10 MB"
EMPTY_ERROR = "el archivo está vacío"
IMAGE_ERROR = "no es una imagen JPG o PNG válida"


class UploadError(ValueError):
    """Archivo no aceptado; el mensaje (en minúscula, sin el nombre) dice por qué."""


@dataclass(frozen=True)
class StoredFile:
    """Archivo ya guardado, con los datos de su fila en `property_files`."""

    original_name: str
    stored_path: str          # relativa a OFF_MARKET_STORAGE_DIR
    thumb_path: str | None    # relativa; solo fotos
    content_type: str
    size_bytes: int


# ---------------------------------------------------------------------------
# Rutas
# ---------------------------------------------------------------------------

def storage_root() -> Path:
    return Path(settings.OFF_MARKET_STORAGE_DIR)


def property_dir(property_id: int) -> Path:
    """Carpeta de una propiedad (no la crea)."""
    return storage_root() / str(int(property_id))


def absolute_path(relative: str | None) -> Path | None:
    """Ruta en disco de una ruta guardada, o None si sale de la carpeta.

    Las rutas las genera este módulo, pero se comprueba igualmente que no
    escapen de `OFF_MARKET_STORAGE_DIR` (ni "..", ni rutas absolutas).
    """
    if not relative:
        return None
    root = storage_root().resolve()
    path = (root / relative).resolve()
    if path != root and root in path.parents:
        return path
    logger.warning("Ruta de archivo off-market fuera de la carpeta: %s", relative)
    return None


def _new_relative(property_id: int, folder: str, extension: str, name: str | None = None) -> tuple[str, Path]:
    """(ruta relativa, ruta en disco con la carpeta creada) para un archivo nuevo."""
    name = name or uuid4().hex
    relative = f"{int(property_id)}/{folder}/{name}.{extension}"
    path = storage_root() / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    return relative, path


# ---------------------------------------------------------------------------
# Validación
# ---------------------------------------------------------------------------

def original_name(filename: str | None) -> str:
    """Nombre sin carpetas (algunos navegadores mandan la ruta de Windows)."""
    return PureWindowsPath((filename or "").strip()).name[:255]


def _read_limited(stream) -> bytes:
    """Contenido del archivo, o UploadError en cuanto pasa de MAX_FILE_BYTES."""
    try:
        stream.seek(0)
    except (AttributeError, OSError):
        pass
    chunks = []
    size = 0
    while True:
        chunk = stream.read(_CHUNK_BYTES)
        if not chunk:
            break
        size += len(chunk)
        if size > MAX_FILE_BYTES:
            raise UploadError(SIZE_ERROR)
        chunks.append(chunk)
    return b"".join(chunks)


def read_upload(kind: str, upload) -> tuple[str, tuple, bytes]:
    """(nombre original, (tipo MIME, extensión, mágicos), bytes) de una subida válida.

    `upload`: `UploadFile` o cualquier objeto con `filename` y `file`. Lanza
    UploadError si la extensión no es de las admitidas para `kind`, si pesa
    más de 10 MB, si está vacío o si los primeros bytes no son de ese tipo
    (un .jpg que en realidad es texto).
    """
    name = original_name(getattr(upload, "filename", ""))
    allowed = _ALLOWED[kind].get(Path(name).suffix.lower())
    if allowed is None:
        raise UploadError(_TYPE_ERRORS[kind])
    data = _read_limited(upload.file)
    if not data:
        raise UploadError(EMPTY_ERROR)
    if not data.startswith(allowed[2]):
        raise UploadError(IMAGE_ERROR if kind == PropertyFileKind.PHOTO else _TYPE_ERRORS[kind])
    return name, allowed, data


# ---------------------------------------------------------------------------
# Fotos
# ---------------------------------------------------------------------------

def _to_rgb(image: Image.Image) -> Image.Image:
    """RGB para JPEG; lo transparente (RGBA, LA, P con transparencia) sobre blanco."""
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    if image.mode != "RGB":
        return image.convert("RGB")
    return image


def process_photo(data: bytes) -> tuple[bytes, bytes, tuple[int, int]]:
    """(JPEG de la foto, JPEG de la miniatura, (ancho, alto) de la foto) a partir de los bytes.

    Corrige la orientación EXIF, convierte a RGB, limita el lado mayor a
    PHOTO_MAX_SIDE (nunca amplía) y saca la miniatura de THUMB_MAX_SIDE. Una
    imagen que Pillow no puede leer, truncada o desmesurada (bomba de
    descompresión) lanza UploadError.
    """
    try:
        with warnings.catch_warnings():
            # Por encima de ~89 Mpx Pillow solo avisa: aquí es un error
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as source:
                source.load()
                image = ImageOps.exif_transpose(source) or source
                image = _to_rgb(image)
                image.thumbnail((PHOTO_MAX_SIDE, PHOTO_MAX_SIDE), Image.Resampling.LANCZOS)
                photo = io.BytesIO()
                image.save(photo, "JPEG", quality=JPEG_QUALITY, optimize=True, progressive=True)
                thumb_image = image.copy()
                thumb_image.thumbnail((THUMB_MAX_SIDE, THUMB_MAX_SIDE), Image.Resampling.LANCZOS)
                thumb = io.BytesIO()
                thumb_image.save(thumb, "JPEG", quality=THUMB_QUALITY, optimize=True)
                return photo.getvalue(), thumb.getvalue(), image.size
    except (UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning,
            OSError, ValueError, SyntaxError) as error:
        logger.info("Foto off-market rechazada por Pillow: %s", error)
        raise UploadError(IMAGE_ERROR) from error


def save_photo(property_id: int, upload) -> StoredFile:
    """Valida, procesa y guarda una foto y su miniatura. Lanza UploadError."""
    name, _allowed, data = read_upload(PropertyFileKind.PHOTO, upload)
    photo_bytes, thumb_bytes, _size = process_photo(data)
    stem = uuid4().hex
    stored, photo_path = _new_relative(property_id, "photos", "jpg", stem)
    thumb, thumb_path = _new_relative(property_id, "thumbs", "jpg", stem)
    photo_path.write_bytes(photo_bytes)
    try:
        thumb_path.write_bytes(thumb_bytes)
    except OSError:
        photo_path.unlink(missing_ok=True)
        raise
    return StoredFile(
        original_name=name,
        stored_path=stored,
        thumb_path=thumb,
        content_type="image/jpeg",
        size_bytes=len(photo_bytes),
    )


# ---------------------------------------------------------------------------
# Documentos
# ---------------------------------------------------------------------------

def save_document(property_id: int, upload) -> StoredFile:
    """Valida y guarda un documento tal cual (PDF, JPG o PNG). Lanza UploadError."""
    name, (content_type, extension, _magic), data = read_upload(PropertyFileKind.DOCUMENT, upload)
    stored, path = _new_relative(property_id, "documents", extension)
    path.write_bytes(data)
    return StoredFile(
        original_name=name,
        stored_path=stored,
        thumb_path=None,
        content_type=content_type,
        size_bytes=len(data),
    )


def save_upload(property_id: int, kind: str, upload) -> StoredFile:
    if kind == PropertyFileKind.PHOTO:
        return save_photo(property_id, upload)
    if kind == PropertyFileKind.DOCUMENT:
        return save_document(property_id, upload)
    raise ValueError(f"Tipo de archivo no válido: {kind!r}")


# ---------------------------------------------------------------------------
# Borrado
# ---------------------------------------------------------------------------

def remove_file(relative: str | None) -> None:
    """Borra un archivo guardado si existe (foto, miniatura o documento quitado)."""
    path = absolute_path(relative)
    if path is not None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.exception("No se pudo borrar el archivo off-market %s", relative)


def remove_stored(stored: StoredFile) -> None:
    """Borra lo que se guardó de una subida (si la fila no llegó a la base)."""
    remove_file(stored.stored_path)
    remove_file(stored.thumb_path)


def delete_property_files(property_id: int) -> None:
    """Borra la carpeta entera de una propiedad (fotos, miniaturas y documentos).

    Hoy la app no borra propiedades (Propiedades → «Eliminar» archiva); se deja
    para cuando exista un borrado físico de una off-market: llamarlo después
    del commit que borra la fila (las filas de `property_files` caen con la
    propiedad por ON DELETE CASCADE).
    """
    folder = property_dir(property_id)
    if folder.exists():
        shutil.rmtree(folder, ignore_errors=True)
        logger.info("Carpeta de archivos de la propiedad %s borrada: %s", property_id, folder)
