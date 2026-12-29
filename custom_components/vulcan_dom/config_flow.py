"""Kreator: rejestracja HA jako urządzenia eduVULCAN z danych eduvulcan.pl/api/ap."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)

from .const import (
    CONF_AP_JSON,
    CONF_CREDENTIAL,
    CONF_EXTRA_FIRST,
    CONF_MULTI_UNIT,
    CONF_QUIET_END,
    CONF_QUIET_START,
    CONF_SCAN_INTERVAL,
    CONF_TENANT,
    CONF_WRITE_LIMIT,
    DEFAULT_EXTRA_FIRST,
    DEFAULT_QUIET_END,
    DEFAULT_QUIET_START,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_WRITE_LIMIT,
    DOMAIN,
)
from .coordinator import pupil_name, unit_name
from .vulcan_client import ApiError, Credential, TransportError, VulcanApi
from .vulcan_client.auth import ApDataError, jwt_payload, parse_ap

_LOGGER = logging.getLogger(__name__)

AP_SCHEMA = vol.Schema({vol.Required(CONF_AP_JSON): TextSelector(TextSelectorConfig(multiline=True))})


def _unit_label(tenant: str, tokens: list[str]) -> str:
    names = dict.fromkeys(filter(None, (jwt_payload(t).get("name") for t in tokens)))
    return f"{tenant} ({', '.join(names)})" if names else tenant


class VulcanConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._units: dict[str, list[str]] = {}  # jednostka -> tokeny; tylko na czas kreatora

    def _parse(self, raw: str) -> dict[str, str]:
        """Czyta wklejone dane; zwraca błędy formularza."""
        try:
            self._units = parse_ap(raw)
        except ApDataError as err:
            _LOGGER.debug("niepoprawne dane /api/ap: %s", err)
            return {"base": "invalid_ap"}
        return {}

    async def _register(self, tenant: str) -> tuple[dict[str, Any] | None, dict[str, str]]:
        """Zwraca (dane wpisu, błędy). Dane z /api/ap nie są nigdzie zapisywane."""
        credential: Credential = await self.hass.async_add_executor_job(Credential.create)
        api = VulcanApi(credential, async_get_clientsession(self.hass))
        try:
            await api.register_jwt(self._units[tenant], tenant)
            accounts = await api.accounts()
        except ApiError as err:
            _LOGGER.warning("rejestracja odrzucona: %s", err)
            return None, {"base": "rejected"}
        except TransportError as err:
            _LOGGER.warning("brak połączenia z eduVULCAN: %s", err)
            return None, {"base": "cannot_connect"}
        if not accounts:
            return None, {"base": "no_pupils"}
        names = list(dict.fromkeys(pupil_name(a) for a in accounts))
        data = {CONF_TENANT: tenant, CONF_CREDENTIAL: credential.to_dict()}
        title = "eduVULCAN – " + ", ".join(names)
        if len(self._units) > 1:
            data[CONF_MULTI_UNIT] = True
            title += f" ({', '.join(dict.fromkeys(filter(None, map(unit_name, accounts)))) or tenant})"
        login_ids = sorted(str(a["Pupil"]["LoginId"]) for a in accounts)
        return {
            "unique_id": f"{tenant}-{'-'.join(login_ids)}",
            "title": title,
            "data": data,
        }, {}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = self._parse(user_input[CONF_AP_JSON])
            if not errors and len(self._units) > 1:
                return await self.async_step_unit()
            if not errors:
                return await self._create(next(iter(self._units)))
        return self.async_show_form(step_id="user", data_schema=AP_SCHEMA, errors=errors)

    async def async_step_unit(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Konto z uczniami w kilku jednostkach: każda jednostka to osobny wpis i osobny klucz."""
        if user_input is not None:
            return await self._create(user_input[CONF_TENANT])
        options = [SelectOptionDict(value=t, label=_unit_label(t, tokens)) for t, tokens in self._units.items()]
        return self.async_show_form(step_id="unit", data_schema=vol.Schema({
            vol.Required(CONF_TENANT): SelectSelector(
                SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
            ),
        }))

    async def _create(self, tenant: str) -> ConfigFlowResult:
        result, errors = await self._register(tenant)
        if not result:
            # tokeny są jednorazowe i krótko ważne — po błędzie potrzebna świeża wklejka
            return self.async_show_form(step_id="user", data_schema=AP_SCHEMA, errors=errors)
        await self.async_set_unique_id(result["unique_id"])
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=result["title"], data=result["data"])

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            entry = self._get_reauth_entry()
            errors = self._parse(user_input[CONF_AP_JSON])
            if not errors:
                if entry.data[CONF_TENANT] not in self._units:
                    return self.async_abort(reason="wrong_account")
                result, errors = await self._register(entry.data[CONF_TENANT])
                if result:
                    await self.async_set_unique_id(result["unique_id"])
                    self._abort_if_unique_id_mismatch(reason="wrong_account")
                    # wymieniamy sam klucz: reszta danych wpisu decyduje o identyfikatorach encji
                    return self.async_update_reload_and_abort(
                        entry, data={**entry.data, CONF_CREDENTIAL: result["data"][CONF_CREDENTIAL]}
                    )
        return self.async_show_form(step_id="reauth_confirm", data_schema=AP_SCHEMA, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return VulcanOptionsFlow()


def _num(minimum: int, maximum: int, unit: str | None = None) -> NumberSelector:
    # unit_of_measurement musi być tekstem albo w ogóle go nie być — None wywraca selektor
    config = {"min": minimum, "max": maximum, "step": 1, "mode": NumberSelectorMode.BOX}
    if unit:
        config["unit_of_measurement"] = unit
    return NumberSelector(NumberSelectorConfig(**config))


class VulcanOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data={k: v if isinstance(v, bool) else int(v) for k, v in user_input.items()})
        o = self.config_entry.options
        schema = vol.Schema({
            vol.Required(CONF_SCAN_INTERVAL, default=o.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)): _num(15, 180, "min"),
            vol.Required(CONF_QUIET_START, default=o.get(CONF_QUIET_START, DEFAULT_QUIET_START)): _num(0, 23, "h"),
            vol.Required(CONF_QUIET_END, default=o.get(CONF_QUIET_END, DEFAULT_QUIET_END)): _num(0, 23, "h"),
            vol.Required(CONF_WRITE_LIMIT, default=o.get(CONF_WRITE_LIMIT, DEFAULT_WRITE_LIMIT)): _num(0, 50),
            vol.Required(CONF_EXTRA_FIRST, default=o.get(CONF_EXTRA_FIRST, DEFAULT_EXTRA_FIRST)): BooleanSelector(),
        })
        return self.async_show_form(step_id="init", data_schema=schema)
