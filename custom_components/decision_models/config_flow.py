"""Setup dialog and options for Decision Models."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import callback
from homeassistant.data_entry_flow import section
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from yarl import URL

from . import decision, facts, rules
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
    CONF_SWITCH_MARGIN,
    CONF_TIMEOUT,
    CONF_TRIAL,
    CONF_UNCERTAIN_BAND,
    CONF_WATCH,
    DEFAULT_ASK_AGAIN_AFTER,
    DEFAULT_DAILY_LIMIT,
    DEFAULT_MIN_GAP,
    DEFAULT_OFF_BELOW,
    DEFAULT_ON_ABOVE,
    DEFAULT_SWITCH_MARGIN,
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


SECTION_READINGS = "readings"
SECTION_LIMITS = "limits"
# Which option sits in which part of the options form.
_OPTION_SECTIONS: dict[str, tuple[str, ...]] = {
    SECTION_READINGS: (CONF_ENTITY_FACTS, CONF_PERIODS),
    SECTION_LIMITS: (CONF_DAILY_LIMIT, CONF_TIMEOUT, CONF_UNCERTAIN_BAND),
}
_LONG_TEXT = selector.TextSelector(selector.TextSelectorConfig(multiline=True))


def _number(low: float, high: float, step: float, unit: str | None = None) -> selector.Selector:
    config = selector.NumberSelectorConfig(
        min=low, max=high, step=step, mode=selector.NumberSelectorMode.BOX
    )
    if unit:
        config["unit_of_measurement"] = unit
    return selector.NumberSelector(config)


def _rows(
    fields: dict[str, selector.ObjectSelectorField], label: str, description: str | None = None
) -> selector.Selector:
    """A list filled in row by row, each row a small form of its own."""
    config = selector.ObjectSelectorConfig(multiple=True, label_field=label, fields=fields)
    if description:
        config["description_field"] = description
    return selector.ObjectSelector(config)


def _field(label: str, chosen: selector.Selector, *, required: bool = False) -> Any:
    return selector.ObjectSelectorField(label=label, selector=chosen, required=required)


def _percent(fraction: Any) -> float:
    return round(float(fraction) * 100, 1)


def _fraction(percent: Any) -> float:
    return round(float(percent) / 100, 3)


def _duration(seconds: float, *, days: bool = False) -> dict[str, int]:
    """Seconds as the duration field shows them."""
    hours, rest = divmod(int(seconds), 3600)
    minutes, left = divmod(rest, 60)
    shown = {"hours": hours, "minutes": minutes, "seconds": left}
    if days:
        shown["days"], shown["hours"] = divmod(hours, 24)
    return shown


def _seconds(duration: Any) -> float:
    """What the duration field gave, in seconds. A bare number is taken as it is."""
    if not isinstance(duration, Mapping):
        return float(duration)
    return float(
        int(duration.get("days") or 0) * 86400
        + int(duration.get("hours") or 0) * 3600
        + int(duration.get("minutes") or 0) * 60
        + int(duration.get("seconds") or 0)
    )


_ANY_NUMBER = selector.NumberSelector(
    selector.NumberSelectorConfig(mode=selector.NumberSelectorMode.BOX, step="any")
)
_MINUTES = selector.NumberSelector(
    selector.NumberSelectorConfig(
        mode=selector.NumberSelectorMode.BOX, min=1, step=1, unit_of_measurement="min"
    )
)
# The same words in every form that describes a reading.
LABEL_BANDS = "Bands: names for ranges of the value"
LABEL_QUICKLY = "Quick: a change this large over the shortest window"
LABEL_STEP = "Step: a move this large counts as a change"
LABEL_ATTRIBUTES = "attribute to send too (for example current_temperature)"
LABEL_FOR = "It has been in its state for at least"
LABEL_ATTRIBUTE = "Read this attribute in place of the state (for example current_temperature)"
LABEL_UNIT = "Unit of that attribute (for example °C)"
LABEL_OF_ATTRIBUTE = "Of this attribute (leave empty for the state)"
_BANDS = _rows(
    {
        facts.BAND_NAME: _field("Name, for example: stale", selector.TextSelector(), required=True),
        facts.BAND_UP_TO: _field("Up to (leave empty for the highest band)", _ANY_NUMBER),
    },
    facts.BAND_NAME,
    facts.BAND_UP_TO,
)
_PERIODS = _rows(
    {
        "name": _field(
            "Name, for example: night, everyone asleep", selector.TextSelector(), required=True
        ),
        "from": _field("From", selector.TimeSelector(), required=True),
        "to": _field("To", selector.TimeSelector(), required=True),
    },
    "name",
)
_READINGS = _rows(
    {
        facts.SPEC_ENTITY: _field("Entity", selector.EntitySelector(), required=True),
        facts.SPEC_BANDS: _field(LABEL_BANDS, _BANDS),
        facts.SPEC_QUICKLY: _field(LABEL_QUICKLY, _ANY_NUMBER),
        facts.SPEC_STEP: _field(LABEL_STEP, _ANY_NUMBER),
    },
    facts.SPEC_ENTITY,
)


class DecisionModelsOptionsFlow(OptionsFlow):
    """Which entities may be sent, the model, what readings mean, and the limits."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        problem = ""
        if user_input is not None:
            try:
                return self.async_create_entry(data=_options_from_form(user_input))
            except OptionsProblem as err:
                errors["base"] = err.key
                problem = str(err)
        shown = (
            user_input if user_input is not None else _options_to_form(self.config_entry.options)
        )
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
                vol.Required(SECTION_READINGS): section(
                    vol.Schema(
                        {
                            vol.Optional(CONF_ENTITY_FACTS): _READINGS,
                            vol.Optional(CONF_PERIODS): _PERIODS,
                        }
                    ),
                    {"collapsed": False},
                ),
                vol.Required(SECTION_LIMITS): section(
                    vol.Schema(
                        {
                            vol.Required(CONF_DAILY_LIMIT, default=DEFAULT_DAILY_LIMIT): _number(
                                0, 100000, 1
                            ),
                            vol.Required(CONF_TIMEOUT, default=DEFAULT_TIMEOUT): _number(
                                1, 300, 1, "s"
                            ),
                            vol.Required(
                                CONF_UNCERTAIN_BAND, default=_percent(DEFAULT_UNCERTAIN_BAND)
                            ): _number(0, 50, 1, "%"),
                        }
                    ),
                    {"collapsed": True},
                ),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(schema, shown),
            errors=errors,
            description_placeholders={"problem": problem},
        )


