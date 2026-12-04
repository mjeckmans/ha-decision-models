"""Clear cases settled by rules before the model is asked."""

import pytest
import voluptuous as vol
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.decision_models import rules
from custom_components.decision_models.const import DOMAIN, EVENT_RESULT

from .conftest import CLEF_FLASH_URL

BANDS = {"fresh": 800.0, "acceptable": 1000.0, "stale": 1400.0, "very stale": None}
SPEC = {"entity": "sensor.co2", "bands": BANDS}
YES_NO = {"type": "noul", "instructions": "Air?"}
CHOICE = {"type": "choice", "instructions": "What?", "criteria": {"leave": "x", "open": "y"}}
SCORE = {"type": "score", "instructions": "How?", "criteria": ["none", "soon", "now"]}
QUESTIONS = {"needs_air": YES_NO, "action": CHOICE, "urgency": SCORE}


def parsed(*given):
    return rules.RULES_SCHEMA(list(given))


def settle(given, state="700", periods=(), **described):
    return rules.settle(
        parsed(*given), [SPEC], [{"name": "CO2", "state": state, **described}], periods, QUESTIONS
    )


# ------------------------------------------------------------ pure parts


def test_a_band_settles_each_kind_of_question():
    fresh = {
        "name": "fresh air",
        "when": {"entity": "sensor.co2", "band": "fresh"},
        "answers": {"needs_air": False, "action": "leave", "urgency": 0},
    }
    assert settle([fresh]) == {
        "needs_air": {
            "type": "noul",
            "uncertain": False,
            "certainty": 1.0,
            "by_rule": "fresh air",
            "probability": 0.0,
            "yes": False,
        },
        "action": {
            "type": "choice",
            "uncertain": False,
            "certainty": 1.0,
            "by_rule": "fresh air",
            "choice": "leave",
            "probabilities": {"leave": 1.0, "open": 0.0},
        },
        "urgency": {
            "type": "score",
            "uncertain": False,
            "certainty": 1.0,
            "by_rule": "fresh air",
            "score": 0,
            "level": 0,
            "level_name": "none",
            "probabilities": {"0": 1.0, "1": 0.0, "2": 0.0},
        },
    }
    assert settle([fresh], state="1250") == {}


def test_limits_states_trends_and_periods():
    def one(when, **kwargs):
        return bool(settle([{"when": when, "answers": {"needs_air": True}}], **kwargs))

    assert one({"entity": "sensor.co2", "above": 1500}, state="1600")
    assert not one({"entity": "sensor.co2", "above": 1500}, state="1500")
    assert one({"entity": "sensor.co2", "below": 500}, state="450")
    assert one({"entity": "sensor.co2", "state": ["open", "tilted"]}, state="open")
    assert not one({"entity": "sensor.co2", "state": "open"}, state="closed")
    assert one({"entity": "sensor.co2", "trend": "falling quickly"}, trend="falling quickly")
    assert not one({"entity": "sensor.co2", "trend": "falling quickly"}, trend="steady")
    assert one({"period": "night"}, periods=["night (23:00 to 07:00)"])
    assert one({"period": "night"}, periods=["night"])
    assert not one({"period": "night"}, periods=["nightshift (01:00 to 02:00)"])
    # Several conditions must all hold.
    both = [{"entity": "sensor.co2", "band": "stale"}, {"period": "night"}]
    assert one(both, state="1250", periods=["night (23:00 to 07:00)"])
    assert not one(both, state="1250")


def test_a_missing_reading_settles_nothing():
    assert (
        settle(
            [{"when": {"entity": "sensor.co2", "band": "fresh"}, "answers": {"needs_air": False}}],
            state="unavailable",
        )
        == {}
    )


def test_the_first_rule_that_holds_answers_and_later_ones_fill_in():
    first = {"when": {"entity": "sensor.co2", "below": 800}, "answers": {"needs_air": False}}
    second = {
        "when": {"entity": "sensor.co2", "below": 900},
        "answers": {"needs_air": True, "urgency": 1},
    }
    settled = settle([first, second])
    assert settled["needs_air"]["yes"] is False
    assert settled["needs_air"]["by_rule"] == "rule 1"
    assert settled["urgency"]["by_rule"] == "rule 2"


