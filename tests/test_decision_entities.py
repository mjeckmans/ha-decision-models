"""Decisions kept current as entities (subentries of a provider)."""

from datetime import timedelta

import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.decision_models.const import (
    CONF_ACCOUNT_ID,
    CONF_ALLOWED_ENTITIES,
    CONF_API_TOKEN,
    DOMAIN,
    SUBENTRY_DECISION,
)

from .conftest import ACCOUNT, CLEF_FLASH_URL

BANDS = {"fresh": 800.0, "acceptable": 1000.0, "stale": 1400.0, "very stale": None}
CO2 = {"entity": "sensor.co2", "bands": BANDS}
BASE = {
    "question_type": "noul",
    "question": "Does the air in this room need to be exchanged?",
    "entities": [CO2],
    "on_above": 0.65,
    "off_below": 0.35,
    "ask_again_after": 1440,
    "min_gap": 0,
    "on_failure": "keep",
    "trial": True,
}


def answers(**answer):
    """What the provider sends back; the startup test's own answer is in it too."""
    return {
        "success": True,
        "result": {"answers": {"on": {"type": "noul", "noul": 0.99}, "answer": answer}},
    }


def co2(hass, value):
    hass.states.async_set(
        "sensor.co2", value, {"friendly_name": "Bedroom CO2", "unit_of_measurement": "ppm"}
    )


def asked(aioclient_mock) -> int:
    """Calls that carried the decision's question (not the startup test)."""
    return sum(1 for one in aioclient_mock.mock_calls if "answer" in one[2]["questions"])


async def provider(hass, aioclient_mock, reply, *decisions):
    """A set-up provider that allows the CO2 sensor and holds the given decisions."""
    aioclient_mock.post(CLEF_FLASH_URL, json=reply)
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT,
        title="Workers AI",
        data={CONF_ACCOUNT_ID: ACCOUNT, CONF_API_TOKEN: "secret-token"},
        options={CONF_ALLOWED_ENTITIES: ["sensor.co2"]},
        subentries_data=[
            {
                "subentry_type": SUBENTRY_DECISION,
                "title": title,
                "unique_id": None,
                "data": {**BASE, **data},
            }
            for title, data in decisions
        ],
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def settle(hass):
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_a_yes_no_decision_becomes_a_binary_sensor_with_its_probability(hass, aioclient_mock):
    co2(hass, "1250")
    await provider(hass, aioclient_mock, answers(type="noul", noul=0.9), ("Bedroom needs air", {}))

    state = hass.states.get("binary_sensor.bedroom_needs_air")
    assert state.state == "on"
    assert state.name == "Bedroom needs air Answer (trial)"
    assert state.attributes["trial"] is True
    assert state.attributes["decided_by"] == "model"
    assert state.attributes["probability"] == 0.9
    assert state.attributes["uncertain"] is False
    assert state.attributes["asked_at"]
    assert hass.states.get("sensor.bedroom_needs_air_probability").state == "90.0"
    sent = [one[2] for one in aioclient_mock.mock_calls if "answer" in one[2]["questions"]]
    assert len(sent) == 1
    assert sent[0]["questions"]["answer"]["instructions"] == BASE["question"]
    assert "stale" in sent[0]["state"]["facts"][0]


async def test_it_asks_again_only_when_what_the_facts_say_changed(hass, aioclient_mock):
    co2(hass, "1250")
    await provider(hass, aioclient_mock, answers(type="noul", noul=0.9), ("Air", {}))
    assert asked(aioclient_mock) == 1

    co2(hass, "1260")
    await settle(hass)
    assert asked(aioclient_mock) == 1

    co2(hass, "1450")
    await settle(hass)
    assert asked(aioclient_mock) == 2
    assert hass.states.get("binary_sensor.air").state == "on"


async def test_yes_and_no_keep_a_gap_so_the_state_does_not_flap(hass, aioclient_mock):
    co2(hass, "1250")
    await provider(hass, aioclient_mock, answers(type="noul", noul=0.9), ("Air", {}))
    aioclient_mock.clear_requests()

    aioclient_mock.post(CLEF_FLASH_URL, json=answers(type="noul", noul=0.5))
    co2(hass, "950")
    await settle(hass)
    assert hass.states.get("binary_sensor.air").state == "on"
    assert hass.states.get("binary_sensor.air").attributes["uncertain"] is True
    assert hass.states.get("sensor.air_probability").state == "50.0"

    aioclient_mock.clear_requests()
    aioclient_mock.post(CLEF_FLASH_URL, json=answers(type="noul", noul=0.2))
    co2(hass, "1450")
    await settle(hass)
    assert hass.states.get("binary_sensor.air").state == "off"


