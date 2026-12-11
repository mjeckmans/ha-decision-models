"""The decide, extract, test and pace actions."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import timedelta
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
from homeassistant.util import dt as dt_util

from . import change, rules
from .const import (
    ATTR_ASK_AGAIN_AFTER,
    ATTR_CASES,
    ATTR_CONFIG_ENTRY_ID,
    ATTR_CONTEXT,
    ATTR_ENTITIES,
    ATTR_FACTS_AS,
    ATTR_FIELDS,
    ATTR_LABEL,
    ATTR_ON_ERROR,
    ATTR_ONLY_WHEN_CHANGED,
    ATTR_PREVIEW,
    ATTR_QUESTIONS,
    ATTR_REFERENCE_DATE,
    ATTR_RULES,
    ATTR_TEXT,
    CONF_ALLOWED_ENTITIES,
    CONF_ENTITY_FACTS,
    CONF_MODEL,
    CONF_PERIODS,
    CONF_TIMEOUT,
    CONF_UNCERTAIN_BAND,
    DEFAULT_TIMEOUT,
    DEFAULT_UNCERTAIN_BAND,
    DOMAIN,
    EVENT_RESULT,
    MAX_CASES,
    MAX_QUESTIONS,
    ON_ERROR_RAISE,
    ON_ERROR_RETURN,
    TYPE_CHOICE,
    TYPE_NOUL,
    TYPE_SCORE,
)
from .facts import SPEC_ATTRIBUTE, SPEC_ENTITY, call_facts_schema, validate_period
from .pace import pace_memory
from .providers import ProviderError
from .state import FORM_FIELDS, FORM_TEXT, async_build, period_sentence

if TYPE_CHECKING:
    from . import DecisionModelsConfigEntry

SERVICE_DECIDE = "decide"
SERVICE_EXTRACT = "extract"
SERVICE_TEST = "test"
SERVICE_PACE = "pace"
ATTR_MINUTES = "minutes"
ATTR_MARK = "mark"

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


def _entity(value: Any) -> dict[str, Any]:
    """One entity to look at: its id, or its id with facts for this call."""
    if isinstance(value, dict):
        return call_facts_schema(cv.entity_id)(value)
    return {SPEC_ENTITY: cv.entity_id(value)}


def _entities(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, str):
        return [{SPEC_ENTITY: entity_id} for entity_id in cv.entity_ids(value)]
    return [_entity(item) for item in cv.ensure_list(value)]


def _questions_by_name(value: Any) -> Any:
    """Questions given as rows (name, type, question, options or levels), by name."""
    if not isinstance(value, list):
        return value
    by_name: dict[str, Any] = {}
    for row in value:
        if not isinstance(row, Mapping) or not str(row.get("name") or "").strip():
            raise vol.Invalid("a question row needs a name")
        question: dict[str, Any] = {"type": row.get("type") or "noul"}
        if words := row.get("question") or row.get("instructions"):
            question["instructions"] = words
        # A form gives both lists; the kind of answer says which one counts.
        kind = question["type"]
        if kind == TYPE_CHOICE and (options := row.get("options")):
            question["criteria"] = {
                str(one["name"]).strip(): str(one.get("description") or "").strip()
                for one in options
            }
        elif kind == TYPE_SCORE and (levels := row.get("levels")):
            question["criteria"] = [str(level) for level in levels]
        elif kind != TYPE_NOUL and row.get("criteria"):
            question["criteria"] = row["criteria"]
        by_name[str(row["name"]).strip()] = question
    return by_name


QUESTIONS_SCHEMA = vol.All(
    _questions_by_name, {cv.string: _question}, vol.Length(min=1, max=MAX_QUESTIONS)
)
CONTEXT_SCHEMA = vol.Any(cv.string, dict, list)


def _minutes(value: Any) -> int:
    """Minutes as a number, or as a duration field gives them (days, hours, minutes)."""
    if isinstance(value, Mapping):
        return int(
            int(value.get("days") or 0) * 1440
            + int(value.get("hours") or 0) * 60
            + int(value.get("minutes") or 0)
            + int(value.get("seconds") or 0) // 60
        )
    return int(value)


DECIDE_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Optional(ATTR_ENTITIES, default=list): _entities,
        vol.Optional(ATTR_CONTEXT): CONTEXT_SCHEMA,
        vol.Required(ATTR_QUESTIONS): QUESTIONS_SCHEMA,
        vol.Optional(ATTR_FACTS_AS): vol.In([FORM_TEXT, FORM_FIELDS]),
        vol.Optional(ATTR_PREVIEW, default=False): cv.boolean,
        vol.Optional(ATTR_ONLY_WHEN_CHANGED, default=False): cv.boolean,
        vol.Optional(ATTR_ASK_AGAIN_AFTER): vol.All(_minutes, vol.Range(min=1)),
        vol.Optional(ATTR_RULES, default=list): rules.RULES_SCHEMA,
        vol.Optional(CONF_PERIODS): vol.All(cv.ensure_list, [validate_period]),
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


def _expectation(value: Any) -> Any:
    """What a test case expects of one question.

    yes or no; the name of a choice; or for a score a level, or a lowest and
    a highest: {"min": 1, "max": 2}.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return {"min": float(value) - 0.5, "max": float(value) + 0.5}
    if isinstance(value, str):
        return {"yes": True, "no": False}.get(value.strip().lower(), value)
    if isinstance(value, dict) and value and set(value) <= {"min", "max"}:
        return {key: vol.Coerce(float)(limit) for key, limit in value.items()}
    raise vol.Invalid("expect yes or no, an option's name, a level, or min and max")