@pytest.mark.parametrize(
    "bad",
    [
        {"when": {"band": "fresh"}, "answers": {"needs_air": False}},
        {"when": {"entity": "sensor.co2"}, "answers": {"needs_air": False}},
        {"when": {"entity": "sensor.co2", "band": "fresh"}, "answers": {}},
        {"when": [], "answers": {"needs_air": False}},
    ],
)
def test_a_malformed_rule_is_refused(bad):
    with pytest.raises(vol.Invalid):
        parsed(bad)


@pytest.mark.parametrize(
    ("when", "answers", "problem"),
    [
        ({"entity": "sensor.other", "above": 1}, {"needs_air": True}, "not among"),
        ({"entity": "sensor.co2", "band": "smelly"}, {"needs_air": True}, "no band 'smelly'"),
        ({"entity": "sensor.co2", "above": 1}, {"nothing": True}, "no question 'nothing'"),
        ({"entity": "sensor.co2", "above": 1}, {"needs_air": "maybe"}, "yes or no"),
        ({"entity": "sensor.co2", "above": 1}, {"action": "run"}, "no option 'run'"),
        ({"entity": "sensor.co2", "above": 1}, {"urgency": 3}, "scored from 0 to 2"),
        ({"entity": "sensor.co2", "above": 1}, {"urgency": True}, "scored from 0 to 2"),
    ],
)
def test_a_rule_that_does_not_fit_the_call_says_why(when, answers, problem):
    with pytest.raises(rules.RuleProblem, match=problem):
        rules.check(parsed({"when": when, "answers": answers}), [SPEC], QUESTIONS)


def test_a_band_rule_needs_bands():
    with pytest.raises(rules.RuleProblem, match="has no bands"):
        rules.check(
            parsed(
                {"when": {"entity": "sensor.co2", "band": "fresh"}, "answers": {"needs_air": 1}}
            ),
            [{"entity": "sensor.co2"}],
            QUESTIONS,
        )


# -------------------------------------------------------- through the action

ASK = {"needs_air": "Does the air in this room need to be exchanged?"}
YES = {"success": True, "result": {"answers": {"needs_air": {"type": "noul", "noul": 0.9}}}}
RULES = [
    {
        "name": "fresh",
        "when": {"entity": "sensor.co2", "band": "fresh"},
        "answers": {"needs_air": False},
    },
    {
        "name": "very stale",
        "when": {"entity": "sensor.co2", "band": "very stale"},
        "answers": {"needs_air": True},
    },
]


async def call(hass, **data):
    return await hass.services.async_call(
        DOMAIN, "decide", data, blocking=True, return_response=True
    )


def co2(hass, value):
    hass.states.async_set(
        "sensor.co2", value, {"friendly_name": "Bedroom CO2", "unit_of_measurement": "ppm"}
    )


async def test_a_clear_case_is_answered_without_a_call(hass, entry, aioclient_mock):
    aioclient_mock.post(CLEF_FLASH_URL, json=YES)
    events = async_capture_events(hass, EVENT_RESULT)
    watched = {"entities": [SPEC], "questions": ASK, "rules": RULES, "label": "air"}

    co2(hass, "700")
    fresh = await call(hass, **watched)
    assert fresh["decided_by"] == "rules"
    assert fresh["answers"]["needs_air"]["yes"] is False
    assert fresh["answers"]["needs_air"]["by_rule"] == "fresh"
    assert aioclient_mock.call_count == 0
    assert entry.runtime_data.counter.count == 0
    await hass.async_block_till_done()
    assert events[0].data["answers"]["needs_air"]["by_rule"] == "fresh"

    co2(hass, "1250")
    between = await call(hass, **watched)
    assert between["decided_by"] == "model"
    assert between["answers"]["needs_air"]["probability"] == 0.9
    assert aioclient_mock.call_count == 1

    co2(hass, "1500")
    stale = await call(hass, **watched)
    assert stale["answers"]["needs_air"] == {
        "type": "noul",
        "uncertain": False,
        "certainty": 1.0,
        "by_rule": "very stale",
        "probability": 1.0,
        "yes": True,
    }
    assert aioclient_mock.call_count == 1


async def test_the_model_gets_only_what_the_rules_leave_open(hass, entry, aioclient_mock):
    aioclient_mock.post(
        CLEF_FLASH_URL,
        json={"success": True, "result": {"answers": {"tell": {"type": "noul", "noul": 0.2}}}},
    )
    co2(hass, "700")
    questions = {**ASK, "tell": "Should the people here be told?"}
    answer = await call(hass, entities=[SPEC], questions=questions, rules=RULES)
    assert answer["decided_by"] == "model and rules"
    assert list(answer["answers"]) == ["needs_air", "tell"]
    assert answer["answers"]["tell"]["yes"] is False
    sent = aioclient_mock.mock_calls[0][2]
    assert list(sent["questions"]) == ["tell"]

    preview = await call(hass, entities=[SPEC], questions=questions, rules=RULES, preview=True)
    assert list(preview["questions"]) == ["tell"]
    assert preview["settled_by_rules"]["needs_air"]["by_rule"] == "fresh"