class OptionsProblem(Exception):
    """One of the options is not right."""

    def __init__(self, field: str, key: str, problem: str) -> None:
        super().__init__(problem)
        self.field = field
        self.key = key


def _options_to_form(options: Mapping[str, Any]) -> dict[str, Any]:
    """The stored options, as the form shows them."""
    sectioned = {key for keys in _OPTION_SECTIONS.values() for key in keys}
    shown: dict[str, Any] = {key: value for key, value in options.items() if key not in sectioned}
    for name, keys in _OPTION_SECTIONS.items():
        shown[name] = {key: options[key] for key in keys if options.get(key) not in (None, "")}
    limits = shown[SECTION_LIMITS]
    if CONF_UNCERTAIN_BAND in limits:
        limits[CONF_UNCERTAIN_BAND] = _percent(limits[CONF_UNCERTAIN_BAND])
    readings = shown[SECTION_READINGS]
    rows: list[dict[str, Any]] = []
    for entity_id, stored in (readings.get(CONF_ENTITY_FACTS) or {}).items():
        row = {facts.SPEC_ENTITY: entity_id, **stored}
        if facts.SPEC_BANDS in row:
            row[facts.SPEC_BANDS] = facts.bands_as_rows(row[facts.SPEC_BANDS])
        rows.append(row)
    if rows:
        readings[CONF_ENTITY_FACTS] = rows
    return shown