CASE_SCHEMA = vol.Schema(
    {
        vol.Optional("name"): cv.string,
        vol.Optional(ATTR_CONTEXT): CONTEXT_SCHEMA,
        vol.Optional("facts"): vol.All(cv.ensure_list, [cv.string]),
        vol.Optional("time"): cv.string,
        vol.Optional("periods"): vol.All(cv.ensure_list, [cv.string]),
        vol.Required("expect"): vol.All({cv.string: _expectation}, vol.Length(min=1)),
    }
)

TEST_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Optional(ATTR_CONTEXT): CONTEXT_SCHEMA,
        vol.Required(ATTR_QUESTIONS): QUESTIONS_SCHEMA,
        vol.Required(ATTR_CASES): vol.All([CASE_SCHEMA], vol.Length(min=1, max=MAX_CASES)),
        vol.Optional(CONF_MODEL): cv.string,
    }
)

PACE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_LABEL): cv.string,
        vol.Required(ATTR_MINUTES): vol.All(_minutes, vol.Range(min=0)),
        vol.Optional(ATTR_MARK, default=True): cv.boolean,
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

    async def test(call: ServiceCall) -> ServiceResponse:
        return await _async_test(hass, call)

    hass.services.async_register(
        DOMAIN, SERVICE_TEST, test, TEST_SCHEMA, supports_response=SupportsResponse.ONLY
    )

    @callback
    def pace(call: ServiceCall) -> ServiceResponse:
        return _pace(hass, call)

    hass.services.async_register(
        DOMAIN, SERVICE_PACE, pace, PACE_SCHEMA, supports_response=SupportsResponse.ONLY
    )


def _pace(hass: HomeAssistant, call: ServiceCall) -> ServiceResponse:
    """Whether something may happen now: at most once per stretch of time per label.

    Looking and marking are one step, so two callers at the same moment cannot
    both be let through. Kept in Home Assistant's storage, so a restart does
    not clear it (pace.py).
    """
    memory = pace_memory(hass)
    label = call.data[ATTR_LABEL]
    now = dt_util.utcnow()
    before = memory.last.get(label)
    since = None if before is None else (now - before).total_seconds() / 60
    clear = since is None or since >= call.data[ATTR_MINUTES]
    if clear and call.data[ATTR_MARK]:
        memory.mark(label, now)
    return {
        "allowed": clear,
        "minutes_since": None if since is None else round(since, 1),
        "wait_minutes": 0 if clear else round(call.data[ATTR_MINUTES] - since, 1),
    }


def _entry(hass: HomeAssistant, call: ServiceCall) -> DecisionModelsConfigEntry:
    """The provider to use: the one named, or the only one there is."""
    # Every provider that is set up counts, also one that is not running right
    # now: a call that names none must never fall through to another provider
    # because the intended one happens to be unavailable.
    entries = [
        entry for entry in hass.config_entries.async_entries(DOMAIN) if entry.disabled_by is None
    ]
    if entry_id := call.data.get(ATTR_CONFIG_ENTRY_ID):
        entries = [entry for entry in entries if entry.entry_id == entry_id]
    elif len(entries) > 1:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="several_accounts")
    if not entries or entries[0].state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_set_up")
    return entries[0]