async def test_rules_and_only_when_changed_work_together(hass, entry, aioclient_mock):
    aioclient_mock.post(CLEF_FLASH_URL, json=YES)
    events = async_capture_events(hass, EVENT_RESULT)
    watched = {
        "entities": [SPEC],
        "questions": ASK,
        "rules": RULES,
        "label": "air",
        "only_when_changed": True,
    }
    co2(hass, "700")
    assert (await call(hass, **watched))["decided_by"] == "rules"
    co2(hass, "710")
    again = await call(hass, **watched)
    assert again["skipped"] is True
    assert again["answers"]["needs_air"]["by_rule"] == "fresh"
    await hass.async_block_till_done()
    assert len(events) == 1


async def test_a_rule_that_does_not_fit_is_refused(hass, entry):
    co2(hass, "700")
    with pytest.raises(ServiceValidationError) as refused:
        await call(
            hass,
            entities=[SPEC],
            questions=ASK,
            rules=[
                {"when": {"entity": "sensor.co2", "band": "smelly"}, "answers": {"needs_air": 1}}
            ],
        )
    assert refused.value.translation_key == "invalid_rule"


async def test_a_failed_call_returns_no_half_answer(hass, entry, aioclient_mock):
    aioclient_mock.post(CLEF_FLASH_URL, status=500)
    co2(hass, "700")
    questions = {**ASK, "tell": "Should the people here be told?"}
    answer = await call(hass, entities=[SPEC], questions=questions, rules=RULES, on_error="return")
    assert answer["ok"] is False
    assert answer["answers"] == {}


@pytest.mark.parametrize(
    ("given", "yes"),
    [("yes", True), ("No", False), (" true ", True), ("false", False), (True, True)],
)
def test_a_yes_no_answer_may_be_written_as_a_word(given, yes) -> None:
    """A caller sending JSON writes "no" where YAML would have made it false."""
    answer = rules._answer("q", {"type": "noul"}, given, "rule 1")
    assert answer["yes"] is yes
    assert answer["probability"] == (1.0 if yes else 0.0)


def test_a_rule_from_a_form_row_answers_the_one_question():
    """Rows leave fields empty and give `answer` for the call's only question."""
    row = {
        "name": "fresh air",
        "when": [{"entity": "sensor.co2", "band": "fresh", "state": "", "trend": []}],
        "answer": "no",
    }
    only = {"what": YES_NO}
    settled = rules.settle(parsed(row), [SPEC], [{"name": "CO2", "state": "700"}], (), only)
    assert settled["what"]["yes"] is False
    # With a question called `answer` among several, that is the one meant.
    several = {"answer": SCORE, "other": YES_NO}
    scored = rules.settle(
        parsed({**row, "answer": 2.0}), [SPEC], [{"name": "CO2", "state": "700"}], (), several
    )
    assert scored["answer"]["score"] == 2
    assert scored["answer"]["level_name"] == "now"
    assert scored["answer"]["by_rule"] == "fresh air"
    with pytest.raises(vol.Invalid, match="needs an answer"):
        parsed({"when": {"period": "night"}})


def test_questions_can_be_given_as_rows():
    from custom_components.decision_models.services import QUESTIONS_SCHEMA

    rows = [
        {"name": "urgency", "type": "score", "question": "How urgent?", "levels": ["no", "soon"]},
        {
            "name": "action",
            "type": "choice",
            "question": "What?",
            "options": [{"name": "open", "description": "Open it."}, {"name": "leave"}],
        },
        {"name": "needs_air", "question": "Air?"},
    ]
    questions = QUESTIONS_SCHEMA(rows)
    assert questions["urgency"]["criteria"] == ["no", "soon"]
    assert questions["action"]["criteria"] == {"open": "Open it.", "leave": ""}
    assert questions["needs_air"] == {"type": "noul", "instructions": "Air?"}
    with pytest.raises(vol.Invalid, match="needs a name"):
        QUESTIONS_SCHEMA([{"question": "Air?"}])
