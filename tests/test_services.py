"""The decide and extract actions."""

from datetime import timedelta

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.decision_models.const import DOMAIN, EVENT_RESULT

from .conftest import CLAIRIC_URL, CLEF_FLASH_URL, CLEF_URL

CLEF_ANSWER = {
    "success": True,
    "result": {
        "model": "clef-flash",
        "answers": {
            "notify": {"type": "noul", "noul": 0.93},
            "maybe": {"type": "noul", "noul": 0.58},
            "action": {
                "type": "choice",
                "choice": "open_window",
                "probabilities": {"open_window": 0.91, "nothing": 0.09},
                "confidence": 0.88,
            },
        },
        "usage": {"input_tokens": 120, "output_tokens": 0},
    },
}

QUESTIONS = {
    "notify": "Is the air bad enough that someone should open a window?",
    "maybe": {"instructions": "Is anyone likely asleep?"},
    "action": {
        "type": "choice",
        "instructions": "What should happen?",
        "criteria": {"open_window": "Air is stale", "nothing": "Air is fine"},
    },
}


async def decide(hass, **data):
    return await hass.services.async_call(
        DOMAIN, "decide", data, blocking=True, return_response=True
    )


async def test_decide_sends_only_the_described_state_and_reads_the_answers(
    hass, entry, aioclient_mock
):
    hass.states.async_set(
        "sensor.co2", "1450", {"friendly_name": "Bedroom CO2", "unit_of_measurement": "ppm"}
    )
    aioclient_mock.post(CLEF_FLASH_URL, json=CLEF_ANSWER)
    events = async_capture_events(hass, EVENT_RESULT)

    response = await decide(
        hass, entities=["sensor.co2"], context="Nobody is home.", questions=QUESTIONS, label="air"
    )

    sent = aioclient_mock.mock_calls[0][2]
    assert sent["model"] == "clef-flash"
    assert sent["questions"]["notify"] == {
        "type": "noul",
        "instructions": "Is the air bad enough that someone should open a window?",
    }
    assert sent["questions"]["maybe"]["type"] == "noul"
    assert sent["state"]["context"] == "Nobody is home."
    assert sent["state"]["entities"] == [
        {"name": "Bedroom CO2", "state": "1450", "unit": "ppm", "changed_minutes_ago": 0}
    ]
    assert "secret-token" not in str(sent)

    assert response["ok"] is True
    assert response["label"] == "air"
    assert response["input_tokens"] == 120
    assert response["answers"]["notify"] == {
        "type": "noul",
        "probability": 0.93,
        "yes": True,
        "certainty": 0.93,
        "uncertain": False,
    }
    assert response["answers"]["maybe"]["uncertain"] is True
    assert response["answers"]["action"]["choice"] == "open_window"
    assert response["answers"]["action"]["uncertain"] is False

    await hass.async_block_till_done()
    assert len(events) == 1
    assert events[0].data["label"] == "air"
    assert "state" not in events[0].data
    assert hass.states.get("sensor.workers_ai_calls_today").state == "1"


async def test_an_entity_that_is_not_allowed_is_refused_before_anything_is_sent(
    hass, entry, aioclient_mock
):
    hass.states.async_set("camera.hall", "idle")
    with pytest.raises(ServiceValidationError):
        await decide(hass, entities=["sensor.co2", "camera.hall"], questions={"q": "Anyone there?"})
    assert aioclient_mock.call_count == 0


async def test_a_failed_call_comes_back_as_not_ok(hass, entry, aioclient_mock):
    aioclient_mock.post(
        CLEF_FLASH_URL, status=500, json={"success": False, "errors": [{"message": "boom"}]}
    )
    response = await decide(hass, questions={"q": "Is it late?"}, on_error="return")
    assert response["ok"] is False
    assert response["error"] == "boom"
    assert response["answers"] == {}


async def test_a_timeout_comes_back_as_not_ok(hass, entry, aioclient_mock):
    aioclient_mock.post(CLEF_FLASH_URL, exc=TimeoutError())
    response = await decide(hass, questions={"q": "Is it late?"}, on_error="return")
    assert response["ok"] is False
    assert "no answer within" in response["error"]


async def test_the_daily_limit_stops_further_calls(hass, entry, aioclient_mock):
    aioclient_mock.post(CLEF_FLASH_URL, json=CLEF_ANSWER)
    for _ in range(3):
        assert (await decide(hass, questions={"q": "Is it late?"}))["ok"] is True
    response = await decide(hass, questions={"q": "Is it late?"}, on_error="return")
    assert response == {"ok": False, "model": "clef-flash", "answers": {}, "error": "daily_limit"}
    with pytest.raises(HomeAssistantError) as raised:
        await decide(hass, questions={"q": "Is it late?"})
    assert raised.value.translation_key == "daily_limit"
    assert aioclient_mock.call_count == 3


async def test_a_failed_call_raises_unless_asked_to_return(hass, entry, aioclient_mock):
    aioclient_mock.post(
        CLEF_FLASH_URL, status=500, json={"success": False, "errors": [{"message": "boom"}]}
    )
    events = async_capture_events(hass, EVENT_RESULT)
    with pytest.raises(HomeAssistantError) as raised:
        await decide(hass, questions={"q": "Is it late?"}, label="late")
    assert raised.value.translation_key == "call_failed"
    assert raised.value.translation_placeholders == {"error": "boom"}
    await hass.async_block_till_done()
    assert events[0].data["ok"] is False
    assert events[0].data["label"] == "late"


async def test_an_answer_without_answers_counts_as_failed(hass, entry, aioclient_mock):
    aioclient_mock.post(CLEF_FLASH_URL, json={"success": True, "result": {"response": "hi"}})
    response = await decide(hass, questions={"q": "Is it late?"}, on_error="return")
    assert response["ok"] is False


