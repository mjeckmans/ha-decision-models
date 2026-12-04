"""Facts, preview, periods and test cases through the actions and the options."""

from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.decision_models.const import (
    CONF_ALLOWED_ENTITIES,
    CONF_ENTITY_FACTS,
    CONF_PERIODS,
    DOMAIN,
    EVENT_RESULT,
)
from custom_components.decision_models.history import async_history

from .conftest import CLEF_FLASH_URL

BANDS = {"fresh": 800, "acceptable": 1000, "stale": 1400, "very stale": None}
QUESTIONS = {"needs_air": "Does the air in this room need to be exchanged?"}
YES = {"success": True, "result": {"answers": {"needs_air": {"type": "noul", "noul": 0.9}}}}
HISTORY = "custom_components.decision_models.state.async_history"


def answer(**answers):
    return {"success": True, "result": {"answers": answers}}


async def call(hass, action, **data):
    return await hass.services.async_call(DOMAIN, action, data, blocking=True, return_response=True)


def set_options(hass, entry, **options):
    hass.config_entries.async_update_entry(entry, options={**entry.options, **options})


def co2(hass, value="1250"):
    hass.states.async_set(
        "sensor.co2", value, {"friendly_name": "Bedroom CO2", "unit_of_measurement": "ppm"}
    )


async def past(hass, entity_id, start):
    now = dt_util.now()
    return [(now - timedelta(minutes=70), "1000"), (now - timedelta(minutes=40), "1100")]


async def test_stored_bands_and_a_calls_own_windows_are_sent_as_a_sentence(
    hass, entry, aioclient_mock
):
    set_options(
        hass, entry, **{CONF_ENTITY_FACTS: {"sensor.co2": {"bands": BANDS, "quickly": 100}}}
    )
    co2(hass)
    aioclient_mock.post(CLEF_FLASH_URL, json=YES)

    with patch(HISTORY, side_effect=past) as history:
        response = await call(
            hass,
            "decide",
            entities=[{"entity": "sensor.co2", "change": [30, 60]}],
            questions=QUESTIONS,
        )

    assert response["answers"]["needs_air"]["yes"] is True
    state = aioclient_mock.mock_calls[0][2]["state"]
    assert state["facts"] == [
        "Bedroom CO2: 1250 ppm, stale (1000 to 1400 ppm). "
        "Change: +150 ppm in the last 30 minutes, +250 ppm in the last hour: rising quickly."
    ]
    assert "entities" not in state
    # One look at the history, as far back as the longest window.
    assert history.call_count == 1
    assert dt_util.now() - history.call_args[0][2] >= timedelta(minutes=60)


async def test_facts_as_fields_keeps_the_fields_and_adds_the_facts(hass, entry, aioclient_mock):
    co2(hass, "640")
    aioclient_mock.post(CLEF_FLASH_URL, json=YES)

    await call(
        hass,
        "decide",
        entities=[{"entity": "sensor.co2", "bands": BANDS}],
        facts_as="fields",
        questions=QUESTIONS,
    )

    (described,) = aioclient_mock.mock_calls[0][2]["state"]["entities"]
    assert described["state"] == "640"
    assert described["level"] == "fresh (below 800 ppm)"
    assert "changed_minutes_ago" in described


async def test_a_calls_bands_replace_the_stored_ones(hass, entry, aioclient_mock):
    set_options(hass, entry, **{CONF_ENTITY_FACTS: {"sensor.co2": {"bands": BANDS}}})
    co2(hass, "900")
    response = await call(
        hass,
        "decide",
        preview=True,
        entities=[{"entity": "sensor.co2", "bands": {"low": 500, "high": None}}],
        questions=QUESTIONS,
    )
    assert response["state"]["facts"] == ["Bedroom CO2: 900 ppm, high (500 ppm or more)."]


async def test_without_facts_sentences_are_only_sent_when_asked_for(hass, entry, aioclient_mock):
    co2(hass)
    plain = await call(hass, "decide", preview=True, entities=["sensor.co2"], questions=QUESTIONS)
    assert plain["state"]["entities"][0]["state"] == "1250"
    assert "facts" not in plain["state"]

    text = await call(
        hass, "decide", preview=True, entities="sensor.co2", facts_as="text", questions=QUESTIONS
    )
    assert text["state"]["facts"] == ["Bedroom CO2: 1250 ppm. Last changed less than a minute ago."]


