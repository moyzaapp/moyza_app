"""
Tests de la semana comercial (PLAN_SEIS_CAMBIOS_DICIEMBRE.md §A).

De viernes 14:00 a viernes 14:00 hora de Madrid, en UTC naive (así guarda la
base de datos). En invierno (CET) las 14:00 de Madrid son las 13:00 UTC; en
verano (CEST), las 12:00 UTC. Sin base de datos.

Ejecución dentro del contenedor:
    docker exec moyza_backend python -m pytest tests/test_business_week.py -q
"""
from datetime import date
from datetime import datetime
from datetime import timedelta

import pytest

from app.core import business_week as bw
from app.core.business_calendar import to_utc

# Viernes 4 dic 2026 14:00 Madrid (invierno)
DEC_4 = datetime(2026, 12, 4, 13, 0)


def madrid(*args) -> datetime:
    """Hora de pared de Madrid -> UTC naive."""
    return to_utc(datetime(*args))


class TestWeekStartContaining:

    def test_viernes_14_00_abre_semana(self):
        assert bw.week_start_containing(madrid(2026, 12, 4, 14, 0)) == DEC_4

    def test_viernes_13_59_es_de_la_semana_anterior(self):
        assert bw.week_start_containing(madrid(2026, 12, 4, 13, 59, 59)) == DEC_4 - timedelta(days=7)

    def test_jueves_23_59_madrid_es_de_la_semana_que_empezo_el_viernes_anterior(self):
        # Jueves 10 dic 23:59 Madrid = 22:59 UTC (mismo día UTC)
        assert bw.week_start_containing(madrid(2026, 12, 10, 23, 59)) == DEC_4

    def test_jueves_madrid_que_ya_es_viernes_en_utc_no_confunde(self):
        # Viernes 00:30 Madrid es jueves 23:30 UTC: sigue en la semana del viernes 4
        assert bw.week_start_containing(madrid(2026, 12, 11, 0, 30)) == DEC_4

    def test_sabado_domingo_y_lunes_son_de_la_misma_semana(self):
        for day in (5, 6, 7, 8, 9):
            assert bw.week_start_containing(madrid(2026, 12, day, 10, 0)) == DEC_4

    def test_en_verano_las_14_00_son_las_12_00_utc(self):
        assert bw.week_start_containing(datetime(2026, 7, 15, 9, 0)) == datetime(2026, 7, 10, 12, 0)


class TestWeekStartForDate:

    def test_viernes_y_sabado_dan_el_mismo_inicio(self):
        assert bw.week_start_for_date(date(2026, 12, 4)) == DEC_4
        assert bw.week_start_for_date(date(2026, 12, 5)) == DEC_4

    def test_jueves_es_de_la_semana_del_viernes_anterior(self):
        assert bw.week_start_for_date(date(2026, 12, 10)) == DEC_4
        assert bw.week_start_for_date(date(2026, 12, 3)) == DEC_4 - timedelta(days=7)

    def test_acepta_datetime(self):
        assert bw.week_start_for_date(datetime(2026, 12, 7, 23, 0)) == DEC_4


class TestBoundsAndShift:

    def test_semana_normal_dura_168_horas(self):
        start, end = bw.week_bounds(DEC_4)
        assert end == datetime(2026, 12, 11, 12, 59, 59)
        assert end + timedelta(seconds=1) - start == timedelta(hours=168)

    @pytest.mark.parametrize("start, hours", [
        # Último domingo de octubre (25 oct 2026): se atrasa la hora, 169 h
        (datetime(2026, 10, 23, 12, 0), 169),
        # Último domingo de marzo (29 mar 2026): se adelanta la hora, 167 h
        (datetime(2026, 3, 27, 13, 0), 167),
    ])
    def test_semana_del_cambio_de_hora(self, start, hours):
        _, end = bw.week_bounds(start)
        assert end + timedelta(seconds=1) - start == timedelta(hours=hours)
        # La siguiente empieza otra vez a las 14:00 de Madrid
        assert bw.shift_week(start, 1) == end + timedelta(seconds=1)
        assert bw.week_start_containing(end + timedelta(seconds=1)) == end + timedelta(seconds=1)

    def test_desplazar_ida_y_vuelta_a_traves_del_cambio_de_hora(self):
        start = datetime(2026, 11, 6, 13, 0)
        back = bw.shift_week(start, -40)
        assert bw.shift_week(back, 40) == start
        # Todas las semanas intermedias empiezan a las 14:00 de Madrid y no se solapan
        current = back
        for _ in range(40):
            following = bw.shift_week(current, 1)
            assert bw.week_end(current) == following - timedelta(seconds=1)
            assert bw.week_start_containing(following) == following
            current = following

    def test_dias_de_una_semana_comercial_de_viernes_a_jueves(self):
        assert bw.day_bounds(*bw.week_bounds(DEC_4)) == (date(2026, 12, 4), date(2026, 12, 10))

    def test_dias_de_mes_y_semana_antigua_sin_cambios(self):
        month = (datetime(2026, 11, 1), datetime(2026, 11, 30, 23, 59, 59))
        assert bw.day_bounds(*month) == (date(2026, 11, 1), date(2026, 11, 30))
        legacy = (datetime(2026, 11, 23), datetime(2026, 11, 29, 23, 59, 59))
        assert bw.day_bounds(*legacy) == (date(2026, 11, 23), date(2026, 11, 29))

    def test_parametro_de_url_es_el_viernes_en_madrid(self):
        assert bw.start_param(DEC_4) == "2026-12-04"
        assert bw.week_start_for_date(date.fromisoformat(bw.start_param(DEC_4))) == DEC_4


class TestLegacy:

    def test_lunes_00_00_es_inicio_antiguo(self):
        assert bw.is_legacy_week_start(datetime(2026, 11, 23))
        assert not bw.is_legacy_week_start(datetime(2026, 11, 23, 0, 0, 1))
        assert not bw.is_legacy_week_start(datetime(2026, 11, 24))
        assert not bw.is_legacy_week_start(DEC_4)
        assert not bw.is_legacy_week_start(None)

    def test_semana_antigua_conserva_tramo_lunes_a_domingo(self):
        start = datetime(2026, 11, 23)
        assert bw.week_bounds(start) == (start, datetime(2026, 11, 29, 23, 59, 59))
        assert bw.shift_week(start, 1) == datetime(2026, 11, 30)

    def test_etiqueta_de_inicio_antiguo(self):
        assert bw.week_label(datetime(2026, 11, 23)) == "23 nov – 29 nov 2026"
        assert bw.week_label(datetime(2025, 12, 29)) == "29 dic – 4 ene 2026"


class TestLabels:

    def test_etiqueta_semana_comercial(self):
        assert bw.week_label(DEC_4) == "vie 4 dic 14:00 – vie 11 dic 14:00 2026"

    def test_etiqueta_que_cruza_el_anio(self):
        start = bw.week_start_for_date(date(2026, 12, 25))
        assert bw.week_label(start) == "vie 25 dic 14:00 2026 – vie 1 ene 14:00 2027"

    def test_etiqueta_corta_del_eje(self):
        assert bw.week_short_label(DEC_4) == "4 dic"
        assert bw.week_short_label(datetime(2026, 11, 23)) == "23 nov"

    def test_tramo_en_una_frase(self):
        assert bw.week_range_text(DEC_4) == (
            "desde el viernes 4 de diciembre a las 14:00 hasta el viernes 11 de diciembre "
            "de 2026 a las 14:00 (hora de Madrid)"
        )
