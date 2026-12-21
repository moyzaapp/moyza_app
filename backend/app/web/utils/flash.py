import base64
import json
from typing import Any
from typing import Dict
from typing import List
from typing import Optional


FLASH_COOKIE_NAME = "moyza_flash"


def _encode(messages: List[Dict[str, Any]]) -> str:
    raw = json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_flash(raw_value: Optional[str]) -> List[Dict[str, Any]]:
    if not raw_value:
        return []

    try:
        decoded = base64.urlsafe_b64decode(raw_value.encode("ascii")).decode("utf-8")
        data = json.loads(decoded)
        if isinstance(data, list):
            return [m for m in data if isinstance(m, dict)]
    except Exception:
        return []

    return []


def set_flash(response, category: str, message: str, target: Optional[str] = None,
              details: Optional[List[str]] = None) -> None:
    """Store a one-time message in a cookie to be shown on the next page load.

    Categories: success | error | warning

    `target` (opcional): el mensaje no sale arriba de la página (base.html lo
    salta) sino en el bloque que lo pinta: p. ej. "off-market-photos", el bloque
    de fotos de la ficha, para que se lea junto a lo que falló
    (PLAN_PROPIEDADES_OFF_MARKET.md fase 3). `details`: líneas extra (un
    archivo rechazado por línea).
    """

    if target is None and not details:
        set_flashes(response, [(category, message)])
        return
    payload = {"category": category, "message": message}
    if target:
        payload["target"] = target
    if details:
        payload["details"] = list(details)
    _set_payload(response, [payload])


def set_flashes(response, messages) -> None:
    """Varios mensajes de una vez (`[(categoría, mensaje)]`), en el orden dado."""

    _set_payload(response, [{"category": category, "message": message} for category, message in messages])


def _set_payload(response, payload: List[Dict[str, Any]]) -> None:
    response.set_cookie(
        key=FLASH_COOKIE_NAME,
        value=_encode(payload),
        max_age=60,
        httponly=True,
        samesite="lax",
        path="/",
    )
