"""Decisions kept current as entities (subentries of a provider)."""

from datetime import timedelta

import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType, InvalidData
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
# The same as the dialog gives it: in sections, bands as rows.
BAND_ROWS = [
    {"name": "fresh", "up_to": 800},
    {"name": "acceptable", "up_to": 1000},
    {"name": "stale", "up_to": 1400},
    {"name": "very stale"},
]


FIRST = ("name", "question_type", "question")


def form(**given):
    """Everything the dialog's steps are given, in the forms' own shape."""
    kind = given.get("question_type", "noul")
    behaviour = {
        "ask_again_after": {"days": 1, "hours": 0, "minutes": 0, "seconds": 0},
        "min_gap": {"hours": 0, "minutes": 0, "seconds": 0},
        "on_failure": "keep",
    }
    if kind == "noul":
        behaviour.update(on_above=65, off_below=35)
    filled = {
        "question_type": kind,
        "question": "Does the air in this room need to be exchanged?",
        "facts": {"entities": [{"entity": "sensor.co2", "bands": BAND_ROWS, "change": []}]},
        "cases": {},
        "behaviour": behaviour,
        "trial": True,
    }
    for key, value in given.items():
        if isinstance(value, dict) and isinstance(filled.get(key), dict):
            filled[key] = {**filled[key], **value}
        else:
            filled[key] = value
    return filled


def steps(filled):
    """The forms of step 1 and step 2."""
    return (
        {key: value for key, value in filled.items() if key in FIRST},
        {key: value for key, value in filled.items() if key not in FIRST},
    )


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


async def through(hass, result, filled, *, save=True):
    """Fill in step 1 and step 2, and save at the check unless told not to."""
    first, details = steps(filled)
    configure = hass.config_entries.subentries.async_configure
    result = await configure(result["flow_id"], first)
    if result.get("step_id") != "details":
        return result
    result = await configure(result["flow_id"], details)
    if result["type"] is not FlowResultType.MENU or not save:
        return result
    assert result["step_id"] == "check"
    return await configure(result["flow_id"], {"next_step_id": "save"})


