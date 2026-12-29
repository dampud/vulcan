"""Lekcje przeniesione na inny termin (`Change.Type == 3`)."""

from __future__ import annotations

from datetime import timedelta

from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.vulcan_dom import model as m
from custom_components.vulcan_dom.calendar import _lesson_events
from custom_components.vulcan_dom.const import DOMAIN, EVENT

from . import dane

PLAN = "mobile/schedule/withchanges/byPupil"


def przeniesiona(na_dzien, pozycja=6, od="12:45:00", do="13:30:00", **sub) -> dict:
    """Matematyka z dziś, lekcja 1 (08:00), przeniesiona gdzie indziej."""
    return {**dane.SCHEDULE[0], "Change": {"Id": 9, "Type": 3}, "Substitution": {
        "Id": 60, "ChangeDateAt": na_dzien.isoformat(), "TimeSlot": dane.slot(pozycja, od, do),
        "Subject": None, "TeacherPrimary": None, "Room": None, "ClassAbsence": False, **sub,
    }}


def test_przeniesiona_ma_oba_terminy_i_nie_jest_odwolana():
    l = m.parse_lesson(przeniesiona(dane.DZIS))
    assert l.moved and l.changed and not l.cancelled
    assert (l.position, l.start.hour, l.previous_position, l.previous_start.hour) == (6, 12, 1, 8)
    assert l.subject == "Matematyka" and l.teacher == "Jan Nowakowy"


def test_typ_3_bez_zmiany_terminu_to_zwykla_zmiana():
    l = m.parse_lesson(przeniesiona(dane.DZIS, 1, "08:00:00", "08:45:00", Subject={"Name": "Chemia"}))
    assert l.changed and not l.moved
    assert [e.summary for e in _lesson_events(l)] == ["Zmiana: 1 Chemia"]


def test_kalendarz_pokazuje_stary_i_nowy_termin():
    stare, nowe = _lesson_events(m.parse_lesson(przeniesiona(dane.JUTRO)))
    assert stare.summary == "ODWOŁANA: 1 Matematyka" and stare.start.date() == dane.DZIS
    assert "13.10 12:45" in stare.description
    assert nowe.summary == "Przeniesienie: 6 Matematyka" and nowe.start.date() == dane.JUTRO
    assert stare.uid != nowe.uid


def test_klucz_zmiany_zwyklego_zastepstwa_jak_w_0_6_4():
    """Inny klucz = po aktualizacji wszystkie znane zmiany ogłoszone drugi raz."""
    l = m.parse_lesson(dane.SCHEDULE[1])
    assert m.lesson_change_key(l) == f"L2-{dane.DZIS.isoformat()}|False|Chemia|Piotr Zastępczy|21"


async def odswiez(hass, entry):
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


async def test_przeniesienie_wysyla_jedno_zdarzenie(hass, entry, setup_entry):
    zdarzenia = async_capture_events(hass, EVENT)
    setup_entry.data[PLAN][0] = przeniesiona(dane.DZIS)
    await odswiez(hass, entry)
    await odswiez(hass, entry)
    assert len(zdarzenia) == 1
    d = zdarzenia[0].data
    assert d["type"] == "schedule_change" and d["moved"] and not d["cancelled"]
    assert "T08:00" in d["previous_start"] and "T12:45" in d["start"]
    zmiany = hass.states.get("sensor.ala_testowa_zmiany_w_planie_7_dni").attributes["zmiany"]
    assert f"{dane.DZIS.isoformat()} lekcja 6: PRZENIESIONA Matematyka (z 08:00) (Jan Nowakowy)" in zmiany


async def plan_dnia(hass, dzien):
    return await hass.services.async_call(
        DOMAIN, "schedule", {"date": dzien.isoformat()}, blocking=True, return_response=True)


async def test_usluga_nie_podaje_lekcji_z_innego_dnia(hass, entry, setup_entry):
    """Po numerze lekcji wybiera się nauczyciela, do którego idzie wiadomość."""
    setup_entry.data[PLAN][0] = przeniesiona(dane.JUTRO)
    await odswiez(hass, entry)
    dzis = await plan_dnia(hass, dane.DZIS)
    assert "Matematyka" not in [l["przedmiot"] for l in dzis["lekcje"]]
    assert [(l["przedmiot"], l["nowy_dzien"]) for l in dzis["przeniesione_na_inny_dzien"]] == [
        ("Matematyka", dane.JUTRO.isoformat())]
    # serwer filtruje po dacie pierwotnej, więc odpowiedź na „jutro” tej lekcji nie zawiera
    jutro = await plan_dnia(hass, dane.JUTRO)
    assert [l["przedmiot"] for l in jutro["lekcje"]] == ["Polski", "Matematyka"]
    assert jutro["lekcje"][1]["pierwotny_dzien"] == dane.DZIS.isoformat()


async def test_usluga_podaje_zajecia_dodatkowe_osobno(hass, entry, setup_entry):
    setup_entry.data["mobile/schedule/extra/withchanges/byPupil"] = [{
        "Id": 5, "DateAt": dane.JUTRO.isoformat(), "ScheduleDescription": "Koło",
        "TimeSlot": {"Start": "14:00", "End": "14:45", "Position": -1}}]
    out = await plan_dnia(hass, dane.JUTRO)
    assert [l["przedmiot"] for l in out["lekcje"]] == ["Polski"]
    assert all(isinstance(l["lekcja"], int) for l in out["lekcje"])
    assert [(l["przedmiot"], l["lekcja"], l["od"]) for l in out["dodatkowe"]] == [("Koło", None, "14:00")]
    assert any(l.additional for l in entry.runtime_data.data[dane.PUPIL_ID].lessons)


def test_zajecia_dodatkowe_przeniesione_bez_numeru_minus_jeden():
    from custom_components.vulcan_dom.vulcan_client.api import _normalize_extra

    l = m.parse_lesson(_normalize_extra({
        "Id": 5, "DateAt": dane.DZIS.isoformat(), "ScheduleDescription": "Koło",
        "TimeSlot": {"Start": "14:00", "End": "14:45", "Position": -1},
        "Substitution": {"DateAt": (dane.DZIS + timedelta(days=2)).isoformat(), "TimeStart": "15:00", "TimeEnd": "15:45"},
    }))
    assert l.moved and l.additional and l.position is None and l.previous_position is None
    assert [e.summary for e in _lesson_events(l)] == ["ODWOŁANA: Koło", "DODATKOWE: Przeniesienie: Koło"]
