"""Konto z uczniami w kilku jednostkach (osobne tenanty eduVULCAN)."""

from __future__ import annotations

import json

import pytest
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.vulcan_dom.const import CONF_AP_JSON, CONF_CREDENTIAL, CONF_MULTI_UNIT, CONF_TENANT, DOMAIN

from . import dane
from .test_config_flow import start

MUZYCZNA = {
    **dane.ACCOUNT,
    "Unit": {**dane.ACCOUNT["Unit"], "Name": "Szkoła Muzyczna"},
    "ConstituentUnit": {"Id": 88, "Name": "Szkoła Muzyczna"},
}


def wklejka() -> str:
    ap = dane.ap_payload()
    ap["Tokens"] += dane.ap_payload("muzyczna")["Tokens"]
    return json.dumps(ap)


async def dodaj(hass, tenant: str):
    flow = await start(hass)
    wybor = await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_AP_JSON: wklejka()})
    assert wybor["type"] is FlowResultType.FORM and wybor["step_id"] == "unit"
    done = await hass.config_entries.flow.async_configure(wybor["flow_id"], {CONF_TENANT: tenant})
    await hass.async_block_till_done()
    return done


async def test_ten_sam_uczen_w_dwoch_szkolach(hass, api_patch):
    """Nawet przy tym samym Pupil.Id w obu bazach powstają dwa komplety encji."""
    pierwszy = await dodaj(hass, dane.TENANT)
    api_patch.data["mobile/register/hebe"] = [MUZYCZNA]
    drugi = await dodaj(hass, "muzyczna")
    assert pierwszy["type"] is drugi["type"] is FlowResultType.CREATE_ENTRY
    assert drugi["title"] == "eduVULCAN – Ala Testowa (Szkoła Muzyczna)"
    assert drugi["data"][CONF_TENANT] == "muzyczna"
    assert CONF_AP_JSON not in drugi["data"]

    dev_reg, ent_reg = dr.async_get(hass), er.async_get(hass)
    for wynik, nazwa in ((pierwszy, "Ala Testowa – Szkoła Testowa nr 1"), (drugi, "Ala Testowa – Szkoła Muzyczna")):
        eid = wynik["result"].entry_id
        assert [d.name for d in dr.async_entries_for_config_entry(dev_reg, eid)] == [nazwa]
        assert len(er.async_entries_for_config_entry(ent_reg, eid)) == 15
    assert hass.states.get("sensor.ala_testowa_szkola_muzyczna_oceny") is not None

    async def plan(uczen):
        return await hass.services.async_call(
            DOMAIN, "schedule", {"date": dane.DZIS.isoformat(), "pupil": uczen}, blocking=True, return_response=True)

    with pytest.raises(ServiceValidationError):  # niejednoznaczne: nie zgadujemy szkoły
        await plan("Ala Testowa")
    assert (await plan("Ala Testowa – Szkoła Muzyczna"))["lekcji"] == 3


async def test_rejestrowana_jest_tylko_wybrana_szkola(hass, api_patch):
    await dodaj(hass, "muzyczna")
    koperty = api_patch.bodies("mobile/register/jwt")
    assert len(koperty) == 1 and len(koperty[0]["Tokens"]) == 1


async def test_odmowa_po_wyborze_prosi_o_swieze_dane(hass, api_patch):
    api_patch.fail["mobile/register/jwt"] = (200, 204)
    done = await dodaj(hass, dane.TENANT)
    assert done["step_id"] == "user" and done["errors"] == {"base": "rejected"}


async def test_reauth_sam_wybiera_szkole_wpisu(hass, api_patch):
    entry = (await dodaj(hass, dane.TENANT))["result"]
    entry.async_start_reauth(hass)
    await hass.async_block_till_done()
    flow = hass.config_entries.flow.async_progress()[0]
    done = await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_AP_JSON: wklejka()})
    await hass.async_block_till_done()
    assert done["reason"] == "reauth_successful"
    assert entry.data[CONF_TENANT] == dane.TENANT and entry.data[CONF_MULTI_UNIT] is True
    assert entry.data[CONF_CREDENTIAL]


async def test_reauth_danymi_bez_szkoly_wpisu_odrzucony(hass, entry, setup_entry):
    flow = await entry.start_reauth_flow(hass)
    done = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_AP_JSON: json.dumps(dane.ap_payload("inna"))})
    assert done["reason"] == "wrong_account"


async def test_dwie_szkoly_w_jednej_jednostce(hass, entry, api_patch):
    """Wspólny tenant: jeden wpis, dwa urządzenia rozróżnione nazwą szkoły."""
    api_patch.data["mobile/register/hebe"] = [
        dane.ACCOUNT, {**MUZYCZNA, "Pupil": {**dane.ACCOUNT["Pupil"], "Id": 202}}]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    nazwy = {d.name for d in dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)}
    assert nazwy == {"Ala Testowa – Szkoła Testowa nr 1", "Ala Testowa – Szkoła Muzyczna"}