async def flow(hass, entry, *, save=True, **given):
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DECISION), context={"source": SOURCE_USER}
    )
    assert result["step_id"] == "user"
    return await through(hass, result, form(name="Bedroom needs air", **given), save=save)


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
        (
            {"question_type": "choice", "options": [{"name": "only", "description": "one"}]},
            "options",
            "criteria_choice",
        ),
        ({"question_type": "score", "levels": ["only one"]}, "levels", "criteria_score"),
        (
            {
                "cases": {
                    "rules": [
                        {
                            "name": "nope",
                            "when": [{"entity": "sensor.co2", "band": "nope"}],
                            "answer": "yes",
                        }
                    ]
                }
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
    result = await through(hass, result, form(question="Is the air stale?", trial=False))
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


async def test_the_dialog_stores_a_choice_and_shows_it_again(hass, aioclient_mock):
    co2(hass, "1250")
    entry = await provider(
        hass, aioclient_mock, answers(type="choice", choice="air_now", probabilities={})
    )
    result = await flow(
        hass,
        entry,
        question_type="choice",
        options=[
            {"name": "air_now", "description": "Air the room now."},
            {"name": "no_need", "description": "Nothing needs doing."},
        ],
        facts={
            "entities": [
                {"entity": "sensor.co2", "bands": BAND_ROWS, "change": ["30", "60"], "quickly": 100}
            ]
        },
        cases={"periods": [{"name": "night", "from": "23:00:00", "to": "07:00:00"}]},
        behaviour={"switch_margin": 15},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    stored = result["data"]
    assert stored["criteria"] == {"air_now": "Air the room now.", "no_need": "Nothing needs doing."}
    # Shown in percent, stored as a fraction.
    assert stored["switch_margin"] == 0.15
    assert stored["entities"][0]["quickly"] == 100
    assert "facts" not in stored
    await settle(hass)
    # Opening it again shows what was stored, in the form's own shape.
    subentry_id = next(iter(entry.subentries))
    result = await entry.start_subentry_reconfigure_flow(hass, subentry_id)
    assert result["type"] is FlowResultType.FORM


def test_stored_settings_come_back_as_the_form_shows_them():
    from custom_components.decision_models.config_flow import _from_form, _to_form

    shown = _to_form({**BASE, "question_type": "score", "criteria": ["Low", "High"]})
    assert shown["levels"] == ["Low", "High"]
    assert shown["facts"]["entities"][0]["bands"] == BAND_ROWS
    assert shown["behaviour"]["on_above"] == 65
    assert shown["behaviour"]["ask_again_after"] == {
        "days": 1,
        "hours": 0,
        "minutes": 0,
        "seconds": 0,
    }
    back = _from_form(shown)
    assert back["criteria"] == ["Low", "High"]
    assert back["entities"][0]["bands"] == BAND_ROWS
    assert back["on_above"] == 0.65
    assert back["ask_again_after"] == 1440


async def test_the_check_shows_what_would_be_sent_and_going_back_keeps_it(hass, aioclient_mock):
    co2(hass, "1250")
    entry = await provider(hass, aioclient_mock, answers(type="noul", noul=0.9))
    result = await flow(hass, entry, save=False)
    assert result["type"] is FlowResultType.MENU
    shown = result["description_placeholders"]
    assert "stale" in shown["facts"]
    assert shown["answer"] == "yes or no"
    assert asked(aioclient_mock) == 0
    # Going back shows step 1 as it was filled in; nothing is saved.
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"next_step_id": "change"}
    )
    assert result["step_id"] == "user"
    assert not entry.subentries
    result = await through(hass, result, form(name="Bedroom needs air"))
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_the_check_says_when_a_clear_case_answers(hass, aioclient_mock):
    co2(hass, "600")
    entry = await provider(hass, aioclient_mock, answers(type="noul", noul=0.9))
    rule = {
        "name": "fresh air",
        "when": [{"entity": "sensor.co2", "band": "fresh"}],
        "answer": "no",
    }
    result = await flow(hass, entry, save=False, cases={"rules": [rule]})
    assert "'fresh air' answers" in result["description_placeholders"]["cases"]


async def test_a_name_needs_letters_and_a_short_ask_again_is_refused(hass, aioclient_mock):
    co2(hass, "1250")
    entry = await provider(hass, aioclient_mock, answers(type="noul", noul=0.9))
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DECISION), context={"source": SOURCE_USER}
    )
    result = await through(hass, result, form(name="!!"))
    assert result["errors"] == {"name": "name_empty"}
    short = {"ask_again_after": {"days": 0, "hours": 0, "minutes": 1, "seconds": 0}}
    result = await through(hass, result, form(name="Air", behaviour=short))
    assert result["errors"] == {"base": "ask_again_short"}


async def test_without_entities_that_may_be_sent_the_dialog_says_so(hass, aioclient_mock):
    entry = await provider(hass, aioclient_mock, answers(type="noul", noul=0.9))
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_ALLOWED_ENTITIES: []}
    )
    await hass.async_block_till_done()
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DECISION), context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_entities_allowed"


async def test_the_form_only_takes_entities_that_may_be_sent(hass, aioclient_mock):
    co2(hass, "1250")
    entry = await provider(hass, aioclient_mock, answers(type="noul", noul=0.9))
    with pytest.raises(InvalidData):
        await flow(hass, entry, facts={"entities": [{"entity": "sensor.secret"}]})
    assert asked(aioclient_mock) == 0


