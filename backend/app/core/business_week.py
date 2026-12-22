"""Semana comercial (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §A).

- La semana comercial va de **viernes 14:00 a viernes 14:00, hora de Madrid**
  (`settings.WEEK_START_WEEKDAY` = 4 y `settings.WEEK_START_HOUR` = 14). La
  zona es siempre Europe/Madrid.
- Entradas y salidas en **UTC naive**, como guarda la base de datos. Los
  límites se calculan en hora de Madrid y se convierten a UTC, así que la
  semana del cambio de hora dura 167 h (marzo) o 169 h (octubre): es correcto.
- Inicios antiguos: los snapshots y objetivos semanales anteriores al cambio
  tienen `period_start` = lunes 00:00:00 (semana lunes-domingo en UTC). Se
  reconocen con `is_legacy_week_start`, conservan su tramo (lunes 00:00 →
  domingo 23:59:59) y su etiqueta de siempre («23 nov – 29 nov 2026»).
- Columnas de fecha sin hora (`closings.closed_on`): el día D cuenta en la
  semana de `week_start_for_date(D)` (la que empieza el viernes ≤ D): un
  viernes cuenta en la semana que empieza ese viernes a las 14:00. Ver
  `day_bounds`. Desde 2026-12-22, salvo si se registró el mismo día, en cuyo
  caso decide la hora de registro (`record_moment`,
  PLAN_CAPTACIONES_HORA_REGISTRO.md, D1): un viernes registrado antes de las
  14:00 es de la semana que acaba ese viernes.

Sin base de datos: todo es puro y se prueba en tests/test_business_week.py.
"""
from datetime import date
from datetime import datetime
from datetime import time
from datetime import timedelta
from typing import Optional

from app.core.business_calendar import WEEKDAYS
from app.core.business_calendar import to_madrid
from app.core.business_calendar import to_utc
from app.core.config import settings

DAYS_PER_WEEK = 7
LEGACY_WEEKDAY = 0  # lunes: inicio de las semanas antiguas (UTC 00:00)

WEEKDAY_ABBR = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
MONTH_ABBR = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
MONTHS_LONG = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)

# Texto corto para ayudas y leyendas de las pantallas
WEEK_RULE_TEXT = "semana comercial: de viernes 14:00 a viernes 14:00"


def start_weekday() -> int:
    return settings.WEEK_START_WEEKDAY


def start_hour() -> int:
    return settings.WEEK_START_HOUR


def week_start_for_date(day) -> datetime:
    """Inicio (UTC naive) de la semana «del» día `day`.

    Es el viernes 14:00 Madrid del viernes más reciente ≤ `day`: la semana
    del viernes D empieza en D 14:00 y sábado, domingo… jueves siguientes
    caen en ella. Se usa con fechas sin hora: el `period_start=YYYY-MM-DD` de
    la URL (los enlaces escriben la fecha del viernes) y `closings.closed_on`.
    Acepta `date` o `datetime` (se usa su fecha tal cual, sin convertir zona).
    """
    if isinstance(day, datetime):
        day = day.date()
    first_day = day - timedelta(days=(day.weekday() - start_weekday()) % DAYS_PER_WEEK)
    return to_utc(datetime.combine(first_day, time(start_hour())))


def week_start_containing(moment_utc: datetime) -> datetime:
    """Último viernes 14:00 Madrid ≤ `moment_utc` (entrada y salida en UTC naive)."""
    local_day = to_madrid(moment_utc).date()
    start = week_start_for_date(local_day)
    if start > moment_utc:
        # Viernes antes de las 14:00: aún es la semana anterior
        start = week_start_for_date(local_day - timedelta(days=DAYS_PER_WEEK))
    return start


def record_moment(day: date, created_at: datetime) -> datetime:
    """Momento (UTC naive) de un registro manual con fecha `day` registrado en `created_at`.

    PLAN_CAPTACIONES_HORA_REGISTRO.md, D1. Si se registró el mismo día de
    Madrid que su fecha, el momento es `created_at` (la hora real de
    registro). Si se registró otro día, `day` a las 14:00 de Madrid en UTC,
    que cae en `week_start_for_date(day)`: la regla de siempre para fechas
    sin hora (un viernes abre semana; otro día es de la del viernes
    anterior). La gemela en SQL es `app.models.closing.closing_moment_sql`.
    """
    if to_madrid(created_at).date() == day:
        return created_at
    return to_utc(datetime.combine(day, time(start_hour())))


def record_week_start(day: date, created_at: datetime) -> datetime:
    """Inicio de la semana comercial de un registro manual (D1 y D2): la del momento."""
    return week_start_containing(record_moment(day, created_at))


def is_legacy_week_start(value: Optional[datetime]) -> bool:
    """True si `value` es un inicio de semana antiguo: lunes 00:00:00 (UTC naive).

    Lo tienen los snapshots y objetivos semanales congelados antes del cambio
    a la semana comercial. Un inicio de la semana actual nunca es lunes 00:00
    con la configuración por defecto; si alguna vez lo fuera, no es antiguo.
    """
    if value is None:
        return False
    return (
        value.weekday() == LEGACY_WEEKDAY
        and value.time() == time.min
        and week_start_containing(value) != value
    )