async def test_an_unreadable_answer_counts_as_failed(hass, entry, aioclient_mock):
    aioclient_mock.post(CLEF_FLASH_URL, text="<html>bad gateway</html>", status=502)
    response = await decide(hass, questions={"q": "Is it late?"}, on_error="return")
    assert response == {"ok": False, "model": "clef-flash", "answers": {}, "error": "HTTP 502"}


async def test_entities_without_a_state_or_with_an_area_are_described(
    hass, entry, aioclient_mock, area_registry, entity_registry
):
    kitchen = area_registry.async_create("Kitchen")
    registered = entity_registry.async_get_or_create(
        "sensor", "test", "co2", suggested_object_id="co2"
    )
    entity_registry.async_update_entity(registered.entity_id, area_id=kitchen.id)
    hass.states.async_set("sensor.co2", "900")
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "allowed_entities": ["sensor.co2", "sensor.gone"]}
    )
    aioclient_mock.post(CLEF_FLASH_URL, json=CLEF_ANSWER)
    await decide(hass, entities=["sensor.co2", "sensor.gone"], questions={"q": "Is it late?"})
    described = aioclient_mock.mock_calls[0][2]["state"]["entities"]
    assert described[0]["area"] == "Kitchen"
    assert described[1] == {"name": "sensor.gone", "state": "unknown"}


async def test_the_model_can_be_chosen_per_call(hass, entry, aioclient_mock):
    aioclient_mock.post(CLEF_URL, json=CLEF_ANSWER)
    response = await decide(hass, questions={"q": "Is it late?"}, model="clef")
    assert response["ok"] is True
    assert aioclient_mock.mock_calls[0][2]["model"] == "clef"


@pytest.mark.parametrize(
    "questions",
    [
        {},
        {"q": {"type": "choice", "instructions": "Which?"}},
        {"q": {"type": "score", "instructions": "How?", "criteria": {"a": "b"}}},
        {"q": {"type": "essay", "instructions": "Why?"}},
    ],
)
async def test_malformed_questions_are_refused(hass, entry, aioclient_mock, questions):
    with pytest.raises(Exception):  # noqa: B017 - voluptuous raises its own error types
        await decide(hass, questions=questions)
    assert aioclient_mock.call_count == 0


async def test_extract_returns_plain_values(hass, entry, aioclient_mock):
    aioclient_mock.post(
        CLAIRIC_URL,
        json={
            "success": True,
            "result": {
                "model": "clairic-27b",
                "answers": {
                    "slot": {"type": "datetime", "value": "2026-12-04T18:00", "confidence": 0.99},
                    "po": {"type": "text", "value": None, "p_null": 1},
                },
                "usage": {"input_tokens": 300},
            },
        },
    )
    events = async_capture_events(hass, EVENT_RESULT)
    response = await hass.services.async_call(
        DOMAIN,
        "extract",
        {
            "text": "Your order arrives tomorrow between 18:00 and 19:00.",
            "fields": {"slot": "datetime", "po": {"type": "text", "instructions": "PO number"}},
            "reference_date": "2026-12-03",
        },
        blocking=True,
        return_response=True,
    )
    sent = aioclient_mock.mock_calls[0][2]
    assert sent == {
        "model": "clairic",
        "state": "Your order arrives tomorrow between 18:00 and 19:00.",
        "fields": {
            "slot": {"type": "datetime"},
            "po": {"type": "text", "instructions": "PO number"},
        },
        "reference_date": "2026-12-03",
    }
    assert response["ok"] is True
    assert response["values"] == {"slot": "2026-12-04T18:00", "po": None}
    assert response["answers"]["slot"]["confidence"] == 0.99
    # What was read from the text is in the response only; the event names the fields.
    await hass.async_block_till_done()
    assert events[0].data["fields"] == ["po", "slot"]
    assert "values" not in events[0].data
    assert "answers" not in events[0].data
    assert "2026-12-04T18:00" not in str(events[0].data)


async def test_a_failed_extraction_can_be_returned(hass, entry, aioclient_mock):
    aioclient_mock.post(CLAIRIC_URL, exc=TimeoutError())
    response = await hass.services.async_call(
        DOMAIN,
        "extract",
        {"text": "abc", "fields": {"a": "text"}, "on_error": "return"},
        blocking=True,
        return_response=True,
    )
    assert response["ok"] is False
    assert response["values"] == {}


async def test_actions_say_so_when_no_account_is_set_up(hass):
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, DOMAIN, {})
    with pytest.raises(ServiceValidationError):
        await decide(hass, questions={"q": "Is it late?"})


async def test_pace_lets_a_label_through_once_per_stretch(hass, entry, freezer):
    async def pace(label, minutes, **more):
        return await hass.services.async_call(
            DOMAIN,
            "pace",
            {"label": label, "minutes": minutes, **more},
            blocking=True,
            return_response=True,
        )

    assert await pace("co2", 30) == {"allowed": True, "minutes_since": None, "wait_minutes": 0}
    freezer.tick(timedelta(minutes=14))
    assert await pace("co2", 30) == {"allowed": False, "minutes_since": 14.0, "wait_minutes": 16.0}
    # Another label has its own clock, and looking does not count.
    assert (await pace("door", 30, mark=False))["allowed"]
    assert (await pace("door", 30))["allowed"]
    # A refusal does not start the stretch again.
    freezer.tick(timedelta(minutes=16))
    assert (await pace("co2", {"minutes": 30}))["allowed"]
    assert not (await pace("co2", 30))["allowed"]
