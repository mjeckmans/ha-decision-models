"""The decide and extract actions."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import (
    ATTR_CONFIG_ENTRY_ID,
    ATTR_CONTEXT,
    ATTR_ENTITIES,
    ATTR_FIELDS,
    ATTR_LABEL,
    ATTR_ON_ERROR,
    ATTR_QUESTIONS,
    ATTR_REFERENCE_DATE,
    ATTR_TEXT,
    CONF_ALLOWED_ENTITIES,
    CONF_MODEL,
    CONF_TIMEOUT,
    CONF_UNCERTAIN_BAND,
    DEFAULT_TIMEOUT,
    DEFAULT_UNCERTAIN_BAND,
    DOMAIN,
    EVENT_RESULT,
    MAX_QUESTIONS,
    ON_ERROR_RAISE,
    ON_ERROR_RETURN,
)
from .providers import ProviderError
from .state import build_state

if TYPE_CHECKING:
    from . import DecisionModelsConfigEntry

SERVICE_DECIDE = "decide"
SERVICE_EXTRACT = "extract"

QUESTION_TYPES = ("noul", "choice", "score")


def _question(value: Any) -> dict[str, Any]:
    """One question. A plain sentence is a yes/no question."""
    if isinstance(value, str):
        return {"type": "noul", "instructions": cv.string(value)}
    question = vol.Schema(
        {
            vol.Optional("type", default="noul"): vol.In(QUESTION_TYPES),
            vol.Required("instructions"): cv.string,
            vol.Optional("criteria"): vol.Any(
                {cv.string: cv.string}, vol.All([cv.string], vol.Length(min=2))
            ),
        }
    )(value)
    criteria = question.get("criteria")
    if question["type"] == "choice" and not isinstance(criteria, dict):
        raise vol.Invalid("a choice question needs 'criteria' as options with a description each")
    if question["type"] == "score" and not isinstance(criteria, list):
        raise vol.Invalid("a score question needs 'criteria' as an ordered list")
    if question["type"] == "noul":
        question.pop("criteria", None)
    return question


def _field(value: Any) -> dict[str, Any]:
    """One field to extract. A plain word is its type."""
    if isinstance(value, str):
        return {"type": cv.string(value)}
    if not isinstance(value, dict) or not isinstance(value.get("type"), str):
        raise vol.Invalid("a field needs a 'type'")
    return dict(value)


DECIDE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Optional(ATTR_ENTITIES, default=list): cv.entity_ids,
        vol.Optional(ATTR_CONTEXT): vol.Any(cv.string, dict, list),
        vol.Required(ATTR_QUESTIONS): vol.All(
            {cv.string: _question}, vol.Length(min=1, max=MAX_QUESTIONS)
        ),
        vol.Optional(CONF_MODEL): cv.string,
        vol.Optional(ATTR_LABEL): cv.string,
        vol.Optional(ATTR_ON_ERROR, default=ON_ERROR_RAISE): vol.In(
            [ON_ERROR_RAISE, ON_ERROR_RETURN]
        ),
    }
)

EXTRACT_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_TEXT): cv.string,
        vol.Required(ATTR_FIELDS): vol.All({cv.string: _field}, vol.Length(min=1)),
        vol.Optional(ATTR_REFERENCE_DATE): cv.string,
        vol.Optional(ATTR_LABEL): cv.string,
        vol.Optional(ATTR_ON_ERROR, default=ON_ERROR_RAISE): vol.In(
            [ON_ERROR_RAISE, ON_ERROR_RETURN]
        ),
    }
)


@callback
def async_register_services(hass: HomeAssistant) -> None:
    async def decide(call: ServiceCall) -> ServiceResponse:
        return await _async_decide(hass, call)

    async def extract(call: ServiceCall) -> ServiceResponse:
        return await _async_extract(hass, call)

    hass.services.async_register(
        DOMAIN, SERVICE_DECIDE, decide, DECIDE_SCHEMA, supports_response=SupportsResponse.ONLY
    )
    hass.services.async_register(
        DOMAIN, SERVICE_EXTRACT, extract, EXTRACT_SCHEMA, supports_response=SupportsResponse.ONLY
    )


def _entry(hass: HomeAssistant, call: ServiceCall) -> DecisionModelsConfigEntry:
    """The provider to use: the one named, or the only one there is."""
    entries = hass.config_entries.async_entries(DOMAIN)
    if entry_id := call.data.get(ATTR_CONFIG_ENTRY_ID):
        entries = [entry for entry in entries if entry.entry_id == entry_id]
    loaded = [entry for entry in entries if entry.state is ConfigEntryState.LOADED]
    if not loaded:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="not_set_up"
        )
    if len(loaded) > 1:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="several_accounts"
        )
    return loaded[0]


async def _async_decide(hass: HomeAssistant, call: ServiceCall) -> ServiceResponse:
    entry = _entry(hass, call)
    options = entry.options
    entity_ids: list[str] = call.data[ATTR_ENTITIES]
    allowed = set(options.get(CONF_ALLOWED_ENTITIES, []))
    if refused := sorted(set(entity_ids) - allowed):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entity_not_allowed",
            translation_placeholders={"entities": ", ".join(refused)},
        )
    provider = entry.runtime_data.provider
    model = (
        call.data.get(CONF_MODEL) or options.get(CONF_MODEL) or provider.default_model
    )
    if provider.models is not None and model not in provider.models:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_model",
            translation_placeholders={
                "model": model,
                "models": ", ".join(provider.models),
            },
        )
    state = build_state(hass, entity_ids, call.data.get(ATTR_CONTEXT))
    questions = call.data[ATTR_QUESTIONS]
    band = float(options.get(CONF_UNCERTAIN_BAND, DEFAULT_UNCERTAIN_BAND))
    result = await _async_run(
        entry, lambda timeout: provider.decide(model, state, questions, timeout)
    )
    response: dict[str, Any] = {
        "ok": result["ok"],
        "model": model,
        "answers": {
            key: _decision(answer, band)
            for key, answer in result.get("answers", {}).items()
            if isinstance(answer, dict)
        },
    }
    return _finish(hass, call, SERVICE_DECIDE, response, result)


async def _async_extract(hass: HomeAssistant, call: ServiceCall) -> ServiceResponse:
    entry = _entry(hass, call)
    provider = entry.runtime_data.provider
    if not provider.supports_extract:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="extract_not_supported"
        )
    result = await _async_run(
        entry,
        lambda timeout: provider.extract(
            call.data[ATTR_TEXT],
            call.data[ATTR_FIELDS],
            call.data.get(ATTR_REFERENCE_DATE),
            timeout,
        ),
    )
    answers = {
        key: answer
        for key, answer in result.get("answers", {}).items()
        if isinstance(answer, dict)
    }
    response: dict[str, Any] = {
        "ok": result["ok"],
        "model": provider.extraction_model,
        "values": {key: answer.get("value") for key, answer in answers.items()},
        "answers": answers,
    }
    return _finish(hass, call, SERVICE_EXTRACT, response, result)


async def _async_run(
    entry: DecisionModelsConfigEntry,
    ask: Callable[[float], Awaitable[dict[str, Any]]],
) -> dict[str, Any]:
    """Call the model. A failure comes back as ok = False.

    Whether that becomes an error or is handed to the automation is decided
    in _finish, from the call's on_error field.
    """
    data = entry.runtime_data
    if data.counter.count >= data.daily_limit(entry):
        return {"ok": False, "error": "daily_limit"}
    data.counter.add()
    timeout = float(entry.options.get(CONF_TIMEOUT, DEFAULT_TIMEOUT))
    started = time.monotonic()
    try:
        result = await ask(timeout)
    except ProviderError as err:
        return {"ok": False, "error": str(err)}
    return {
        "ok": True,
        "answers": result["answers"],
        "latency_ms": round((time.monotonic() - started) * 1000),
        "input_tokens": (result.get("usage") or {}).get("input_tokens"),
    }


def _decision(answer: dict[str, Any], band: float) -> dict[str, Any]:
    """Add a plain verdict and an 'uncertain' flag to a model's answer."""
    decided = dict(answer)
    kind = answer.get("type")
    if kind == "noul" and isinstance(answer.get("noul"), (int, float)):
        probability = float(decided.pop("noul"))
        decided["probability"] = probability
        decided["yes"] = probability >= 0.5
        decided["uncertain"] = abs(probability - 0.5) < band
    elif kind == "choice" and isinstance(answer.get("probabilities"), dict):
        top = max((float(p) for p in answer["probabilities"].values()), default=0.0)
        decided["uncertain"] = top < 0.5 + band
    return decided


def _finish(
    hass: HomeAssistant,
    call: ServiceCall,
    action: str,
    response: dict[str, Any],
    result: dict[str, Any],
) -> ServiceResponse:
    for key in ("error", "latency_ms", "input_tokens"):
        if result.get(key) is not None:
            response[key] = result[key]
    if label := call.data.get(ATTR_LABEL):
        response["label"] = label
    # What was decided, without the state that was sent.
    hass.bus.async_fire(EVENT_RESULT, {"action": action, **response}, context=call.context)
    if not response["ok"] and call.data[ATTR_ON_ERROR] == ON_ERROR_RAISE:
        if response["error"] == "daily_limit":
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="daily_limit"
            )
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="call_failed",
            translation_placeholders={"error": response["error"]},
        )
    return response
