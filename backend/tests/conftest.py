"""Configuración común de pytest.

Los modelos se registran en `app.db.base`; importar un modelo suelto antes
de ese módulo provoca una importación circular. Cargarlo aquí garantiza el
orden correcto en todos los tests.

`settings.BUYER_ATTENTION_SINCE` (corte de los avisos de compradores) se
anula en todos los tests: muchos usan fechas fijas anteriores al corte. Los
tests del corte lo pasan explícito (`since=`) o lo fijan con `monkeypatch`.
La app levantada (tests de integración por HTTP) usa el valor real, que sigue
en `Settings.BUYER_ATTENTION_SINCE`.

Los entornos en memoria usan SQLite, que no tiene `translate()` de PostgreSQL
(`buyer_matching.elevator_type_clause`): se registra en cada conexión.
"""
import sqlite3

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

import app.db.base  # noqa: F401


def _pg_translate(text, source, target):
    """`translate()` de PostgreSQL: carácter a carácter; NULL si falta algún argumento."""
    if text is None or source is None or target is None:
        return None
    return text.translate({ord(ch): (target[i] if i < len(target) else None) for i, ch in enumerate(source)})


@event.listens_for(Engine, "connect")
def _registrar_translate_en_sqlite(dbapi_connection, _record):
    if isinstance(dbapi_connection, sqlite3.Connection):
        dbapi_connection.create_function("translate", 3, _pg_translate, deterministic=True)


@pytest.fixture(autouse=True)
def _sin_corte_de_avisos(monkeypatch):
    from app.core.config import settings
    monkeypatch.setattr(settings, "BUYER_ATTENTION_SINCE", None)
