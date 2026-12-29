"""Sensory, kalendarze i urządzenie ucznia."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.vulcan_dom.const import DOMAIN, EVENT_TEXT_LIMIT
from custom_components.vulcan_dom.sensor import MAX_LIST

from . import dane

PIERWSZA_DZIS = "sensor.ala_testowa_pierwsza_lekcja_dzis"
PIERWSZA_JUTRO = "sensor.ala_testowa_pierwsza_lekcja_jutro"
NASTEPNY_DZIEN = "sensor.ala_testowa_pierwsza_lekcja_nastepnego_dnia_nauki"
SPRAWDZIAN = "sensor.ala_testowa_najblizszy_sprawdzian"
SPRAWDZIANY_7 = "sensor.ala_testowa_sprawdziany_w_7_dni"
ZMIANY = "sensor.ala_testowa_zmiany_w_planie_7_dni"
OCENA = "sensor.ala_testowa_ostatnia_ocena"
OCENY = "sensor.ala_testowa_oceny"
FREKWENCJA = "sensor.ala_testowa_do_usprawiedliwienia"
WIADOMOSCI = "sensor.ala_testowa_nieprzeczytane_wiadomosci"
UWAGI = "sensor.ala_testowa_uwagi"
NUMEREK = "sensor.ala_testowa_szczesliwy_numerek"
SYNC = "sensor.ala_testowa_ostatnia_synchronizacja"
KALENDARZ_LEKCJI = "calendar.ala_testowa_plan_lekcji"
KALENDARZ_ZADAN = "calendar.ala_testowa_sprawdziany_i_zadania"


def godzina(stan: str) -> datetime:
    return dt_util.parse_datetime(stan).astimezone(dt_util.DEFAULT_TIME_ZONE)


async def test_pierwsza_lekcja_dzis(hass, setup_entry):
    stan = hass.states.get(PIERWSZA_DZIS)
    assert godzina(stan.state) == datetime(2026, 10, 12, 8, 0, tzinfo=dt_util.DEFAULT_TIME_ZONE)
    assert stan.attributes["przedmiot"] == "Matematyka"
    assert stan.attributes["sala"] == "12"
    assert stan.attributes["lekcja"] == 1
    assert stan.attributes["zmiana"] is False


async def test_pierwsza_lekcja_jutro_i_nastepnego_dnia(hass, setup_entry):
    assert godzina(hass.states.get(PIERWSZA_JUTRO).state).hour == 9
    assert godzina(hass.states.get(NASTEPNY_DZIEN).state).date() == dane.JUTRO


async def test_nastepny_dzien_nauki_przeskakuje_weekend(hass, entry, setup_entry):
    """Gdy jutra nie ma w planie, czujnik 'następnego dnia nauki' bierze kolejny z planem."""
    plan = [l for l in setup_entry.data["mobile/schedule/withchanges/byPupil"]
            if l["DateAt"] != dane.JUTRO.isoformat()]
    setup_entry.data["mobile/schedule/withchanges/byPupil"] = plan
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(PIERWSZA_JUTRO).state == "unknown"
    assert godzina(hass.states.get(NASTEPNY_DZIEN).state).date() == dane.POJUTRZE


async def test_sprawdziany(hass, setup_entry):
    stan = hass.states.get(SPRAWDZIAN)
    assert stan.state == (dane.DZIS + timedelta(days=3)).isoformat()
    assert stan.attributes["przedmiot"] == "Matematyka"
    assert len(stan.attributes["wszystkie"]) == 2
    assert hass.states.get(SPRAWDZIANY_7).state == "1"


async def test_zmiany_w_planie_licza_zastepstwo_i_odwolanie(hass, setup_entry):
    stan = hass.states.get(ZMIANY)
    assert stan.state == "2"
    opisy = stan.attributes["zmiany"]
    assert any("ODWOŁANA" in o for o in opisy)
    assert any("Chemia" in o for o in opisy)


async def test_oceny_wiadomosci_uwagi_numerek(hass, setup_entry):
    ocena = hass.states.get(OCENA)
    assert ocena.state == "5" and ocena.attributes["przedmiot"] == "Biologia"
    assert hass.states.get(WIADOMOSCI).state == "1"
    assert len(hass.states.get(WIADOMOSCI).attributes["ostatnie"]) == 1
    uwagi = hass.states.get(UWAGI)
    assert uwagi.state == "2" and uwagi.attributes["pozytywne"] == 1 and uwagi.attributes["negatywne"] == 1
    assert hass.states.get(NUMEREK).state == "13"


async def test_uwagi_z_trescia_w_atrybutach(hass, setup_entry):
    """Treść uwag widać w encji, także tych sprzed konfiguracji integracji."""
    atr = hass.states.get(UWAGI).attributes
    assert atr["uwagi"] == [
        {"data": (dane.DZIS - timedelta(days=2)).isoformat(), "pozytywna": True,
         "kategoria": "Pomoc koleżeńska", "tresc": "Pomogła młodszym na przerwie",
         "nauczyciel": "Anna Wychowawczyni"},
        {"data": (dane.DZIS - timedelta(days=10)).isoformat(), "pozytywna": False,
         "kategoria": "Spóźnienie", "tresc": "Spóźnienie na pierwszą lekcję",
         "nauczyciel": "Jan Nowakowy"},
    ]
    assert atr["pokazano"] == 2 and atr["wszystkich"] == 2 and atr["lista_przycieta"] is False


def _uwaga(id_: int, dzien, tresc: str = "Treść uwagi") -> dict:
    return {"Id": id_, "ValidAt": dzien.isoformat() if dzien else None, "Positive": False,
            "Category": {"Name": "Zachowanie"}, "Content": tresc,
            "Creator": {"DisplayName": "Jan Nowakowy"}}


async def test_uwagi_najnowsze_pierwsze_bez_daty_na_koncu(hass, entry, setup_entry):
    uwagi = setup_entry.data["mobile/note/byPupil"]
    uwagi.insert(0, _uwaga(43, None, "x" * (EVENT_TEXT_LIMIT + 50)))
    uwagi.append(_uwaga(44, dane.DZIS))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    lista = hass.states.get(UWAGI).attributes["uwagi"]
    assert [u["data"] for u in lista] == [
        dane.DZIS.isoformat(), (dane.DZIS - timedelta(days=2)).isoformat(),
        (dane.DZIS - timedelta(days=10)).isoformat(), None]
    assert len(lista[-1]["tresc"]) == EVENT_TEXT_LIMIT and lista[-1]["tresc"].endswith("…")


async def test_uwagi_lista_przycieta(hass, entry, setup_entry):
    uwagi = setup_entry.data["mobile/note/byPupil"]
    uwagi.extend(_uwaga(100 + i, dane.DZIS - timedelta(days=20 + i)) for i in range(MAX_LIST))
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    stan = hass.states.get(UWAGI)
    assert stan.state == str(MAX_LIST + 2)
    assert len(stan.attributes["uwagi"]) == MAX_LIST
    assert stan.attributes["pokazano"] == MAX_LIST
    assert stan.attributes["wszystkich"] == MAX_LIST + 2
    assert stan.attributes["lista_przycieta"] is True
    assert stan.attributes["pozytywne"] == 1 and stan.attributes["negatywne"] == MAX_LIST + 1


async def test_sensor_synchronizacji_zyje_mimo_bledu(hass, entry, setup_entry):
    setup_entry.fail["mobile/register/hebe"] = (502, 0)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    stan = hass.states.get(SYNC)
    assert stan.state not in ("unavailable", "unknown")
    assert stan.attributes["ok"] is False and stan.attributes["blad"]


async def test_kalendarz_lekcji_pokazuje_zastepstwo_i_odwolanie(hass, setup_entry):
    start = dt_util.start_of_local_day(dane.DZIS)
    wydarzenia = await hass.services.async_call(
        "calendar", "get_events",
        {"entity_id": KALENDARZ_LEKCJI, "start_date_time": start,
         "end_date_time": start + timedelta(days=1)},
        blocking=True, return_response=True,
    )
    lekcje = wydarzenia[KALENDARZ_LEKCJI]["events"]
    assert [e["summary"] for e in lekcje] == [
        "1 Matematyka", "Zmiana: 2 Chemia", "ODWOŁANA: 3 Historia",
    ]
    assert lekcje[1]["location"] == "21"
    assert "Piotr Zastępczy" in lekcje[1]["description"]


async def test_kalendarz_lekcji_pomija_odwolane_w_biezacym_wydarzeniu(hass, setup_entry):
    stan = hass.states.get(KALENDARZ_LEKCJI)
    assert stan.attributes["message"] == "1 Matematyka"


async def test_kalendarz_zadan(hass, setup_entry):
    start = dt_util.start_of_local_day(dane.DZIS)
    wydarzenia = await hass.services.async_call(
        "calendar", "get_events",
        {"entity_id": KALENDARZ_ZADAN, "start_date_time": start,
         "end_date_time": start + timedelta(days=10)},
        blocking=True, return_response=True,
    )
    tematy = [e["summary"] for e in wydarzenia[KALENDARZ_ZADAN]["events"]]
    assert "Sprawdzian: Matematyka" in tematy
    assert "Zadanie: Polski" in tematy


async def test_jedno_urzadzenie_na_ucznia(hass, entry, setup_entry):
    devices = dr.async_get(hass)
    device = devices.async_get_device(identifiers={(DOMAIN, str(dane.PUPIL_ID))})
    assert device is not None and device.name == "Ala Testowa"
    assert device.model == "klasa 5a"
    entities = er.async_get(hass)
    nasze = er.async_entries_for_device(entities, device.id, include_disabled_entities=True)
    assert len(nasze) == 15  # 13 sensorów + 2 kalendarze
    assert all(e.config_entry_id == entry.entry_id for e in nasze)


async def test_sensor_ocen_srednie_i_podzial_na_przedmioty(hass, setup_entry):
    stan = hass.states.get(OCENY)
    assert stan.state == "4.41"
    assert stan.attributes["liczba_ocen"] == 5
    assert stan.attributes["bez_wartosci"] == 1
    assert stan.attributes["wartosc_z_serwera"] == 1

    przedmioty = {p["przedmiot"]: p for p in stan.attributes["przedmioty"]}
    assert set(przedmioty) == {"Biologia", "Matematyka"}
    assert przedmioty["Matematyka"]["srednia"] == 4.6
    assert przedmioty["Biologia"]["srednia"] == 3.95
    assert przedmioty["Matematyka"]["liczba"] == 3

    oceny = przedmioty["Matematyka"]["oceny"]
    assert [o["ocena"] for o in oceny] == ["np", "4", "5+"]
    assert [o["waga"] for o in oceny] == [0.0, 3.0, 2.0]
    assert oceny[0]["wartosc"] is None and oceny[2]["wartosc"] == 5.5


async def test_sensor_frekwencji_pokazuje_co_do_usprawiedliwienia(hass, setup_entry):
    stan = hass.states.get(FREKWENCJA)
    assert stan.state == "4"  # 3 nieobecności nieusprawiedliwione + 1 spóźnienie
    assert stan.attributes["nieobecnosci"] == 3
    assert stan.attributes["spoznienia"] == 1
    assert stan.attributes["frekwencja_procent"] == 33.3

    lista = stan.attributes["do_usprawiedliwienia"]
    assert [w["przedmiot"] for w in lista] == ["Chemia", "Biologia", "Matematyka", "Biologia"]

    # słownik typów tej szkoły — do sprawdzenia, czy mapowanie flag trafia w realne dane
    assert "Obecność" in stan.attributes["rodzaje"]
    assert "Nieobecność usprawiedliwiona" in stan.attributes["rodzaje"]


async def test_sensor_frekwencji_mowi_ile_pozycji_pokazuje(hass, setup_entry):
    """Konsument musi odróżnić „tyle jest" od „tyle zmieściło się w atrybucie”.

    Bez tych liczb panel pokazuje 10 pozycji i bierze je za całość — dzień
    z ośmioma lekcjami wygląda wtedy na trzy.
    """
    stan = hass.states.get(FREKWENCJA)
    assert stan.attributes["wszystkich"] == int(stan.state)
    assert stan.attributes["pokazano"] == len(stan.attributes["do_usprawiedliwienia"])
    assert stan.attributes["lista_przycieta"] is False


async def test_sensor_frekwencji_pokazuje_wnioski_w_toku(hass, setup_entry):
    """Wniosek wysłany, a nierozpatrzony ma być widoczny, nie tylko policzony."""
    stan = hass.states.get(FREKWENCJA)
    assert "wnioski" in stan.attributes
    assert stan.attributes["wnioski_w_toku"] == len(stan.attributes["wnioski"])
    # wniosek w toku nie liczy się jako do usprawiedliwienia
    czeka = {(w["data"], w["lekcja"]) for w in stan.attributes["do_usprawiedliwienia"]}
    assert czeka.isdisjoint({(w["data"], w["lekcja"]) for w in stan.attributes["wnioski"]})


KOLO = {
    "Id": 1, "DateAt": dane.JUTRO.isoformat(),  # Id jak u zwykłej lekcji — nie mogą się skleić
    "SchedulePupilDescription": "Koło testowe", "Teacher": {"DisplayName": "Jan Testowy"},
    "TimeSlot": {"Start": "07:10", "End": "07:55", "Position": -1}, "Substitution": None,
}
WOLNE = [
    {"Id": -1, "Name": "Święto testowe", "From": dane.POJUTRZE.isoformat(), "To": dane.POJUTRZE.isoformat()},
    {"Id": 2, "Name": "Dzień wolny", "From": (dane.POJUTRZE + timedelta(days=1)).isoformat(),
     "To": (dane.POJUTRZE + timedelta(days=2)).isoformat()},
]
PLAN = "calendar.ala_testowa_plan_lekcji"


async def wydarzenia(hass, od, do) -> list[dict]:
    out = await hass.services.async_call(
        "calendar", "get_events",
        {"entity_id": PLAN, "start_date_time": f"{od.isoformat()} 00:00:00", "end_date_time": f"{do.isoformat()} 00:00:00"},
        blocking=True, return_response=True,
    )
    return out[PLAN]["events"]


async def test_plan_zawiera_dodatkowe_i_cale_dni_wolne(hass, entry, setup_entry):
    setup_entry.data["mobile/schedule/extra/withchanges/byPupil"] = [KOLO]
    setup_entry.data["mobile/school/vacation"] = WOLNE
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    events = await wydarzenia(hass, dane.JUTRO, dane.JUTRO + timedelta(days=10))
    extra = next(e for e in events if e["summary"] == "DODATKOWE: Koło testowe")
    assert extra["start"].startswith(f"{dane.JUTRO.isoformat()}T07:10")
    free = [e for e in events if e["summary"] in ("Święto testowe", "Dzień wolny")]
    assert [e["start"] for e in free] == [(dane.POJUTRZE + timedelta(days=i)).isoformat() for i in range(3)]
    call = setup_entry.path_calls("mobile/school/vacation")[-1]
    assert call["params"]["constituentId"] == str(dane.CONSTITUENT_ID)


async def test_dzien_wolny_nie_trzyma_kalendarza_w_stanie_on(hass, entry, setup_entry):
    setup_entry.data["mobile/school/vacation"] = [
        {"Id": 3, "Name": "Ferie", "From": dane.DZIS.isoformat(), "To": dane.POJUTRZE.isoformat()}]
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    stan = hass.states.get(PLAN)  # 06:30, pierwsza lekcja o 08:00
    assert stan.state == "off" and "Matematyka" in stan.attributes["message"]


async def test_dodatkowe_przesuwaja_pierwsza_lekcje_tylko_po_wlaczeniu(hass, entry, setup_entry):
    setup_entry.data["mobile/schedule/extra/withchanges/byPupil"] = [KOLO]
    await entry.runtime_data.async_refresh()
    assert entry.runtime_data.data[dane.PUPIL_ID].first_lesson(dane.JUTRO).subject == "Polski"
    hass.config_entries.async_update_entry(entry, options={"extra_first": True})
    await hass.async_block_till_done()
    assert entry.runtime_data.data[dane.PUPIL_ID].first_lesson(dane.JUTRO).subject == "Koło testowe"


async def test_blad_dodatkow_nie_psuje_planu_i_zostawia_poprzednie(hass, entry, setup_entry, caplog):
    """Szkoła może nie wystawiać tych zasobów — reszta dziennika ma działać dalej."""
    setup_entry.data["mobile/schedule/extra/withchanges/byPupil"] = [KOLO]
    setup_entry.data["mobile/school/vacation"] = WOLNE
    coord = entry.runtime_data
    await coord.async_refresh()
    before = coord.data[dane.PUPIL_ID]
    setup_entry.fail["mobile/schedule/extra/withchanges/byPupil"] = (200, 200)
    setup_entry.fail["mobile/school/vacation"] = (503, 0)
    await coord.async_refresh()
    await coord.async_refresh()
    await hass.async_block_till_done()
    po = coord.data[dane.PUPIL_ID]
    assert coord.last_update_success
    assert po.lessons == before.lessons and po.free_days == before.free_days
    ostrzezenia = [r for r in caplog.records if r.levelname == "WARNING" and "Nie udało się pobrać" in r.getMessage()]
    assert len(ostrzezenia) == 2  # po jednym na źródło, nie co odświeżenie


async def test_tresc_uwag_nie_trafia_do_recordera(hass, setup_entry):
    info = hass.states.get(UWAGI).state_info
    assert "uwagi" in info["unrecorded_attributes"]
    # atrybut o tej samej nazwie w innych sensorach zapisuje się jak dotąd
    assert "uwagi" not in hass.states.get("sensor.ala_testowa_pierwsza_lekcja_dzis").state_info["unrecorded_attributes"]