def _options_from_form(given: Mapping[str, Any]) -> dict[str, Any]:
    """What the options form gave, checked and as it is stored."""
    flat: dict[str, Any] = {}
    for key, value in given.items():
        if key in _OPTION_SECTIONS:
            flat.update(value or {})
        else:
            flat[key] = value
    if CONF_UNCERTAIN_BAND in flat:
        flat[CONF_UNCERTAIN_BAND] = _fraction(flat[CONF_UNCERTAIN_BAND])
    readings = flat.get(CONF_ENTITY_FACTS)
    if isinstance(readings, list):
        by_entity: dict[str, Any] = {}
        for row in readings:
            kept = _entity_row(row)
            entity_id = kept.pop(facts.SPEC_ENTITY, None)
            if not entity_id:
                raise OptionsProblem(
                    CONF_ENTITY_FACTS, "invalid_entity_facts", "a row has no entity"
                )
            if entity_id in by_entity:
                raise OptionsProblem(
                    CONF_ENTITY_FACTS, "invalid_entity_facts", f"{entity_id} is listed twice"
                )
            if kept:
                by_entity[entity_id] = kept
        flat[CONF_ENTITY_FACTS] = by_entity
    return _checked_options(flat)


def _checked_options(user_input: dict[str, Any]) -> dict[str, Any]:
    """The options with the readings and periods checked and tidied."""
    checked = dict(user_input)
    allowed = set(checked.get(CONF_ALLOWED_ENTITIES) or [])

    readings = checked.pop(CONF_ENTITY_FACTS, None) or {}
    if not isinstance(readings, dict):
        raise OptionsProblem(CONF_ENTITY_FACTS, "invalid_entity_facts", "expected entities by id")
    stored: dict[str, Any] = {}
    for entity_id, value in readings.items():
        if entity_id not in allowed:
            raise OptionsProblem(CONF_ENTITY_FACTS, "facts_entity_not_allowed", entity_id)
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
SECTION_FACTS = "facts"
SECTION_CASES = "cases"
SECTION_BEHAVIOUR = "behaviour"
FORM_OPTIONS = "options"
FORM_LEVELS = "levels"
OPTION_NAME = "name"
OPTION_DESCRIPTION = "description"
# The shortest "ask again after": a decision is not a timer.
MIN_ASK_AGAIN = 5
# Which stored setting sits in which part of the form.
_SECTIONS: dict[str, tuple[str, ...]] = {
    SECTION_FACTS: (CONF_ENTITIES, CONF_WATCH, CONF_CONTEXT),
    SECTION_CASES: (CONF_RULES, CONF_PERIODS),
    SECTION_BEHAVIOUR: (
        CONF_ON_ABOVE,
        CONF_OFF_BELOW,
        CONF_SWITCH_MARGIN,
        CONF_ASK_AGAIN_AFTER,
        CONF_MIN_GAP,
        CONF_ON_FAILURE,
    ),
}
_FIRST = (CONF_NAME, CONF_QUESTION_TYPE, CONF_QUESTION)
_KINDS = {TYPE_NOUL: "yes or no", TYPE_CHOICE: "a choice", TYPE_SCORE: "a score"}


def _entities(allowed: list[str]) -> selector.Selector:
    """Rows of entities to send. Only what may be sent is offered."""
    return _rows(
        {
            facts.SPEC_ENTITY: _field(
                "Entity",
                selector.EntitySelector(selector.EntitySelectorConfig(include_entities=allowed)),
                required=True,
            ),
            facts.SPEC_ATTRIBUTE: _field(LABEL_ATTRIBUTE, selector.TextSelector()),
            facts.SPEC_UNIT: _field(LABEL_UNIT, selector.TextSelector()),
            facts.SPEC_BANDS: _field(LABEL_BANDS, _BANDS),
            facts.SPEC_CHANGE: _field(
                "change window in minutes (up to three, for example 30 and 60)",
                selector.TextSelector(selector.TextSelectorConfig(multiple=True)),
            ),
            facts.SPEC_QUICKLY: _field(LABEL_QUICKLY, _ANY_NUMBER),
            facts.SPEC_STEP: _field(LABEL_STEP, _ANY_NUMBER),
            facts.SPEC_RANGE: _field("Lowest and highest over the last", _MINUTES),
            facts.SPEC_CHANGES: _field("Number of changes over the last", _MINUTES),
            facts.SPEC_IN_STATE: _field(
                "Say how long it has been in its current state", selector.BooleanSelector()
            ),
            facts.SPEC_ATTRIBUTES: _field(
                LABEL_ATTRIBUTES,
                selector.TextSelector(selector.TextSelectorConfig(multiple=True)),
            ),
        },
        facts.SPEC_ENTITY,
        # Two rows for one entity are told apart by the attribute one reads.
        facts.SPEC_ATTRIBUTE,
    )


