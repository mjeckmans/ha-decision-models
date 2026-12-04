"""Setup dialog and options for Decision Models."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from yarl import URL

from .const import (
    CONF_ACCOUNT_ID,
    CONF_ALLOWED_ENTITIES,
    CONF_API_TOKEN,
    CONF_BASE_URL,
    CONF_DAILY_LIMIT,
    CONF_ENTITY_FACTS,
    CONF_MODEL,
    CONF_PERIODS,
    CONF_PROVIDER,
    CONF_TIMEOUT,
    CONF_UNCERTAIN_BAND,
    DEFAULT_DAILY_LIMIT,
    DEFAULT_TIMEOUT,
    DEFAULT_UNCERTAIN_BAND,
    DOMAIN,
    PROVIDER_CLOUDFLARE,
    PROVIDER_SYSTEM_ONE,
)
from .facts import STORED_FACTS_SCHEMA, validate_period
from .providers import (
    CloudflareProvider,
    ProviderAuthError,
    ProviderError,
    normalize_base_url,
    provider_from_config,
)

PASSWORD = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)

CLOUDFLARE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ACCOUNT_ID): selector.TextSelector(),
        vol.Required(CONF_API_TOKEN): PASSWORD,
    }
)

SYSTEM_ONE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_BASE_URL): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.URL)
        ),
        vol.Required(CONF_MODEL): selector.TextSelector(),
        vol.Optional(CONF_API_TOKEN): PASSWORD,
    }
)

TOKEN_SCHEMA = vol.Schema({vol.Required(CONF_API_TOKEN): PASSWORD})


def _provider_of(entry: ConfigEntry) -> str:
    return entry.data.get(CONF_PROVIDER, PROVIDER_CLOUDFLARE)


def _system_one_data(user_input: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """The entry data for a System One server, or the form errors."""
    base_url = normalize_base_url(user_input[CONF_BASE_URL])
    url = URL(base_url)
    if url.scheme not in ("http", "https") or not url.host:
        return {}, {CONF_BASE_URL: "invalid_url"}
    data: dict[str, Any] = {
        CONF_PROVIDER: PROVIDER_SYSTEM_ONE,
        CONF_BASE_URL: base_url,
        CONF_MODEL: user_input[CONF_MODEL].strip(),
    }
    if token := (user_input.get(CONF_API_TOKEN) or "").strip():
        data[CONF_API_TOKEN] = token
    return data, {}


class DecisionModelsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Asks which provider to use, then for its login."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="user", menu_options=[PROVIDER_CLOUDFLARE, PROVIDER_SYSTEM_ONE]
        )

    async def async_step_cloudflare(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data = {
                CONF_PROVIDER: PROVIDER_CLOUDFLARE,
                CONF_ACCOUNT_ID: user_input[CONF_ACCOUNT_ID].strip(),
                CONF_API_TOKEN: user_input[CONF_API_TOKEN].strip(),
            }
            await self.async_set_unique_id(data[CONF_ACCOUNT_ID])
            self._abort_if_unique_id_configured()
            errors = await self._async_check(data)
            if not errors:
                return self.async_create_entry(title="Workers AI", data=data)
        return self.async_show_form(
            step_id=PROVIDER_CLOUDFLARE,
            data_schema=self.add_suggested_values_to_schema(
                CLOUDFLARE_SCHEMA,
                {CONF_ACCOUNT_ID: (user_input or {}).get(CONF_ACCOUNT_ID)},
            ),
            errors=errors,
        )

    async def async_step_system_one(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            data, errors = _system_one_data(user_input)
            if not errors:
                await self.async_set_unique_id(data[CONF_BASE_URL])
                self._abort_if_unique_id_configured()
                errors = await self._async_check(data)
            if not errors:
                return self.async_create_entry(
                    title=URL(data[CONF_BASE_URL]).host or data[CONF_BASE_URL],
                    data=data,
                )
        return self.async_show_form(
            step_id=PROVIDER_SYSTEM_ONE,
            data_schema=self.add_suggested_values_to_schema(
                SYSTEM_ONE_SCHEMA,
                {key: (user_input or {}).get(key) for key in (CONF_BASE_URL, CONF_MODEL)},
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The provider rejected the stored token: ask for a new one."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self._async_new_token("reauth_confirm", self._get_reauth_entry(), user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Replace the token, or for a System One server its address and model too."""
        entry = self._get_reconfigure_entry()
        if _provider_of(entry) == PROVIDER_SYSTEM_ONE:
            return await self.async_step_reconfigure_system_one()
        return await self._async_new_token("reconfigure", entry, user_input)

    async def async_step_reconfigure_system_one(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            data, errors = _system_one_data(user_input)
            if not errors:
                # An empty key field keeps the stored key, but only for the same
                # server: a key is never sent to another scheme, host or port.
                if (
                    CONF_API_TOKEN not in data
                    and entry.data.get(CONF_API_TOKEN)
                    and URL(data[CONF_BASE_URL]).origin() == URL(entry.data[CONF_BASE_URL]).origin()
                ):
                    data[CONF_API_TOKEN] = entry.data[CONF_API_TOKEN]
                errors = await self._async_check(data)
            if not errors:
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=data[CONF_BASE_URL],
                    data=data,
                    options={**entry.options, CONF_MODEL: data[CONF_MODEL]},
                )
        return self.async_show_form(
            step_id="reconfigure_system_one",
            data_schema=self.add_suggested_values_to_schema(
                SYSTEM_ONE_SCHEMA,
                {key: (user_input or entry.data).get(key) for key in (CONF_BASE_URL, CONF_MODEL)},
            ),
            errors=errors,
        )

    async def _async_new_token(
        self, step_id: str, entry: ConfigEntry, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            api_token = user_input[CONF_API_TOKEN].strip()
            errors = await self._async_check({**entry.data, CONF_API_TOKEN: api_token})
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_API_TOKEN: api_token}
                )
        return self.async_show_form(
            step_id=step_id,
            data_schema=TOKEN_SCHEMA,
            description_placeholders={"name": entry.title},
            errors=errors,
        )

    async def _async_check(self, data: Mapping[str, Any]) -> dict[str, str]:
        """Send the test request. Returns the form errors, empty when it worked."""
        provider = provider_from_config(async_get_clientsession(self.hass), data)
        try:
            await provider.validate()
        except ProviderAuthError:
            return {"base": "invalid_auth"}
        except ProviderError:
            return {"base": "cannot_connect"}
        return {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return DecisionModelsOptionsFlow()


class DecisionModelsOptionsFlow(OptionsFlow):
    """Which entities may be sent, the model, and the limits."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        problem = ""
        if user_input is not None:
            try:
                user_input = _checked_options(user_input)
            except OptionsProblem as err:
                errors[err.field] = err.key
                problem = str(err)
            else:
                return self.async_create_entry(data=user_input)
        options = user_input or self.config_entry.options
        if _provider_of(self.config_entry) == PROVIDER_SYSTEM_ONE:
            # Any model the server has; the one given at setup is the default.
            default_model = self.config_entry.data[CONF_MODEL]
            model_selector: selector.Selector = selector.TextSelector()
        else:
            default_model = CloudflareProvider.default_model
            model_selector = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=list(CloudflareProvider.models),
                    translation_key="model",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
        schema = vol.Schema(
            {
                vol.Optional(CONF_ALLOWED_ENTITIES, default=[]): selector.EntitySelector(
                    selector.EntitySelectorConfig(multiple=True)
                ),
                vol.Required(CONF_MODEL, default=default_model): model_selector,
                vol.Required(
                    CONF_DAILY_LIMIT, default=DEFAULT_DAILY_LIMIT
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=100000, step=1, mode=selector.NumberSelectorMode.BOX
                    )
                ),
                vol.Required(CONF_TIMEOUT, default=DEFAULT_TIMEOUT): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=1,
                        max=300,
                        step=1,
                        unit_of_measurement="s",
                        mode=selector.NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_UNCERTAIN_BAND, default=DEFAULT_UNCERTAIN_BAND
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=0.5, step=0.01, mode=selector.NumberSelectorMode.BOX
                    )
                ),
                vol.Optional(CONF_ENTITY_FACTS): selector.ObjectSelector(),
                vol.Optional(CONF_PERIODS): selector.ObjectSelector(),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, options),
            errors=errors,
            description_placeholders={"problem": problem},
        )


class OptionsProblem(Exception):
    """One of the free-form options is not right."""

    def __init__(self, field: str, key: str, problem: str) -> None:
        super().__init__(problem)
        self.field = field
        self.key = key


def _checked_options(user_input: dict[str, Any]) -> dict[str, Any]:
    """The options with the facts and periods checked and tidied."""
    checked = dict(user_input)
    allowed = set(checked.get(CONF_ALLOWED_ENTITIES) or [])

    facts = checked.pop(CONF_ENTITY_FACTS, None) or {}
    if not isinstance(facts, dict):
        raise OptionsProblem(CONF_ENTITY_FACTS, "invalid_entity_facts", "expected entities by id")
    stored: dict[str, Any] = {}
    for entity_id, value in facts.items():
        if entity_id not in allowed:
            raise OptionsProblem(
                CONF_ENTITY_FACTS, "facts_entity_not_allowed", f"{entity_id} is not on the list"
            )
        try:
            stored[entity_id] = STORED_FACTS_SCHEMA(value)
        except vol.Invalid as err:
            raise OptionsProblem(
                CONF_ENTITY_FACTS, "invalid_entity_facts", f"{entity_id}: {err}"
            ) from err
    if stored:
        checked[CONF_ENTITY_FACTS] = stored

    periods = checked.pop(CONF_PERIODS, None) or []
    if isinstance(periods, dict):
        periods = [periods]
    try:
        tidy = [validate_period(period) for period in periods]
    except (vol.Invalid, TypeError) as err:
        raise OptionsProblem(CONF_PERIODS, "invalid_periods", str(err)) from err
    if tidy:
        checked[CONF_PERIODS] = tidy
    return checked