def _model(entry: DecisionModelsConfigEntry, call: ServiceCall) -> str:
    """The model to ask: the call's, the options', or the provider's own."""
    provider = entry.runtime_data.provider
    model = call.data.get(CONF_MODEL) or entry.options.get(CONF_MODEL) or provider.default_model
    if provider.models is not None and model not in provider.models:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_model",
            translation_placeholders={
                "model": model,
                "models": ", ".join(provider.models),
            },
        )
    return model


async def _async_decide(hass: HomeAssistant, call: ServiceCall) -> ServiceResponse:
    entry = _entry(hass, call)
    options = entry.options
    allowed = set(options.get(CONF_ALLOWED_ENTITIES, []))
    stored = options.get(CONF_ENTITY_FACTS) or {}
    # What is stored with an entity (its bands) applies wherever it is used;
    # what the call says for itself comes on top.
    # A row about an attribute is another reading: the entity's own bands
    # do not fit it.
    specs = [
        spec if spec.get(SPEC_ATTRIBUTE) else {**stored.get(spec[SPEC_ENTITY], {}), **spec}
        for spec in call.data[ATTR_ENTITIES]
    ]
    if refused := sorted({spec[SPEC_ENTITY] for spec in specs} - allowed):
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entity_not_allowed",
            translation_placeholders={"entities": ", ".join(refused)},
        )
    provider = entry.runtime_data.provider
    model = _model(entry, call)
    state, described, active = await async_build(
        hass,
        specs,
        call.data.get(ATTR_CONTEXT),
        # A decision's own periods replace the ones stored in the options;
        # an empty list (a blueprint's unset input) counts as none given.
        periods=call.data.get(CONF_PERIODS) or options.get(CONF_PERIODS) or (),
        form=call.data.get(ATTR_FACTS_AS),
    )
    questions = call.data[ATTR_QUESTIONS]

    # Clear cases are settled by the call's own rules; the model gets the rest.
    given_rules = call.data[ATTR_RULES]
    settled = _settled(given_rules, specs, described, active, questions)
    open_questions = {name: one for name, one in questions.items() if name not in settled}

    # Asking only when what the facts say has changed since the last answer.
    watch = call.data[ATTR_ONLY_WHEN_CHANGED]
    asked = entry.runtime_data.asked
    key = call.data.get(ATTR_LABEL) or change.digest(
        [sorted(spec[SPEC_ENTITY] for spec in specs), questions]
    )
    last = asked.get(key)
    snapshot = change.snapshot(
        specs,
        described,
        periods=active,
        context=state.get("context"),
        questions=questions,
        model=model,
    )
    why = _why(last, snapshot, specs, settled, call.data.get(ATTR_ASK_AGAIN_AFTER))

    if call.data[ATTR_PREVIEW]:
        # Exactly what would be sent. Nothing leaves, nothing is counted.
        preview: dict[str, Any] = {
            "ok": True,
            "preview": True,
            "model": model,
            "state": state,
            "questions": open_questions,
        }
        if given_rules:
            preview["settled_by_rules"] = settled
        if watch:
            preview.update(
                would_ask=bool(why), because=why, watching=change.watching(specs, snapshot)
            )
        return preview
    if watch and last and not why:
        # Nothing a model could weigh differently: the last answer stands.
        # Nothing is sent, counted or announced as a new result.
        skipped: dict[str, Any] = {
            "ok": True,
            "skipped": True,
            "model": last["model"],
            "answers": last["answers"],
            "asked_at": last["at"].isoformat(),
        }
        if label := call.data.get(ATTR_LABEL):
            skipped["label"] = label
        return skipped

    band = float(options.get(CONF_UNCERTAIN_BAND, DEFAULT_UNCERTAIN_BAND))
    if open_questions:
        result = await _async_run(
            entry, lambda timeout: provider.decide(model, state, open_questions, timeout)
        )
    else:
        # Every question was a clear case: nothing is sent or counted.
        result = {"ok": True}
    decided = {**_decisions(result, band, questions), **settled} if result["ok"] else {}
    response: dict[str, Any] = {
        "ok": result["ok"],
        "model": model,
        "answers": {name: decided[name] for name in questions if name in decided},
    }
    if given_rules:
        response["decided_by"] = (
            "rules" if not open_questions else "model and rules" if settled else "model"
        )
    if watch:
        response["asked_because"] = why
        if result["ok"]:
            asked[key] = {
                "snapshot": snapshot,
                "answers": response["answers"],
                "settled": settled,
                "model": model,
                "at": dt_util.utcnow(),
            }
    return _finish(hass, call, SERVICE_DECIDE, response, result)