_TRENDS = [
    "rising quickly",
    "rising slowly",
    "rising",
    "steady",
    "unchanged",
    "falling",
    "falling slowly",
    "falling quickly",
]
# In a condition several words are written with this between them.
_OR = " or "
_WORDS = (rules.WHEN_BAND, rules.WHEN_STATE, rules.WHEN_PERIOD)
RULE_NAME = "name"
RULE_WHEN = "when"
RULE_ANSWERS = "answers"


def _rule_rows(kind: str, allowed: list[str]) -> selector.Selector:
    """Clear cases as rows: a name, conditions that must all be true, and the answer."""
    conditions = _rows(
        {
            rules.WHEN_ENTITY: _field(
                "Entity",
                selector.EntitySelector(selector.EntitySelectorConfig(include_entities=allowed)),
            ),
            rules.WHEN_ATTRIBUTE: _field(LABEL_OF_ATTRIBUTE, selector.TextSelector()),
            rules.WHEN_BAND: _field("Its band is, for example: fresh", selector.TextSelector()),
            rules.WHEN_ABOVE: _field("Its value is above", _ANY_NUMBER),
            rules.WHEN_BELOW: _field("Its value is below", _ANY_NUMBER),
            rules.WHEN_STATE: _field("Its state is, for example: open", selector.TextSelector()),
            rules.WHEN_FOR: _field(LABEL_FOR, _MINUTES),
            rules.WHEN_TREND: _field(
                "Its trend is one of",
                selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=_TRENDS,
                        multiple=True,
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
            ),
            rules.WHEN_PERIOD: _field(
                "The period of the day is, for example: night", selector.TextSelector()
            ),
        },
        rules.WHEN_ENTITY,
        rules.WHEN_PERIOD,
    )
    if kind == TYPE_CHOICE:
        answer = _field("Then the answer is this option", selector.TextSelector(), required=True)
    elif kind == TYPE_SCORE:
        answer = _field(
            "Then the score is (0 is the lowest level)",
            selector.NumberSelector(
                selector.NumberSelectorConfig(mode=selector.NumberSelectorMode.BOX, min=0, step=1)
            ),
            required=True,
        )
    else:
        answer = _field(
            "Then the answer is",
            selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value="yes", label="Yes"),
                        selector.SelectOptionDict(value="no", label="No"),
                    ],
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            required=True,
        )
    return _rows(
        {
            RULE_NAME: _field(
                "Name, for example: fresh air", selector.TextSelector(), required=True
            ),
            RULE_WHEN: _field("When all of these are true", conditions, required=True),
            rules.ANSWER: answer,
        },
        RULE_NAME,
    )


def _rule_from_row(row: Mapping[str, Any], kind: str) -> dict[str, Any]:
    """A clear case as stored: the shape the Decide action takes."""
    when = row.get(RULE_WHEN) or []
    conditions: list[dict[str, Any]] = []
    for one in when if isinstance(when, list) else [when]:
        condition = _entity_row(one)
        for key in _WORDS:
            if isinstance(condition.get(key), str):
                condition[key] = [word.strip() for word in condition[key].split(_OR)]
        conditions.append(condition)
    answers = dict(row.get(RULE_ANSWERS) or {})
    if rules.ANSWER in row:
        given = row[rules.ANSWER]
        if kind == TYPE_NOUL and isinstance(given, str):
            given = given.strip().lower() in ("yes", "true")
        elif kind == TYPE_SCORE and isinstance(given, float) and given.is_integer():
            given = int(given)
        answers[decision.ANSWER] = given
    rule: dict[str, Any] = {RULE_WHEN: conditions, RULE_ANSWERS: answers}
    if name := str(row.get(RULE_NAME) or "").strip():
        rule[RULE_NAME] = name
    return rule