async def test_clear_cases_are_rows_and_are_stored_as_the_action_takes_them(hass, aioclient_mock):
    from custom_components.decision_models.config_flow import _to_form

    co2(hass, "600")
    entry = await provider(hass, aioclient_mock, answers(type="noul", noul=0.9))
    rows = [
        {
            "name": "fresh air",
            "when": [{"entity": "sensor.co2", "band": "fresh or acceptable"}],
            "answer": "no",
        },
        {"name": "asleep", "when": [{"period": "night"}], "answer": "no"},
    ]
    result = await flow(hass, entry, cases={"rules": rows})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    stored = result["data"]["rules"]
    assert stored[0] == {
        "name": "fresh air",
        "when": [{"entity": "sensor.co2", "band": ["fresh", "acceptable"]}],
        "answers": {"answer": False},
    }
    assert stored[1]["when"] == [{"period": ["night"]}]
    # Opened again, the rows read as they were typed.
    assert _to_form(result["data"])["cases"]["rules"] == rows
    await settle(hass)
    state = hass.states.get("binary_sensor.bedroom_needs_air")
    assert state.state == "off"
    assert state.attributes["decided_by"] == "rule: fresh air"
    assert asked(aioclient_mock) == 0


def test_a_rule_written_as_yaml_before_still_shows_as_a_row():
    from custom_components.decision_models.config_flow import _to_form

    old = {
        "name": "fresh",
        "when": {"entity": "sensor.co2", "band": "fresh", "trend": "steady"},
        "answers": {"answer": False},
    }
    shown = _to_form({**BASE, "rules": [old]})["cases"]["rules"][0]
    assert shown == {
        "name": "fresh",
        "when": [{"entity": "sensor.co2", "band": "fresh", "trend": ["steady"]}],
        "answer": "no",
    }


async def test_reload_after_start_removes_no_listener_twice(hass, aioclient_mock, caplog):
    """A decision set up while Home Assistant starts can be unloaded once it runs."""
    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
    from homeassistant.core import CoreState

    hass.set_state(CoreState.starting)
    hass.states.async_set("sensor.co2", "1300", {"unit_of_measurement": "ppm"})
    reply = {"result": {"answers": {"answer": {"type": "noul", "noul": 0.9}}}}
    entry = await provider(hass, aioclient_mock, reply, ("Needs air", {}))
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await settle(hass)
    assert hass.states.get("binary_sensor.needs_air").state == "on"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await settle(hass)
    assert "Unable to remove unknown job listener" not in caplog.text


async def test_a_condition_with_only_an_entity_is_named_in_plain_words(hass, aioclient_mock):
    co2(hass, "600")
    entry = await provider(hass, aioclient_mock, answers(type="noul", noul=0.9))
    row = {"name": "fresh air", "when": [{"entity": "sensor.co2"}], "answer": "no"}
    result = await flow(hass, entry, save=False, cases={"rules": [row]})
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "details"
    assert result["errors"] == {"base": "condition_empty"}
    assert result["description_placeholders"]["problem"] == "fresh air"


async def test_a_choice_and_a_score_take_clear_cases_in_the_dialog(hass, aioclient_mock):
    """Not only yes or no: a rule names an option, or a level by its number."""
    co2(hass, "600")
    entry = await provider(hass, aioclient_mock, answers(type="noul", noul=0.9))
    when = [{"entity": "sensor.co2", "band": "fresh"}]
    choice = await flow(
        hass,
        entry,
        question_type="choice",
        question="What should be done about the window?",
        options=[
            {"name": "open", "description": "The room needs air."},
            {"name": "leave", "description": "The air is fine."},
        ],
        cases={"rules": [{"name": "fresh air", "when": when, "answer": "leave"}]},
    )
    assert choice["type"] is FlowResultType.CREATE_ENTRY
    assert choice["data"]["rules"][0]["answers"] == {"answer": "leave"}

    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DECISION), context={"source": SOURCE_USER}
    )
    score = await through(
        hass,
        result,
        form(
            name="Airing urgency",
            question_type="score",
            question="How urgent is airing?",
            levels=["Not needed", "Soon", "Now"],
            cases={"rules": [{"name": "fresh air", "when": when, "answer": 0.0}]},
        ),
    )
    assert score["type"] is FlowResultType.CREATE_ENTRY
    assert score["data"]["rules"][0]["answers"] == {"answer": 0}
    await settle(hass)
    assert hass.states.get("sensor.bedroom_needs_air").state == "leave"
    urgency = hass.states.get("sensor.airing_urgency")
    assert float(urgency.state) == 0
    assert urgency.attributes["level_name"] == "Not needed"
    assert urgency.attributes["decided_by"] == "rule: fresh air"
    assert asked(aioclient_mock) == 0

    # An option that does not exist is refused with the options there are.
    result = await hass.config_entries.subentries.async_init(
        (entry.entry_id, SUBENTRY_DECISION), context={"source": SOURCE_USER}
    )
    wrong = await through(
        hass,
        result,
        form(
            name="Another",
            question_type="choice",
            question="What?",
            options=[{"name": "a", "description": "A."}, {"name": "b", "description": "B."}],
            cases={"rules": [{"name": "fresh air", "when": when, "answer": "c"}]},
        ),
        save=False,
    )
    assert wrong["errors"] == {"base": "invalid_decision"}
    assert "its options: a, b" in wrong["description_placeholders"]["problem"]


