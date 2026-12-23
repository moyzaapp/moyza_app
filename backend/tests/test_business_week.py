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


# Viernes 11 y 18 dic 2026 14:00 Madrid (invierno): semanas de la captación de ejemplo
DEC_11 = datetime(2026, 12, 11, 13, 0)
DEC_18 = datetime(2026, 12, 18, 13, 0)
FRI_18 = date(2026, 12, 18)


class TestRecordMoment:
    """Momento de un registro manual (PLAN_CAPTACIONES_HORA_REGISTRO.md, D1)."""

    def test_viernes_registrado_ese_dia_por_la_manana_es_de_la_semana_anterior(self):
        created = madrid(2026, 12, 18, 11, 37)            # 10:37 UTC
        assert bw.record_moment(FRI_18, created) == created
        assert bw.record_week_start(FRI_18, created) == DEC_11

    def test_viernes_registrado_ese_dia_por_la_tarde_es_de_la_semana_nueva(self):
        created = madrid(2026, 12, 18, 15, 0)
        assert bw.record_moment(FRI_18, created) == created
        assert bw.record_week_start(FRI_18, created) == DEC_18

    def test_corte_exacto_de_las_14_00(self):
        assert bw.record_week_start(FRI_18, madrid(2026, 12, 18, 13, 59, 59)) == DEC_11
        assert bw.record_week_start(FRI_18, madrid(2026, 12, 18, 14, 0)) == DEC_18

    def test_registrado_otro_dia_es_la_fecha_a_las_14_00_de_madrid(self):
        # El lunes registra el viernes: viernes 14:00 Madrid, semana nueva
        monday = madrid(2026, 12, 21, 9, 0)
        assert bw.record_moment(FRI_18, monday) == DEC_18
        assert bw.record_week_start(FRI_18, monday) == DEC_18
        # Jueves registrado otro día: semana del viernes anterior
        thursday = date(2026, 12, 17)
        assert bw.record_moment(thursday, monday) == datetime(2026, 12, 17, 13, 0)
        assert bw.record_week_start(thursday, monday) == DEC_11
        # Coincide siempre con la regla de las fechas sin hora
        for offset in range(-10, 10):
            day = FRI_18 + timedelta(days=offset)
            assert bw.record_week_start(day, monday + timedelta(days=30)) == bw.week_start_for_date(day)

    def test_jueves_registrado_ese_dia_sigue_en_su_semana(self):
        assert bw.record_week_start(date(2026, 12, 17), madrid(2026, 12, 17, 20, 0)) == DEC_11

    @pytest.mark.parametrize("day, expected", [
        (date(2026, 3, 27), datetime(2026, 3, 27, 13, 0)),    # viernes antes del cambio (CET)
        (date(2026, 3, 29), datetime(2026, 3, 29, 12, 0)),    # domingo del cambio (CEST)
        (date(2026, 4, 3), datetime(2026, 4, 3, 12, 0)),      # viernes después (CEST)
        (date(2026, 10, 23), datetime(2026, 10, 23, 12, 0)),  # viernes antes del cambio (CEST)
        (date(2026, 10, 25), datetime(2026, 10, 25, 13, 0)),  # domingo del cambio (CET)
        (date(2026, 10, 30), datetime(2026, 10, 30, 13, 0)),  # viernes después (CET)
    ])
    def test_cambio_de_hora_14_00_de_madrid_bien_convertido(self, day, expected):
        other_day = datetime(2027, 1, 15, 10, 0)
        assert bw.record_moment(day, other_day) == expected

    def test_medianoche_de_madrid_cuenta_como_mismo_dia(self):
        # Sábado 19 a las 00:30 Madrid = viernes 18 a las 23:30 UTC
        created = madrid(2026, 12, 19, 0, 30)
        assert created == datetime(2026, 12, 18, 23, 30)
        assert bw.record_moment(date(2026, 12, 19), created) == created
        assert bw.record_week_start(date(2026, 12, 19), created) == DEC_18
        # Con fecha del viernes, ese registro ya es de otro día (sábado en Madrid)
        assert bw.record_moment(FRI_18, created) == DEC_18