async def test_a_door_reads_as_open_for_so_long(hass, entry, aioclient_mock, freezer):
    set_options(hass, entry, **{CONF_ALLOWED_ENTITIES: ["binary_sensor.door", "sensor.gone"]})
    hass.states.async_set(
        "binary_sensor.door", "on", {"friendly_name": "Front door", "device_class": "door"}
    )
    freezer.tick(timedelta(minutes=12))

    with patch(HISTORY, return_value=[]):
        response = await call(
            hass,
            "decide",
            preview=True,
            entities=[{"entity": "binary_sensor.door", "in_state": True}, "sensor.gone"],
            questions=QUESTIONS,
        )

    assert response["state"]["facts"] == [
        "Front door: open for 12 minutes.",
        "sensor.gone: unknown.",
    ]


async def test_preview_sends_nothing_and_counts_nothing(hass, entry, aioclient_mock):
    co2(hass)
    events = async_capture_events(hass, EVENT_RESULT)

    response = await call(
        hass, "decide", preview=True, entities=["sensor.co2"], context="x", questions=QUESTIONS
    )

    assert response["preview"] is True
    assert response["model"] == "clef-flash"
    assert response["questions"]["needs_air"]["type"] == "noul"
    assert response["state"]["context"] == "x"
    assert aioclient_mock.call_count == 0
    assert entry.runtime_data.counter.count == 0
    assert events == []


async def test_an_entity_given_with_facts_must_be_allowed_too(hass, entry):
    with pytest.raises(ServiceValidationError, match=r"sensor\.other"):
        await call(
            hass,
            "decide",
            entities=[{"entity": "sensor.other", "bands": BANDS}],
            questions=QUESTIONS,
        )


async def test_a_named_period_is_sent_while_it_applies(hass, entry, freezer):
    periods = [{"name": "quiet hours", "from": "23:00", "to": "07:00"}]
    set_options(hass, entry, **{CONF_PERIODS: periods})

    freezer.move_to(dt_util.now().replace(hour=3, minute=10))
    night = await call(hass, "decide", preview=True, questions=QUESTIONS)
    assert night["state"]["periods"] == ["quiet hours (23:00 to 07:00)"]

    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    day = await call(hass, "decide", preview=True, questions=QUESTIONS)
    assert "periods" not in day["state"]


TEST_QUESTIONS = {
    **QUESTIONS,
    "advice": {
        "type": "choice",
        "instructions": "What now?",
        "criteria": {"air": "Air is stale", "nothing": "Air is fine"},
    },
    "urgency": {"type": "score", "instructions": "How urgent?", "criteria": ["No", "Soon", "Now"]},
}


async def test_cases_are_run_and_compared_with_what_they_expect(hass, entry, aioclient_mock):
    set_options(hass, entry, daily_limit=10)
    aioclient_mock.post(
        CLEF_FLASH_URL,
        json=answer(
            needs_air={"type": "noul", "noul": 0.9},
            advice={
                "type": "choice",
                "choice": "air",
                "probabilities": {"air": 0.8, "nothing": 0.2},
            },
            urgency={"type": "score", "score": 1.7},
        ),
    )

    response = await call(
        hass,
        "test",
        context="A bedroom.",
        questions=TEST_QUESTIONS,
        cases=[
            {
                "name": "stale at night",
                "facts": ["Bedroom CO2: 1250 ppm, stale."],
                "time": "Friday 2026-12-04 03:10",
                "periods": "quiet hours (23:00 to 07:00)",
                "context": "The window is closed.",
                "expect": {"needs_air": "yes", "advice": "air", "urgency": {"min": 1.5}},
            },
            {"expect": {"needs_air": False, "advice": "nothing", "urgency": 0}},
            {"name": "level", "expect": {"urgency": 2, "needs_air": True}},
        ],
    )

    assert (response["total"], response["passed"], response["failed"]) == (3, 2, 1)
    assert response["ok"] is True
    first, second, third = response["cases"]
    assert first["passed"] is True
    assert first["answers"]["needs_air"] == {
        "passed": True,
        "expected": "yes",
        "got": "yes",
        "probability": 0.9,
        "uncertain": False,
    }
    assert first["answers"]["advice"]["probability"] == 0.8
    assert second["name"] == "case 2"
    assert second["passed"] is False
    assert second["answers"]["urgency"]["got"] == 1.7
    assert third["passed"] is True

    sent = aioclient_mock.mock_calls[0][2]["state"]
    assert sent == {
        "time": "Friday 2026-12-04 03:10",
        "facts": ["Bedroom CO2: 1250 ppm, stale.", "Time of day: quiet hours (23:00 to 07:00)."],
        "context": ["A bedroom.", "The window is closed."],
    }
    assert aioclient_mock.mock_calls[1][2]["state"]["context"] == "A bedroom."
    assert entry.runtime_data.counter.count == 3