def _why(
    last: dict[str, Any] | None,
    snapshot: dict[str, Any],
    specs: list[dict[str, Any]],
    settled: dict[str, dict[str, Any]],
    minutes: int | None,
) -> list[str]:
    """Why to ask again; empty when the last answer still stands."""
    why = change.reasons(last["snapshot"] if last else None, snapshot, specs)
    if not last or why:
        return why
    if settled != last["settled"]:
        # A rule can turn on a limit that no band, step or word marks.
        return ["a rule now answers differently"]
    if minutes and dt_util.utcnow() - last["at"] >= timedelta(minutes=minutes):
        return [f"last asked more than {minutes} minutes ago"]
    return []


def _settled(
    given: list[dict[str, Any]],
    specs: list[dict[str, Any]],
    described: list[dict[str, Any]],
    periods: Any,
    questions: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """What the call's rules answer outright; a rule that does not fit is refused."""
    try:
        rules.check(given, specs, questions)
    except rules.RuleProblem as err:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="invalid_rule",
            translation_placeholders={"problem": str(err)},
        ) from err
    return rules.settle(given, specs, described, periods, questions)


def _decisions(result: dict[str, Any], band: float, questions: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: _decision(answer, band, questions.get(key) or {})
        for key, answer in result.get("answers", {}).items()
        if isinstance(answer, dict)
    }


async def _async_test(hass: HomeAssistant, call: ServiceCall) -> ServiceResponse:
    """Run made-up cases through the questions and say which met their expectation.

    A case never reads an entity: it carries its own facts, time and context,
    in the places a real call puts them. Each case is one call to the model.
    """
    entry = _entry(hass, call)
    provider = entry.runtime_data.provider
    model = _model(entry, call)
    questions = call.data[ATTR_QUESTIONS]
    for case in call.data[ATTR_CASES]:
        if unknown := sorted(set(case["expect"]) - set(questions)):
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_question",
                translation_placeholders={"questions": ", ".join(unknown)},
            )
    band = float(entry.options.get(CONF_UNCERTAIN_BAND, DEFAULT_UNCERTAIN_BAND))
    shared = call.data.get(ATTR_CONTEXT)
    cases: list[dict[str, Any]] = []
    for index, case in enumerate(call.data[ATTR_CASES], start=1):
        state: dict[str, Any] = {
            "time": case.get("time") or dt_util.now().strftime("%A %Y-%m-%d %H:%M")
        }
        # A case's periods go where a real call puts them: among the facts.
        if facts := [*case.get("facts", ()), *map(period_sentence, case.get("periods", ()))]:
            state["facts"] = facts
        context = [part for part in (shared, case.get(ATTR_CONTEXT)) if part not in (None, "", [])]
        if context:
            state["context"] = context[0] if len(context) == 1 else context
        result = await _async_run(
            entry,
            lambda timeout, state=state: provider.decide(model, state, questions, timeout),
        )
        report: dict[str, Any] = {"name": case.get("name") or f"case {index}"}
        if not result["ok"]:
            report.update(passed=False, error=result["error"])
        else:
            answers = _decisions(result, band, questions)
            report["answers"] = {
                name: _compare(expected, answers.get(name) or {})
                for name, expected in case["expect"].items()
            }
            report["passed"] = all(answer["passed"] for answer in report["answers"].values())
        cases.append(report)
    passed = sum(case["passed"] for case in cases)
    return {
        "ok": all("error" not in case for case in cases),
        "model": model,
        "total": len(cases),
        "passed": passed,
        "failed": len(cases) - passed,
        "cases": cases,
    }