def _rule_to_row(rule: Mapping[str, Any]) -> dict[str, Any]:
    """A stored clear case, as its row shows it."""
    when = rule.get(RULE_WHEN) or []
    conditions: list[dict[str, Any]] = []
    for one in when if isinstance(when, list) else [when]:
        condition = dict(one)
        for key in _WORDS:
            if isinstance(condition.get(key), list):
                condition[key] = _OR.join(str(word) for word in condition[key])
        if isinstance(condition.get(rules.WHEN_TREND), str):
            condition[rules.WHEN_TREND] = [condition[rules.WHEN_TREND]]
        conditions.append(condition)
    row: dict[str, Any] = {RULE_NAME: rule.get(RULE_NAME, ""), RULE_WHEN: conditions}
    answers = rule.get(RULE_ANSWERS) or {}
    given = answers.get(decision.ANSWER, rule.get(rules.ANSWER))
    if isinstance(given, bool):
        given = "yes" if given else "no"
    if given is not None:
        row[rules.ANSWER] = given
    return row


_OPTIONS = _rows(
    {
        OPTION_NAME: _field("Name, for example: air_now", selector.TextSelector(), required=True),
        OPTION_DESCRIPTION: _field(
            "What it means, for example: Air the room now.", selector.TextSelector(), required=True
        ),
    },
    OPTION_NAME,
    OPTION_DESCRIPTION,
)
_LEVELS = selector.TextSelector(selector.TextSelectorConfig(multiple=True))


def _question_schema(with_name: bool) -> vol.Schema:
    """Step 1: what is asked."""
    fields: dict[Any, Any] = {}
    if with_name:
        fields[vol.Required(CONF_NAME)] = selector.TextSelector()
    fields[vol.Required(CONF_QUESTION_TYPE, default=TYPE_NOUL)] = selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=[TYPE_NOUL, TYPE_CHOICE, TYPE_SCORE],
            translation_key="question_type",
            mode=selector.SelectSelectorMode.LIST,
        )
    )
    fields[vol.Required(CONF_QUESTION)] = _LONG_TEXT
    return vol.Schema(fields)


def _details_schema(kind: str, allowed: list[str], open_cases: bool) -> vol.Schema:
    """Step 2: the answers and the facts. Only what fits the kind of answer is shown."""
    fields: dict[Any, Any] = {}
    behaviour: dict[Any, Any] = {}
    if kind == TYPE_CHOICE:
        fields[vol.Required(FORM_OPTIONS)] = _OPTIONS
        behaviour[vol.Required(CONF_SWITCH_MARGIN, default=_percent(DEFAULT_SWITCH_MARGIN))] = (
            _number(0, 50, 1, "%")
        )
    elif kind == TYPE_SCORE:
        fields[vol.Required(FORM_LEVELS)] = _LEVELS
    else:
        behaviour[vol.Required(CONF_ON_ABOVE, default=_percent(DEFAULT_ON_ABOVE))] = _number(
            50, 100, 1, "%"
        )
        behaviour[vol.Required(CONF_OFF_BELOW, default=_percent(DEFAULT_OFF_BELOW))] = _number(
            0, 50, 1, "%"
        )
    behaviour.update(
        {
            vol.Required(
                CONF_ASK_AGAIN_AFTER, default=_duration(DEFAULT_ASK_AGAIN_AFTER * 60, days=True)
            ): selector.DurationSelector(selector.DurationSelectorConfig(enable_day=True)),
            vol.Required(
                CONF_MIN_GAP, default=_duration(DEFAULT_MIN_GAP)
            ): selector.DurationSelector(),
            vol.Required(CONF_ON_FAILURE, default=ON_FAILURE_KEEP): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[ON_FAILURE_KEEP, ON_FAILURE_UNAVAILABLE],
                    translation_key="on_failure",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
        }
    )
    fields.update(
        {
            vol.Required(SECTION_FACTS): section(
                vol.Schema(
                    {
                        vol.Required(CONF_ENTITIES): _entities(allowed),
                        vol.Optional(CONF_CONTEXT): _LONG_TEXT,
                        vol.Optional(CONF_WATCH): selector.EntitySelector(
                            selector.EntitySelectorConfig(multiple=True)
                        ),
                    }
                ),
                {"collapsed": False},
            ),
            vol.Required(SECTION_CASES): section(
                vol.Schema(
                    {
                        vol.Optional(CONF_PERIODS): _PERIODS,
                        vol.Optional(CONF_RULES): _rule_rows(kind, allowed),
                    }
                ),
                {"collapsed": not open_cases},
            ),
            vol.Required(SECTION_BEHAVIOUR): section(vol.Schema(behaviour), {"collapsed": True}),
            vol.Required(CONF_TRIAL, default=True): selector.BooleanSelector(),
        }
    )
    return vol.Schema(fields)


