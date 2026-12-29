"""Sensory ucznia: pierwsza lekcja, sprawdziany, oceny, wiadomości, zastępstwa, numerek."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import model as m
from .coordinator import _short
from .entity import VulcanEntity

MAX_LIST = 10
# ile ocen z przedmiotu trafia do atrybutów — atrybuty encji lądują w bazie
# recordera przy każdej zmianie stanu, więc nie wpuszczamy tam całego dziennika
MAX_GRADES = 30
# Frekwencja: dzień nauki ma do 9 lekcji, więc dziesięć pozycji urywa się w środku
# drugiego dnia. Trzydzieści mieści kilka dni wstecz, a to wciąż ułamek tego, co
# trzymają atrybuty ocen. Pełne listy bez limitu daje usługa `vulcan_dom.attendance`.
MAX_ATTENDANCE = 30


def _today():
    return dt_util.now().date()


def _lesson_attrs(lesson: m.Lesson | None) -> dict[str, Any]:
    if not lesson:
        return {}
    return {"przedmiot": lesson.subject, "sala": lesson.room, "nauczyciel": lesson.teacher,
            "lekcja": lesson.position, "zmiana": lesson.changed, "uwagi": lesson.change_note}


def _first_today(p: m.PupilData):
    return p.first_lesson(_today())


def _first_tomorrow(p: m.PupilData):
    return p.first_lesson(_today() + timedelta(days=1))


def _first_next_day(p: m.PupilData):
    day = p.next_school_day(_today())
    return p.first_lesson(day) if day else None


def _next_exam(p: m.PupilData):
    exams = p.upcoming_exams(_today())
    return exams[0] if exams else None


def _changes(p: m.PupilData) -> list[m.Lesson]:
    return p.changes_between(_today(), _today() + timedelta(days=7))


def _change_text(l: m.Lesson) -> str:
    co = f"lekcja {l.position}" if l.position or not l.additional else "zajęcia dodatkowe"
    stan = "ODWOŁANA " if l.cancelled else ("PRZENIESIONA " if l.moved else "")
    skad = ""
    if l.moved:
        skad = f" (z {'' if l.previous_day == l.day else l.previous_day.isoformat() + ' '}{l.previous_start.strftime('%H:%M')})"
    return f"{l.day.isoformat()} {co}: {stan}{l.subject}{skad}" + (f" ({l.teacher})" if l.teacher else "")


def _att_entry(a: m.Attendance) -> dict[str, Any]:
    return {"data": a.day.isoformat(), "lekcja": a.position, "przedmiot": a.subject,
            "rodzaj": a.kind, "spoznienie": a.late}


def _attendance_attrs(p: m.PupilData) -> dict[str, Any]:
    czeka = p.to_justify()
    wnioski = p.pending_justifications()
    return {
        "do_usprawiedliwienia": [_att_entry(a) for a in czeka[:MAX_ATTENDANCE]],
        # Listy w atrybutach są przycięte, bo atrybuty encji trafiają do bazy
        # recordera przy każdej zmianie stanu. Bez tych dwóch liczb konsument
        # widzi 10 pozycji i bierze je za całość — wtedy dzień z ósmą lekcją
        # pokazuje trzy. Pełne listy daje usługa `vulcan_dom.attendance`.
        "pokazano": min(len(czeka), MAX_ATTENDANCE),
        "wszystkich": len(czeka),
        "lista_przycieta": len(czeka) > MAX_ATTENDANCE,
        # wnioski wysłane i nierozpatrzone nie są już „do usprawiedliwienia", ale
        # muszą być widoczne — inaczej znikają aż do decyzji wychowawcy
        "wnioski_w_toku": len(wnioski),
        "wnioski": [_att_entry(a) for a in wnioski[:MAX_ATTENDANCE]],
        "spoznienia": sum(1 for a in czeka if a.late),
        "nieobecnosci": sum(1 for a in czeka if a.absent),
        "frekwencja_procent": p.attendance_ratio(),
        "lekcji_w_oknie": len(p.attendance),
        # słownik typów obecności tej szkoły — same nazwy kategorii, bez treści dziennika.
        # Pozwala sprawdzić, czy defensywne mapowanie flag trafia w realne dane.
        "rodzaje": sorted({a.kind for a in p.attendance if a.kind}),
    }


def _note_entry(n: m.Note) -> dict[str, Any]:
    return {"data": n.day.isoformat() if n.day else None, "pozytywna": n.positive,
            "kategoria": n.category, "tresc": _short(n.content), "nauczyciel": n.teacher}


def _notes_attrs(p: m.PupilData) -> dict[str, Any]:
    # Najnowsze pierwsze, uwagi bez daty na końcu. Treść przycinamy jak w zdarzeniach,
    # a listę do MAX_LIST. Do recordera nie trafia wcale (patrz VulcanNotesSensor).
    # Zdarzenie `new_note` widzi tylko uwagi wpisane po konfiguracji; atrybut pokazuje też starsze.
    notes = sorted(p.notes, key=lambda n: (n.day is not None, n.day or date.min), reverse=True)
    return {
        "pozytywne": sum(1 for n in p.notes if n.positive),
        "negatywne": sum(1 for n in p.notes if not n.positive),
        "uwagi": [_note_entry(n) for n in notes[:MAX_LIST]],
        "pokazano": min(len(notes), MAX_LIST),
        "wszystkich": len(notes),
        "lista_przycieta": len(notes) > MAX_LIST,
    }


def _grade_entry(g: m.Grade) -> dict[str, Any]:
    return {
        "ocena": g.value,
        "wartosc": g.numeric,
        "waga": g.weight,
        "kolumna": g.column,
        "data": g.created.date().isoformat() if g.created else None,
    }


def _grades_attrs(p: m.PupilData) -> dict[str, Any]:
    przedmioty = [
        {
            "przedmiot": subject,
            "srednia": m.weighted_average(grades),
            "skala": m.grade_scale(grades),
            "liczba": len(grades),
            "oceny": [_grade_entry(g) for g in grades[-MAX_GRADES:]],
        }
        for subject, grades in p.grades_by_subject().items()
    ]
    return {
        "skala": p.main_scale(),
        "srednie": p.averages(),
        "liczba_ocen": len(p.grades),
        "bez_wartosci": sum(1 for g in p.grades if g.numeric is None),
        "wartosc_z_serwera": sum(1 for g in p.grades if g.numeric_from_api),
        "przedmioty": przedmioty,
    }


@dataclass(frozen=True, kw_only=True)
class VulcanSensorDescription(SensorEntityDescription):
    value: Callable[[m.PupilData], Any]
    attrs: Callable[[m.PupilData], dict[str, Any]] = lambda p: {}
    # dodatkowy warunek dostępności (koordynator, Pupil.Id) — np. skrzynka bez usługi rozszerzonej
    available_fn: Callable[[Any, int], bool] = lambda coord, pid: True


SENSORS: tuple[VulcanSensorDescription, ...] = (
    VulcanSensorDescription(
        key="first_lesson_today", device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda p: (l.start if (l := _first_today(p)) else None),
        attrs=lambda p: _lesson_attrs(_first_today(p)),
    ),
    VulcanSensorDescription(
        key="first_lesson_tomorrow", device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda p: (l.start if (l := _first_tomorrow(p)) else None),
        attrs=lambda p: _lesson_attrs(_first_tomorrow(p)),
    ),
    VulcanSensorDescription(
        key="first_lesson_next_day", device_class=SensorDeviceClass.TIMESTAMP,
        value=lambda p: (l.start if (l := _first_next_day(p)) else None),
        attrs=lambda p: _lesson_attrs(_first_next_day(p)),
    ),
    VulcanSensorDescription(
        key="next_exam", device_class=SensorDeviceClass.DATE,
        value=lambda p: (e.day if (e := _next_exam(p)) else None),
        attrs=lambda p: {
            "przedmiot": e.subject, "rodzaj": e.kind, "opis": e.content[:200],
            "wszystkie": [f"{x.day.isoformat()} {x.subject} ({x.kind})" for x in p.upcoming_exams(_today())[:MAX_LIST]],
        } if (e := _next_exam(p)) else {},
    ),
    VulcanSensorDescription(
        key="exams_7_days", native_unit_of_measurement="szt.",
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda p: sum(1 for e in p.upcoming_exams(_today()) if e.day <= _today() + timedelta(days=7)),
    ),
    VulcanSensorDescription(
        key="schedule_changes", native_unit_of_measurement="szt.",
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda p: len(_changes(p)),
        attrs=lambda p: {"zmiany": [
            _change_text(l) for l in _changes(p)[:MAX_LIST]
        ]},
    ),
    VulcanSensorDescription(
        key="last_grade",
        value=lambda p: (g.value if (g := p.latest_grade()) else None),
        attrs=lambda p: {"przedmiot": g.subject, "kolumna": g.column, "waga": g.weight,
                         "data": g.created.isoformat() if g.created else None} if (g := p.latest_grade()) else {},
    ),
    VulcanSensorDescription(
        key="grades", state_class=SensorStateClass.MEASUREMENT,
        value=lambda p: p.average(),
        attrs=_grades_attrs,
    ),
    VulcanSensorDescription(
        key="attendance_to_justify", native_unit_of_measurement="szt.",
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda p: len(p.to_justify()),
        attrs=_attendance_attrs,
    ),
    VulcanSensorDescription(
        key="unread_messages", native_unit_of_measurement="szt.",
        state_class=SensorStateClass.MEASUREMENT,
        available_fn=lambda coord, pid: pid not in coord.messages_blocked,
        value=lambda p: p.unread_messages,
        attrs=lambda p: {"ostatnie": [
            f"{x.sent.strftime('%d.%m %H:%M') if x.sent else ''} {x.sender}: {x.subject}"
            for x in sorted((y for y in p.messages if not y.read), key=lambda y: y.sent or dt_util.utc_from_timestamp(0), reverse=True)[:MAX_LIST]
        ]},
    ),
    VulcanSensorDescription(
        key="notes", native_unit_of_measurement="szt.",
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda p: len(p.notes),
        attrs=_notes_attrs,
    ),
    VulcanSensorDescription(
        key="lucky_number",
        value=lambda p: p.lucky_number,
    ),
)


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddConfigEntryEntitiesCallback) -> None:
    coord = entry.runtime_data
    entities: list[SensorEntity] = []
    for pupil_id in coord.data:
        entities += [
            (VulcanNotesSensor if d.key == "notes" else VulcanSensor)(coord, pupil_id, d) for d in SENSORS
        ]
        entities.append(VulcanLastSync(coord, pupil_id))
    async_add_entities(entities)


class VulcanSensor(VulcanEntity, SensorEntity):
    entity_description: VulcanSensorDescription

    def __init__(self, coordinator, pupil_id: int, description: VulcanSensorDescription) -> None:
        super().__init__(coordinator, pupil_id, description.key)
        self.entity_description = description

    @property
    def available(self) -> bool:
        return super().available and self.entity_description.available_fn(self.coordinator, self.pupil_id)

    @property
    def native_value(self):
        return self.entity_description.value(self.pupil) if self.pupil else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.entity_description.attrs(self.pupil) if self.pupil else {}


class VulcanNotesSensor(VulcanSensor):
    """Uwagi: treść widać w encji, ale nie odkłada się w bazie historii."""

    _unrecorded_attributes = frozenset({"uwagi"})


class VulcanLastSync(VulcanEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, pupil_id: int) -> None:
        super().__init__(coordinator, pupil_id, "last_sync")

    @property
    def available(self) -> bool:
        return True

    @property
    def native_value(self):
        return self.coordinator.last_sync

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        # last_exception trzyma ostatni wyjątek także po udanym odświeżeniu, więc bez
        # tego warunku sensor straszyłby błędem sprzed godzin, gdy wszystko już działa
        ok = self.coordinator.last_update_success
        err = None if ok else self.coordinator.last_exception
        return {
            "ok": ok,
            "blad": str(err) if err else None,
            # sensor wiadomości jest wtedy `unavailable` i nie ma atrybutów — powód tu
            "skrzynka_blad": self.coordinator.messages_blocked.get(self.pupil_id),
        }
