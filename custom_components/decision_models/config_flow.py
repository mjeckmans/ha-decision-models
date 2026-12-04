"""Setup dialog and options for Decision Models."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from yarl import URL

from . import decision
from .const import (
    CONF_ACCOUNT_ID,
    CONF_ALLOWED_ENTITIES,
    CONF_API_TOKEN,
    CONF_ASK_AGAIN_AFTER,
    CONF_BASE_URL,
    CONF_CONTEXT,
    CONF_CRITERIA,
    CONF_DAILY_LIMIT,
    CONF_ENTITIES,
    CONF_ENTITY_FACTS,
    CONF_MIN_GAP,
    CONF_MODEL,
    CONF_OFF_BELOW,
    CONF_ON_ABOVE,
    CONF_ON_FAILURE,
    CONF_PERIODS,
    CONF_PROVIDER,
    CONF_QUESTION,
    CONF_QUESTION_TYPE,
    CONF_RULES,
    CONF_TIMEOUT,
    CONF_TRIAL,
    CONF_UNCERTAIN_BAND,
    CONF_WATCH,
    DEFAULT_ASK_AGAIN_AFTER,
    DEFAULT_DAILY_LIMIT,
    DEFAULT_MIN_GAP,
    DEFAULT_OFF_BELOW,
    DEFAULT_ON_ABOVE,
    DEFAULT_TIMEOUT,
    DEFAULT_UNCERTAIN_BAND,
    DOMAIN,
    ON_FAILURE_KEEP,
    ON_FAILURE_UNAVAILABLE,
    PROVIDER_CLOUDFLARE,
    PROVIDER_SYSTEM_ONE,
    SUBENTRY_DECISION,
    TYPE_CHOICE,
    TYPE_NOUL,
    TYPE_SCORE,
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

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """A provider can hold decisions that are kept current as entities."""
        return {SUBENTRY_DECISION: DecisionSubentryFlow}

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


CONF_NAME = "name"
_OBJECT = selector.ObjectSelector()
_LONG_TEXT = selector.TextSelector(selector.TextSelectorConfig(multiline=True))


def _number(low: float, high: float, step: float, unit: str | None = None) -> selector.Selector:
    config = selector.NumberSelectorConfig(
        min=low, max=high, step=step, mode=selector.NumberSelectorMode.BOX
    )
    if unit:
        config["unit_of_measurement"] = unit
    return selector.NumberSelector(config)


def _decision_schema(with_name: bool) -> vol.Schema:
    fields: dict[Any, Any] = {}
    if with_name:
        fields[vol.Required(CONF_NAME)] = selector.TextSelector()
    fields.update(
        {
            vol.Required(CONF_QUESTION_TYPE, default=TYPE_NOUL): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[TYPE_NOUL, TYPE_CHOICE, TYPE_SCORE],
                    translation_key="question_type",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(CONF_QUESTION): _LONG_TEXT,
            vol.Optional(CONF_CRITERIA): _OBJECT,
            vol.Required(CONF_ENTITIES): _OBJECT,
            vol.Optional(CONF_WATCH): selector.EntitySelector(
                selector.EntitySelectorConfig(multiple=True)
            ),
            vol.Optional(CONF_CONTEXT): _LONG_TEXT,
            vol.Optional(CONF_RULES): _OBJECT,
            vol.Optional(CONF_PERIODS): _OBJECT,
            vol.Required(CONF_ON_ABOVE, default=DEFAULT_ON_ABOVE): _number(0.5, 1, 0.05),
            vol.Required(CONF_OFF_BELOW, default=DEFAULT_OFF_BELOW): _number(0, 0.5, 0.05),
            vol.Required(CONF_ASK_AGAIN_AFTER, default=DEFAULT_ASK_AGAIN_AFTER): _number(
                5, 10080, 1, "min"
            ),
            vol.Required(CONF_MIN_GAP, default=DEFAULT_MIN_GAP): _number(0, 3600, 1, "s"),
            vol.Required(CONF_ON_FAILURE, default=ON_FAILURE_KEEP): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[ON_FAILURE_KEEP, ON_FAILURE_UNAVAILABLE],
                    translation_key="on_failure",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(CONF_TRIAL, default=True): selector.BooleanSelector(),
        }
    )
    return vol.Schema(fields)


def _criteria_problem(data: Mapping[str, Any]) -> str | None:
    kind, criteria = data[CONF_QUESTION_TYPE], data.get(CONF_CRITERIA)
    if kind == TYPE_NOUL:
        return "criteria_not_for_yes_no" if criteria else None
    if kind == TYPE_CHOICE:
        return None if isinstance(criteria, dict) and len(criteria) >= 2 else "criteria_choice"
    return None if isinstance(criteria, list) and len(criteria) >= 2 else "criteria_score"


class DecisionSubentryFlow(ConfigSubentryFlow):
    """Adds or changes one decision: a question about facts, kept current."""

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        return await self._async_step("user", None, user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        return await self._async_step("reconfigure", self._get_reconfigure_subentry(), user_input)

    async def _async_step(
        self, step_id: str, existing: Any, user_input: dict[str, Any] | None
    ) -> SubentryFlowResult:
        entry = self._get_entry()
        errors: dict[str, str] = {}
        problem = ""
        if user_input is not None:
            data = {key: value for key, value in user_input.items() if key != CONF_NAME}
            # A decision keeps its name: its label and entity ids come from it.
            title = existing.title if existing else user_input[CONF_NAME].strip()
            taken = {
                decision.label_of(other.title)
                for other in entry.subentries.values()
                if existing is None or other.subentry_id != existing.subentry_id
            }
            if not decision.label_of(title) or decision.label_of(title) in taken:
                errors[CONF_NAME if existing is None else "base"] = "name_taken"
            elif key := _criteria_problem(data):
                errors[CONF_CRITERIA] = key
            elif float(data[CONF_OFF_BELOW]) > float(data[CONF_ON_ABOVE]):
                errors[CONF_OFF_BELOW] = "thresholds"
            elif found := await decision.async_check(self.hass, entry.entry_id, title, data):
                errors["base"] = "invalid_decision"
                problem = found
            elif existing is not None:
                return self.async_update_and_abort(entry, existing, data=data)
            else:
                return self.async_create_entry(title=title, data=data)
        # An empty list to start from: an empty object field shows as ''.
        fresh: dict[str, Any] = {CONF_ENTITIES: []}
        shown = user_input if user_input is not None else (existing.data if existing else fresh)
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                _decision_schema(with_name=existing is None), shown
            ),
            errors=errors,
            description_placeholders={
                "problem": problem,
                "name": existing.title if existing else "",
            },
        )