def _entity_row(row: Any) -> Any:
    """One entity as stored: without what the form left empty."""
    if not isinstance(row, Mapping):
        return row
    kept = {key: value for key, value in row.items() if value not in (None, "", [], {})}
    # "In its state" switched off says nothing.
    if kept.get(facts.SPEC_IN_STATE) is False:
        del kept[facts.SPEC_IN_STATE]
    return kept


def _from_form(given: Mapping[str, Any]) -> dict[str, Any]:
    """What the forms gave, as a decision's settings are stored."""
    data: dict[str, Any] = {}
    for key, value in given.items():
        if key in _SECTIONS:
            data.update(value or {})
        elif key not in (CONF_NAME, FORM_OPTIONS, FORM_LEVELS):
            data[key] = value
    kind = data[CONF_QUESTION_TYPE]
    if kind == TYPE_CHOICE:
        data[CONF_CRITERIA] = {
            str(row[OPTION_NAME]).strip(): str(row.get(OPTION_DESCRIPTION) or "").strip()
            for row in given.get(FORM_OPTIONS) or []
        }
    elif kind == TYPE_SCORE:
        data[CONF_CRITERIA] = [
            str(level).strip() for level in given.get(FORM_LEVELS) or [] if str(level).strip()
        ]
    # The form shows percent and durations; stored are fractions, minutes and seconds.
    for key in (CONF_ON_ABOVE, CONF_OFF_BELOW, CONF_SWITCH_MARGIN):
        if key in data:
            data[key] = _fraction(data[key])
    if CONF_ASK_AGAIN_AFTER in data:
        data[CONF_ASK_AGAIN_AFTER] = int(_seconds(data[CONF_ASK_AGAIN_AFTER]) // 60)
    if CONF_MIN_GAP in data:
        data[CONF_MIN_GAP] = int(_seconds(data[CONF_MIN_GAP]))
    data[CONF_ENTITIES] = [_entity_row(row) for row in data.get(CONF_ENTITIES) or []]
    if data.get(CONF_RULES):
        data[CONF_RULES] = [_rule_from_row(row, kind) for row in data[CONF_RULES]]
    return data


def _to_form(data: Mapping[str, Any]) -> dict[str, Any]:
    """A decision's stored settings, as the forms show them."""
    shown: dict[str, Any] = {
        key: value
        for key, value in data.items()
        if key != CONF_CRITERIA and not any(key in keys for keys in _SECTIONS.values())
    }
    criteria = data.get(CONF_CRITERIA)
    if isinstance(criteria, Mapping):
        shown[FORM_OPTIONS] = [
            {OPTION_NAME: name, OPTION_DESCRIPTION: description}
            for name, description in criteria.items()
        ]
    elif isinstance(criteria, list):
        shown[FORM_LEVELS] = [str(level) for level in criteria]
    for name, keys in _SECTIONS.items():
        shown[name] = {key: data[key] for key in keys if data.get(key) not in (None, "")}
    behaviour = shown[SECTION_BEHAVIOUR]
    for key in (CONF_ON_ABOVE, CONF_OFF_BELOW, CONF_SWITCH_MARGIN):
        if key in behaviour:
            behaviour[key] = _percent(behaviour[key])
    if CONF_ASK_AGAIN_AFTER in behaviour:
        behaviour[CONF_ASK_AGAIN_AFTER] = _duration(
            float(behaviour[CONF_ASK_AGAIN_AFTER]) * 60, days=True
        )
    if CONF_MIN_GAP in behaviour:
        behaviour[CONF_MIN_GAP] = _duration(float(behaviour[CONF_MIN_GAP]))
    rows: list[dict[str, Any]] = []
    for item in data.get(CONF_ENTITIES) or []:
        row = dict(item) if isinstance(item, Mapping) else {facts.SPEC_ENTITY: item}
        if facts.SPEC_BANDS in row:
            row[facts.SPEC_BANDS] = facts.bands_as_rows(row[facts.SPEC_BANDS])
        if facts.SPEC_CHANGE in row:
            change = row[facts.SPEC_CHANGE]
            row[facts.SPEC_CHANGE] = [
                str(one) for one in (change if isinstance(change, list) else [change])
            ]
        rows.append(row)
    shown[SECTION_FACTS][CONF_ENTITIES] = rows
    if data.get(CONF_RULES):
        shown[SECTION_CASES][CONF_RULES] = [_rule_to_row(rule) for rule in data[CONF_RULES]]
    return shown


def _criteria_problem(data: Mapping[str, Any]) -> str | None:
    kind, criteria = data[CONF_QUESTION_TYPE], data.get(CONF_CRITERIA)
    if kind == TYPE_CHOICE:
        return None if isinstance(criteria, dict) and len(criteria) >= 2 else "criteria_choice"
    if kind == TYPE_SCORE:
        return None if isinstance(criteria, list) and len(criteria) >= 2 else "criteria_score"
    return None


def _unfinished_case(data: Mapping[str, Any]) -> str | None:
    """The name of a clear case with a condition that says nothing, if any."""
    for number, rule in enumerate(data.get(CONF_RULES) or [], start=1):
        for condition in rule.get(RULE_WHEN) or [{}]:
            if not [
                key for key in condition if key not in (facts.SPEC_ENTITY, rules.WHEN_ATTRIBUTE)
            ]:
                return str(rule.get("name") or number)
    return None


def _answer_words(data: Mapping[str, Any]) -> str:
    """The kind of answer with its options or levels, for the check."""
    kind, criteria = data[CONF_QUESTION_TYPE], data.get(CONF_CRITERIA) or []
    if kind == TYPE_NOUL:
        return _KINDS[kind]
    return f"{_KINDS[kind]} ({', '.join(str(one) for one in criteria)})"


def _read_now(preview: Mapping[str, Any]) -> str:
    """What the model would read right now, as a list."""
    state = preview.get("state") or {}
    lines = [f"- {one}" for one in state.get("facts") or []]
    if context := state.get("context"):
        lines.append(f"- Background: {context}")
    return "\n".join(lines) or "- (nothing)"


def _settled_now(preview: Mapping[str, Any], data: Mapping[str, Any]) -> str:
    """Whether a clear case answers right now."""
    if not data.get(CONF_RULES):
        return "The model answers every time."
    rule = ((preview.get("settled_by_rules") or {}).get(decision.ANSWER) or {}).get("by_rule")
    if rule:
        return f"Right now the clear case '{rule}' answers, so the model would not be asked."
    return "No clear case applies right now, so the model would be asked."


class DecisionSubentryFlow(ConfigSubentryFlow):
    """Adds or changes one decision in three steps: question, details, check."""

    _first: dict[str, Any] | None = None
    _details: dict[str, Any] | None = None
    _data: dict[str, Any] | None = None
    _preview: dict[str, Any] | None = None

    def _existing(self) -> Any:
        return self._get_reconfigure_subentry() if self.source == SOURCE_RECONFIGURE else None

    def _title(self) -> str:
        existing = self._existing()
        return existing.title if existing else str((self._first or {}).get(CONF_NAME, "")).strip()

    def _allowed(self) -> list[str]:
        return list(self._get_entry().options.get(CONF_ALLOWED_ENTITIES) or [])

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        return await self._async_question("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        return await self._async_question("reconfigure", user_input)

    async def _async_question(
        self, step_id: str, user_input: dict[str, Any] | None
    ) -> SubentryFlowResult:
        """Step 1: the name, the kind of answer and the question."""
        entry, existing = self._get_entry(), self._existing()
        if not self._allowed():
            # Without entities there is nothing to ask about.
            return self.async_abort(reason="no_entities_allowed")
        errors: dict[str, str] = {}
        if user_input is not None:
            self._first = dict(user_input)
            title = self._title()
            label = decision.label_of(title) if any(one.isalnum() for one in title) else ""
            taken = {
                decision.label_of(other.title)
                for other in entry.subentries.values()
                if existing is None or other.subentry_id != existing.subentry_id
            }
            if not label:
                errors[CONF_NAME] = "name_empty"
            elif label in taken:
                errors[CONF_NAME] = "name_taken"
            else:
                return await self.async_step_details()
        shown = self._first
        if shown is None:
            shown = (
                {key: existing.data[key] for key in _FIRST if key in existing.data}
                if existing
                else {}
            )
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(
                _question_schema(with_name=existing is None), shown
            ),
            errors=errors,
            description_placeholders={"name": self._title()},
            last_step=False,
        )

    async def async_step_details(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Step 2: the answers, the facts and the rest."""
        entry, existing = self._get_entry(), self._existing()
        first = self._first or {}
        kind = first[CONF_QUESTION_TYPE]
        errors: dict[str, str] = {}
        problem = ""
        if user_input is not None:
            self._details = dict(user_input)
            data = _from_form({**first, **user_input})
            if key := _criteria_problem(data):
                errors[FORM_OPTIONS if kind == TYPE_CHOICE else FORM_LEVELS] = key
            elif float(data.get(CONF_OFF_BELOW, 0)) > float(data.get(CONF_ON_ABOVE, 1)):
                errors["base"] = "thresholds"
            elif data[CONF_ASK_AGAIN_AFTER] < MIN_ASK_AGAIN:
                errors["base"] = "ask_again_short"
            elif case := _unfinished_case(data):
                errors["base"] = "condition_empty"
                problem = case
            else:
                try:
                    preview = await decision.async_preview(
                        self.hass, entry.entry_id, self._title(), data
                    )
                except (vol.Invalid, HomeAssistantError) as err:
                    errors["base"] = "invalid_decision"
                    problem = str(err)
                else:
                    self._data, self._preview = data, preview
                    return await self.async_step_check()
        shown = self._details
        if shown is None:
            shown = _to_form(existing.data) if existing else {}
        cases = shown.get(SECTION_CASES) or {}
        return self.async_show_form(
            step_id="details",
            data_schema=self.add_suggested_values_to_schema(
                _details_schema(kind, self._allowed(), open_cases=bool(cases)), shown
            ),
            errors=errors,
            description_placeholders={
                "problem": problem,
                "name": self._title(),
                "question": str(first.get(CONF_QUESTION, "")),
            },
            last_step=False,
        )

    async def async_step_check(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Step 3: what would be sent, before anything is saved."""
        data, preview = self._data or {}, self._preview or {}
        return self.async_show_menu(
            step_id="check",
            menu_options=["save", "change"],
            description_placeholders={
                "name": self._title(),
                "question": str(data.get(CONF_QUESTION, "")),
                "answer": _answer_words(data),
                "facts": _read_now(preview),
                "cases": _settled_now(preview, data),
                "trial": "on" if data.get(CONF_TRIAL, True) else "off",
            },
        )

    async def async_step_save(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        existing = self._existing()
        if existing is not None:
            return self.async_update_and_abort(self._get_entry(), existing, data=self._data)
        return self.async_create_entry(title=self._title(), data=self._data)

    async def async_step_change(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Back to step 1 with everything as it was filled in."""
        if self._existing() is not None:
            return await self.async_step_reconfigure()
        return await self.async_step_user()