async def test_a_clear_case_is_settled_by_rule_without_a_call(hass, aioclient_mock):
    co2(hass, "600")
    rule = {"name": "fresh", "when": {"entity": "sensor.co2", "band": "fresh"}}
    await provider(
        hass,
        aioclient_mock,
        answers(type="noul", noul=0.9),
        ("Air", {"rules": [{**rule, "answers": {"answer": False}}]}),
    )
    state = hass.states.get("binary_sensor.air")
    assert state.state == "off"
    assert state.attributes["decided_by"] == "rule: fresh"
    assert asked(aioclient_mock) == 0


async def test_a_choice_and_a_score_become_sensors(hass, aioclient_mock):
    co2(hass, "1250")
    reply = {
        "success": True,
        "result": {
            "answers": {
                "on": {"type": "noul", "noul": 0.99},
                "answer": {
                    "type": "choice",
                    "choice": "air_now",
                    "probabilities": {"air_now": 0.8, "no_need": 0.2},
                },
            }
        },
    }
    choice = {
        "question_type": "choice",
        "question": "What should be done?",
        "criteria": {"air_now": "Air the room now.", "no_need": "Nothing needs doing."},
        "trial": False,
    }
    entry = await provider(hass, aioclient_mock, reply, ("Advice", choice))
    state = hass.states.get("sensor.advice")
    assert state.state == "air_now"
    assert state.name == "Advice Answer"
    assert state.attributes["options"] == ["air_now", "no_need"]
    assert state.attributes["probabilities"] == {"air_now": 0.8, "no_need": 0.2}
    assert state.attributes["trial"] is False
    assert await hass.config_entries.async_unload(entry.entry_id)

    aioclient_mock.clear_requests()
    score_answer = {
        "type": "score",
        "score": 1.6,
        "probabilities": {"0": 0.1, "1": 0.2, "2": 0.7},
    }
    score = {
        "question_type": "score",
        "question": "How urgent is airing?",
        "criteria": ["Not needed", "Soon", "Now"],
    }
    other = MockConfigEntry(
        domain=DOMAIN,
        unique_id="other",
        title="Other",
        data={CONF_ACCOUNT_ID: ACCOUNT, CONF_API_TOKEN: "t"},
        options={CONF_ALLOWED_ENTITIES: ["sensor.co2"]},
        subentries_data=[
            {
                "subentry_type": SUBENTRY_DECISION,
                "title": "Urgency",
                "unique_id": None,
                "data": {**BASE, **score},
            }
        ],
    )
    aioclient_mock.post(
        CLEF_FLASH_URL,
        json={
            "success": True,
            "result": {"answers": {"on": {"type": "noul", "noul": 0.99}, "answer": score_answer}},
        },
    )
    other.add_to_hass(hass)
    assert await hass.config_entries.async_setup(other.entry_id)
    await settle(hass)
    state = hass.states.get("sensor.urgency")
    assert state.state == "1.6"
    assert state.attributes["probabilities"]["2"] == 0.7


@pytest.mark.parametrize(
    ("on_failure", "expected"), [("keep", "on"), ("unavailable", "unavailable")]
)
async def test_a_failed_call_keeps_the_answer_or_shows_unavailable(
    hass, aioclient_mock, on_failure, expected
):
    co2(hass, "1250")
    await provider(
        hass, aioclient_mock, answers(type="noul", noul=0.9), ("Air", {"on_failure": on_failure})
    )
    aioclient_mock.clear_requests()
    aioclient_mock.post(CLEF_FLASH_URL, status=500, json={"success": False, "errors": []})
    co2(hass, "1450")
    await settle(hass)
    state = hass.states.get("binary_sensor.air")
    assert state.state == expected
    if expected == "on":
        assert state.attributes["error"]