def _compare(expected: Any, answer: dict[str, Any]) -> dict[str, Any]:
    """One answer next to what was expected of it."""
    compared: dict[str, Any] = {"passed": False}
    if isinstance(expected, bool):
        compared["expected"] = "yes" if expected else "no"
        if "yes" in answer:
            compared["got"] = "yes" if answer["yes"] else "no"
            compared["probability"] = round(answer["probability"], 3)
            compared["uncertain"] = answer["uncertain"]
            compared["passed"] = answer["yes"] is expected
    elif isinstance(expected, str):
        compared["expected"] = expected
        if "choice" in answer:
            compared["got"] = answer["choice"]
            probability = (answer.get("probabilities") or {}).get(answer["choice"])
            if probability is not None:
                compared["probability"] = round(float(probability), 3)
            compared["passed"] = answer["choice"] == expected
    else:
        compared["expected"] = expected
        if isinstance(answer.get("score"), (int, float)):
            score = float(answer["score"])
            compared["got"] = round(score, 2)
            low = expected.get("min", float("-inf"))
            compared["passed"] = low <= score <= expected.get("max", float("inf"))
    if "got" not in compared:
        compared["got"] = None
    return compared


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
        key: answer for key, answer in result.get("answers", {}).items() if isinstance(answer, dict)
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


def _decision(answer: dict[str, Any], band: float, question: Mapping[str, Any]) -> dict[str, Any]:
    """Add a plain verdict to a model's answer, whatever its kind.

    Every answer gets `certainty` (the probability of the verdict itself: of
    yes or no as answered, of the chosen option, of the level the score
    rounds to) and `uncertain`. A score also gets its whole `level` and that
    level's text, so that what acts on it need not round.
    """
    decided = dict(answer)
    kind = answer.get("type")
    probabilities = answer.get("probabilities")
    if kind == "noul" and isinstance(answer.get("noul"), (int, float)):
        probability = float(decided.pop("noul"))
        decided["probability"] = probability
        decided["yes"] = probability >= 0.5
        decided["certainty"] = max(probability, 1 - probability)
        decided["uncertain"] = abs(probability - 0.5) < band
    elif kind == "choice" and isinstance(probabilities, dict):
        top = max((float(p) for p in probabilities.values()), default=0.0)
        decided["uncertain"] = top < 0.5 + band
        if (chosen := probabilities.get(answer.get("choice"))) is not None:
            decided["certainty"] = float(chosen)
    elif kind == "score" and isinstance(answer.get("score"), (int, float)):
        levels = question.get("criteria")
        highest = len(levels) - 1 if isinstance(levels, list) and levels else None
        level = max(int(float(answer["score"]) + 0.5), 0)
        if highest is not None:
            level = min(level, highest)
            decided["level_name"] = str(levels[level])
        decided["level"] = level
        decided["uncertain"] = False
        # A score is an average: 1.0 can be "surely 1" or "half 0, half 2".
        if isinstance(probabilities, dict) and str(level) in probabilities:
            decided["certainty"] = float(probabilities[str(level)])
            decided["uncertain"] = decided["certainty"] < 0.5 + band
    return decided


EVENT_FIELDS = ("ok", "label", "model", "decided_by", "error", "latency_ms", "input_tokens")


def _event_data(action: str, response: dict[str, Any]) -> dict[str, Any]:
    """What a result event carries. Events are kept by the recorder.

    A decision's answers are judgements, so they go along. Left out on
    purpose: the state that was sent, why a call was asked again (that
    names readings and states), and what an extraction read from a text
    (only the names of its fields go along).
    """
    data: dict[str, Any] = {"action": action}
    data.update({key: response[key] for key in EVENT_FIELDS if key in response})
    if action == SERVICE_DECIDE:
        data["answers"] = response["answers"]
    else:
        data["fields"] = sorted(response["answers"])
    return data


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
    hass.bus.async_fire(EVENT_RESULT, _event_data(action, response), context=call.context)
    if not response["ok"] and call.data[ATTR_ON_ERROR] == ON_ERROR_RAISE:
        if response["error"] == "daily_limit":
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="daily_limit")
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="call_failed",
            translation_placeholders={"error": response["error"]},
        )
    return response