async def test_a_choice_keeps_its_option_until_another_clearly_leads(hass, aioclient_mock):
    """Two options the model rates almost alike do not swap on every call."""
    co2(hass, "1250")
    choice = {
        "question_type": "choice",
        "question": "What should be done?",
        "criteria": {"air_now": "Air now.", "air_later": "Air later.", "no_need": "Nothing."},
        "rules": [
            {"name": "fresh", "when": {"entity": "sensor.co2", "below": 800}, "answer": "no_need"}
        ],
    }

    def reply(**probabilities):
        best = max(probabilities, key=probabilities.get)
        return answers(type="choice", choice=best, probabilities=probabilities)

    await provider(
        hass, aioclient_mock, reply(air_now=0.48, air_later=0.42, no_need=0.1), ("Advice", choice)
    )
    assert await async_setup_component(hass, "homeassistant", {})

    async def ask(**probabilities):
        aioclient_mock.clear_requests()
        aioclient_mock.post(CLEF_FLASH_URL, json=reply(**probabilities))
        await hass.services.async_call(
            "homeassistant", "update_entity", {"entity_id": "sensor.advice"}, blocking=True
        )
        await settle(hass)
        return hass.states.get("sensor.advice")

    assert hass.states.get("sensor.advice").state == "air_now"
    # Later leads by 4 points: not enough to move.
    state = await ask(air_now=0.43, air_later=0.47, no_need=0.1)
    assert state.state == "air_now"
    assert state.attributes["latest_choice"] == "air_later"
    # By 20 points it does.
    assert (await ask(air_now=0.35, air_later=0.55, no_need=0.1)).state == "air_later"
    # A rule's answer always stands.
    co2(hass, "600")
    await settle(hass)
    assert hass.states.get("sensor.advice").state == "no_need"


async def test_a_choice_with_no_margin_follows_every_answer(hass, aioclient_mock):
    co2(hass, "1250")
    choice = {
        "question_type": "choice",
        "question": "What should be done?",
        "criteria": {"air_now": "Air now.", "no_need": "Nothing."},
        "switch_margin": 0,
    }
    first = answers(
        type="choice", choice="air_now", probabilities={"air_now": 0.51, "no_need": 0.49}
    )
    await provider(hass, aioclient_mock, first, ("Advice", choice))
    assert await async_setup_component(hass, "homeassistant", {})
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        CLEF_FLASH_URL,
        json=answers(
            type="choice", choice="no_need", probabilities={"air_now": 0.49, "no_need": 0.51}
        ),
    )
    await hass.services.async_call(
        "homeassistant", "update_entity", {"entity_id": "sensor.advice"}, blocking=True
    )
    await settle(hass)
    assert hass.states.get("sensor.advice").state == "no_need"