def shift_week(start: datetime, steps: int) -> datetime:
    """Inicio de la semana `steps` posiciones antes (<0) o después (>0).

    Se suman días en hora de Madrid para que el cambio de hora no desplace
    las 14:00. Un inicio antiguo suma semanas de 7 × 24 h (UTC).
    """
    if is_legacy_week_start(start):
        return start + timedelta(days=DAYS_PER_WEEK * steps)
    return to_utc(to_madrid(start) + timedelta(days=DAYS_PER_WEEK * steps))


def week_end(start: datetime) -> datetime:
    """Último segundo de la semana que empieza en `start` (UTC naive).

    Un segundo antes del inicio de la siguiente: viernes 13:59:59 Madrid. La
    semana del cambio de hora dura 167 o 169 horas. Inicio antiguo: domingo
    23:59:59 (UTC), como siempre.
    """
    return shift_week(start, 1) - timedelta(seconds=1)


def week_bounds(start: datetime) -> tuple:
    """(inicio, fin) de la semana que empieza en `start`."""
    return start, week_end(start)


def is_business_week_bounds(start: datetime, end: datetime) -> bool:
    """True si [start, end] es exactamente una semana comercial (no antigua)."""
    return (
        not is_legacy_week_start(start)
        and week_start_containing(start) == start
        and week_end(start) == end
    )


def day_bounds(start: datetime, end: datetime) -> tuple:
    """(primer día, último día) de [start, end] para columnas de fecha sin hora.

    En una semana comercial, del viernes de inicio al jueves siguiente (fechas
    de Madrid), igual que `week_start_for_date`: los días de dos semanas
    seguidas no se solapan. En el resto de períodos (mes, año, semanas
    antiguas: límites a 00:00:00 y 23:59:59 UTC) las fechas de los límites.
    """
    if is_business_week_bounds(start, end):
        first = to_madrid(start).date()
        return first, first + timedelta(days=DAYS_PER_WEEK - 1)
    return start.date(), end.date()


def start_param(start: datetime) -> str:
    """Fecha `YYYY-MM-DD` de la URL para la semana que empieza en `start`.

    Es la fecha del viernes de inicio en Madrid, que `week_start_for_date`
    vuelve a convertir en el mismo inicio. Un inicio antiguo da su lunes.
    """
    if is_legacy_week_start(start):
        return start.strftime("%Y-%m-%d")
    return to_madrid(start).strftime("%Y-%m-%d")


def _short(local: datetime, with_time: bool = True) -> str:
    text = f"{WEEKDAY_ABBR[local.weekday()]} {local.day} {MONTH_ABBR[local.month - 1]}"
    return f"{text} {local.strftime('%H:%M')}" if with_time else text


def week_label(start: datetime) -> str:
    """«vie 4 dic 14:00 – vie 11 dic 14:00 2026» (hora de Madrid).

    Si la semana cruza de año, cada extremo lleva el suyo. Un inicio antiguo
    conserva la etiqueta de antes: «23 nov – 29 nov 2026» (lunes a domingo).
    """
    if is_legacy_week_start(start):
        end = start + timedelta(days=DAYS_PER_WEEK - 1)
        return (
            f"{start.day} {MONTH_ABBR[start.month - 1]} – "
            f"{end.day} {MONTH_ABBR[end.month - 1]} {end.year}"
        )
    local_start = to_madrid(start)
    local_next = to_madrid(shift_week(start, 1))
    if local_start.year != local_next.year:
        return f"{_short(local_start)} {local_start.year} – {_short(local_next)} {local_next.year}"
    return f"{_short(local_start)} – {_short(local_next)} {local_next.year}"


def week_short_label(start: datetime) -> str:
    """«4 dic»: día de inicio en Madrid (ejes de las tendencias)."""
    local = start if is_legacy_week_start(start) else to_madrid(start)
    return f"{local.day} {MONTH_ABBR[local.month - 1]}"


def week_range_text(start: datetime) -> str:
    """Tramo en una frase (regla de los indicadores):
    «desde el viernes 4 de diciembre a las 14:00 hasta el viernes 11 de
    diciembre de 2026 a las 14:00 (hora de Madrid)»."""
    def long(local: datetime, with_year: bool) -> str:
        year = f" de {local.year}" if with_year else ""
        return (
            f"{WEEKDAYS[local.weekday()]} {local.day} de {MONTHS_LONG[local.month - 1]}{year} "
            f"a las {local.strftime('%H:%M')}"
        )

    local_start = to_madrid(start)
    local_next = to_madrid(shift_week(start, 1))
    return (
        f"desde el {long(local_start, local_start.year != local_next.year)} "
        f"hasta el {long(local_next, True)} (hora de Madrid)"
    )