async def test_a_case_whose_call_fails_or_answers_oddly_does_not_pass(hass, entry, aioclient_mock):
    aioclient_mock.post(CLEF_FLASH_URL, json=answer(needs_air={"type": "score", "score": 1}))
    odd = await call(
        hass,
        "test",
        questions=TEST_QUESTIONS,
        cases=[{"expect": {"needs_air": "yes", "advice": "air", "urgency": {"max": 1}}}],
    )
    assert odd["cases"][0]["answers"]["needs_air"]["got"] is None
    assert odd["cases"][0]["answers"]["advice"]["got"] is None
    assert odd["cases"][0]["answers"]["urgency"]["got"] is None
    assert odd["passed"] == 0

    aioclient_mock.clear_requests()
    aioclient_mock.post(CLEF_FLASH_URL, status=500, json={"errors": [{"message": "down"}]})
    failed = await call(
        hass, "test", questions=QUESTIONS, cases=[{"expect": {"needs_air": "no"}}] * 3
    )
    assert failed["ok"] is False
    assert failed["cases"][0]["error"] == "down"
    # The entry allows three calls a day; one was used above.
    assert failed["cases"][2]["error"] == "daily_limit"


async def test_a_case_cannot_expect_an_answer_to_a_question_not_asked(hass, entry):
    with pytest.raises(ServiceValidationError, match="other"):
        await call(hass, "test", questions=QUESTIONS, cases=[{"expect": {"other": "yes"}}])
    with pytest.raises(Exception, match="expect yes or no"):
        await call(hass, "test", questions=QUESTIONS, cases=[{"expect": {"needs_air": [1]}}])


async def configure(hass, entry, **readings):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ALLOWED_ENTITIES: ["sensor.co2"],
            "model": "clef-flash",
            "readings": readings,
            "limits": {"daily_limit": 3, "timeout": 10, "uncertain_band": 15},
        },
    )


async def test_options_store_checked_facts_and_periods(hass, entry):
    # The form leaves the highest band's limit out.
    bands = [
        {"name": name} if limit is None else {"name": name, "up_to": limit}
        for name, limit in BANDS.items()
    ]
    result = await configure(
        hass,
        entry,
        **{
            CONF_ENTITY_FACTS: [{"entity": "sensor.co2", "bands": bands, "quickly": 100}],
            CONF_PERIODS: [{"name": "quiet hours", "from": "23:00:00", "to": "07:00:00"}],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_ENTITY_FACTS]["sensor.co2"]["bands"]["very stale"] is None
    assert entry.options[CONF_PERIODS] == [{"name": "quiet hours", "from": "23:00", "to": "07:00"}]

    result = await configure(hass, entry)
    assert CONF_ENTITY_FACTS not in entry.options
    assert CONF_PERIODS not in entry.options


@pytest.mark.parametrize(
    ("readings", "error"),
    [
        (
            {CONF_ENTITY_FACTS: [{"entity": "sensor.co2", "bands": [{"name": "a", "up_to": 1}]}]},
            "invalid_entity_facts",
        ),
        (
            {
                CONF_ENTITY_FACTS: [
                    {"entity": "sensor.co2", "step": 1},
                    {"entity": "sensor.co2", "step": 2},
                ]
            },
            "invalid_entity_facts",
        ),
        ({CONF_ENTITY_FACTS: [{"entity": "sensor.x", "quickly": 1}]}, "facts_entity_not_allowed"),
        (
            {CONF_PERIODS: [{"name": "", "from": "23:00:00", "to": "07:00:00"}]},
            "invalid_periods",
        ),
    ],
)
async def test_options_that_make_no_sense_are_shown_as_errors(hass, entry, readings, error):
    result = await configure(hass, entry, **readings)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}
    assert result["description_placeholders"]["problem"]


async def test_without_the_recorder_there_is_no_history(hass):
    assert await async_history(hass, "sensor.co2", dt_util.now()) == []