async def test_the_shortest_time_between_calls_is_kept(hass, aioclient_mock, freezer):
    co2(hass, "1250")
    await provider(hass, aioclient_mock, answers(type="noul", noul=0.9), ("Air", {"min_gap": 300}))
    assert asked(aioclient_mock) == 1

    co2(hass, "1450")
    await settle(hass)
    assert asked(aioclient_mock) == 1

    freezer.tick(timedelta(seconds=301))
    async_fire_time_changed(hass, dt_util.utcnow())
    await settle(hass)
    assert asked(aioclient_mock) == 2


async def test_update_entity_asks_now_whatever_changed(hass, aioclient_mock):
    co2(hass, "1250")
    await provider(hass, aioclient_mock, answers(type="noul", noul=0.9), ("Air", {}))
    assert await async_setup_component(hass, "homeassistant", {})
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": "binary_sensor.air"}, blocking=True
    )
    await settle(hass)
    assert asked(aioclient_mock) == 2


async def flow(hass, entry, **given):
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DECISION), context={"source": SOURCE_USER}
    )
    assert result["step_id"] == "user"
    return await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Bedroom needs air", **BASE, **given}
    )


async def test_adding_a_decision_in_the_dialog_creates_its_entities(hass, aioclient_mock):
    co2(hass, "1250")
    entry = await provider(hass, aioclient_mock, answers(type="noul", noul=0.9))
    result = await flow(hass, entry)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await settle(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("binary_sensor.bedroom_needs_air").state == "on"
    # Checking the settings sent nothing; the one call is the decision's first ask.
    assert asked(aioclient_mock) == 1


@pytest.mark.parametrize(
    ("given", "field", "error"),
    [
        ({"criteria": ["a", "b"]}, "criteria", "criteria_not_for_yes_no"),
        ({"question_type": "choice", "criteria": {"only": "one"}}, "criteria", "criteria_choice"),
        ({"question_type": "score", "criteria": ["only one"]}, "criteria", "criteria_score"),
        (
            {"off_below": 0.5, "on_above": 0.5, "entities": ["sensor.secret"]},
            "base",
            "invalid_decision",
        ),
        (
            {
                "rules": [
                    {"when": {"entity": "sensor.co2", "band": "nope"}, "answers": {"answer": True}}
                ]
            },
            "base",
            "invalid_decision",
        ),
    ],
)
async def test_the_dialog_refuses_settings_that_do_not_work(
    hass, aioclient_mock, given, field, error
):
    co2(hass, "1250")
    entry = await provider(hass, aioclient_mock, answers(type="noul", noul=0.9))
    result = await flow(hass, entry, **given)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {field: error}
    if error == "invalid_decision":
        assert result["description_placeholders"]["problem"]
    assert asked(aioclient_mock) == 0


async def test_two_decisions_cannot_share_a_name(hass, aioclient_mock):
    co2(hass, "1250")
    entry = await provider(
        hass, aioclient_mock, answers(type="noul", noul=0.9), ("Bedroom needs air", {})
    )
    result = await flow(hass, entry)
    assert result["errors"] == {"name": "name_taken"}


async def test_changing_a_decision_sets_it_up_again(hass, aioclient_mock):
    co2(hass, "1250")
    entry = await provider(hass, aioclient_mock, answers(type="noul", noul=0.9), ("Air", {}))
    subentry_id = next(iter(entry.subentries))
    result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {**BASE, "question": "Is the air stale?", "trial": False}
    )
    assert result["type"] is FlowResultType.ABORT
    await settle(hass)
    state = hass.states.get("binary_sensor.air")
    assert state.attributes["trial"] is False
    sent = [one[2] for one in aioclient_mock.mock_calls if "answer" in one[2]["questions"]]
    assert sent[-1]["questions"]["answer"]["instructions"] == "Is the air stale?"


async def test_a_reload_keeps_the_count_and_makes_nobody_ask_again(hass, aioclient_mock):
    """Adding or changing a decision sets the provider up again; that alone costs nothing."""
    co2(hass, "1250")
    entry = await provider(hass, aioclient_mock, answers(type="noul", noul=0.9), ("Air", {}))
    assert hass.states.get("sensor.workers_ai_calls_today").state == "1"

    assert await hass.config_entries.async_reload(entry.entry_id)
    await settle(hass)
    assert hass.states.get("sensor.workers_ai_calls_today").state == "1"
    assert asked(aioclient_mock) == 1
    assert hass.states.get("binary_sensor.air").state == "on"
