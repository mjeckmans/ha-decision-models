"""Use cases other than room air, and answers other than yes or no.

Each test is a small home: a door, a washing machine, a thermostat, plants,
a living room in the evening. They go through the Decide action and the test
action the way an automation would.
"""

from datetime import datetime, timedelta

import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.decision_models import facts as f
from custom_components.decision_models.const import (
    CONF_ACCOUNT_ID,
    CONF_ALLOWED_ENTITIES,
    CONF_API_TOKEN,
    DOMAIN,
)

from .conftest import ACCOUNT, CLEF_FLASH_URL

DOOR = "binary_sensor.front_door"
ALARM = "alarm_control_panel.home"
PERSON = "person.alex"
THERMOSTAT = "climate.living_room"
FINISHES = "sensor.washer_finishes"
TV = "media_player.tv"
SUN = "sun.sun"
BINS = "calendar.bins"
ALLOWED = [DOOR, ALARM, PERSON, THERMOSTAT, FINISHES, TV, SUN, BINS]

SCENES = {
    "bright": "People are working, cooking or cleaning and need good light.",
    "cosy": "People are relaxing in the evening without a film or a show on.",
    "film": "A film or a show is playing and the room should be dim.",
    "off": "Nobody is in the room, or it is light enough outside.",
}
LEVELS = ["Can wait", "Today", "Right now"]


@pytest.fixture
async def home(hass, aioclient_mock):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT,
        title="Workers AI",
        data={CONF_ACCOUNT_ID: ACCOUNT, CONF_API_TOKEN: "secret-token"},
        options={CONF_ALLOWED_ENTITIES: ALLOWED},
    )
    entry.add_to_hass(hass)
    answers(aioclient_mock, on={"type": "noul", "noul": 0.99})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def answers(aioclient_mock, **given):
    aioclient_mock.clear_requests()
    aioclient_mock.post(CLEF_FLASH_URL, json={"success": True, "result": {"answers": given}})


async def decide(hass, **data):
    return await hass.services.async_call(
        DOMAIN, "decide", data, blocking=True, return_response=True
    )


def door(hass, state, minutes_ago=0):
    hass.states.async_set(DOOR, state, {"friendly_name": "Front door", "device_class": "door"})
    if minutes_ago:
        moved = hass.states.get(DOOR)
        moved.last_changed = dt_util.utcnow() - timedelta(minutes=minutes_ago)


# ------------------------------------------------------------- what is read


async def test_states_read_as_words_whatever_the_kind_of_entity(hass, home):
    door(hass, "on")
    hass.states.async_set(ALARM, "armed_away", {"friendly_name": "Alarm"})
    hass.states.async_set(PERSON, "not_home", {"friendly_name": "Alex"})
    hass.states.async_set(SUN, "below_horizon", {"friendly_name": "Sun"})
    hass.states.async_set(TV, "playing", {"friendly_name": "TV"})
    seen = await decide(
        hass,
        entities=[{"entity": one, "in_state": True} for one in (DOOR, ALARM, PERSON, SUN, TV)],
        questions={"q": "Is anything wrong?"},
        preview=True,
    )
    assert seen["state"]["facts"] == [
        "Front door: open for less than a minute.",
        "Alarm: armed away for less than a minute.",
        "Alex: away for less than a minute.",
        "Sun: below horizon for less than a minute.",
        "TV: playing for less than a minute.",
    ]


async def test_a_moment_reads_as_how_far_off_it_is(hass, home, freezer):
    freezer.move_to("2026-03-10 17:30:00+00:00")
    now = dt_util.utcnow()
    hass.states.async_set(
        FINISHES,
        (now + timedelta(minutes=135)).isoformat(),
        {"friendly_name": "Washer finishes", "device_class": "timestamp"},
    )
    seen = await decide(
        hass, entities=[FINISHES], questions={"q": "?"}, only_when_changed=True, preview=True
    )
    assert (
        seen["state"]["facts"][0] == "Washer finishes: in 2 hours 15 minutes (today 12:45)."
    )  # the test home is in US/Pacific
    assert seen["watching"]["Washer finishes"] == "state, how long, in brackets"


@pytest.mark.parametrize(
    ("state", "words", "watched"),
    [
        ("2026-03-10T17:10:00+00:00", "20 minutes ago (today 17:10)", "past, 15 minutes to 1 hour"),
        ("2026-03-09T15:30:00+00:00", "1 day 2 hours ago (yesterday 15:30)", "past, 1 day or more"),
        (
            "2026-03-11T06:00:00+00:00",
            "in 12 hours 30 minutes (tomorrow 06:00)",
            "ahead, 12 hours to 1 day",
        ),
        ("2026-03-14", "in 4 days (Saturday 2026-03-14)", "in 4 days"),
        ("2026-03-11", "tomorrow", "tomorrow"),
        ("soon", None, None),
    ],
)
def test_moments_in_words(state, words, watched):
    now = datetime.fromisoformat("2026-03-10T17:30:00+00:00")
    found = f.moment_words(state, now)
    assert found == ((words, watched) if words else None)


async def test_chosen_attributes_are_read_and_nothing_else(hass, home):
    hass.states.async_set(
        THERMOSTAT,
        "heat",
        {
            "friendly_name": "Thermostat",
            "current_temperature": 19.5,
            "temperature": 21,
            "hvac_action": "heating",
            "preset_mode": "home",
        },
    )
    spec = {"entity": THERMOSTAT, "attributes": ["current_temperature", "hvac_action", "gone"]}
    seen = await decide(
        hass, entities=[spec], questions={"q": "?"}, only_when_changed=True, preview=True
    )
    assert seen["state"]["facts"] == [
        "Thermostat: heat. Current temperature: 19.5. Hvac action: heating."
    ]
    assert "preset" not in str(seen["state"])
    assert seen["watching"] == {"Thermostat": "state, attributes: hvac action"}


async def test_an_attribute_in_words_is_watched_and_a_number_among_them_is_not(
    hass, aioclient_mock, home
):
    answers(aioclient_mock, q={"type": "noul", "noul": 0.2})
    attributes = {
        "friendly_name": "Thermostat",
        "current_temperature": 19.5,
        "hvac_action": "heating",
    }
    hass.states.async_set(THERMOSTAT, "heat", attributes)
    call = {
        "entities": [{"entity": THERMOSTAT, "attributes": ["current_temperature", "hvac_action"]}],
        "questions": {"q": "Is the heating struggling?"},
        "only_when_changed": True,
    }
    assert "skipped" not in await decide(hass, **call)
    hass.states.async_set(THERMOSTAT, "heat", {**attributes, "current_temperature": 19.7})
    assert (await decide(hass, **call))["skipped"] is True
    hass.states.async_set(THERMOSTAT, "heat", {**attributes, "hvac_action": "idle"})
    again = await decide(hass, **call)
    assert again["asked_because"] == ["Thermostat hvac action: heating → idle"]


async def test_how_long_is_watched_in_brackets(hass, aioclient_mock, home):
    answers(aioclient_mock, q={"type": "noul", "noul": 0.2})
    call = {
        "entities": [{"entity": DOOR, "in_state": True}],
        "questions": {"q": "Has the door been forgotten?"},
        "only_when_changed": True,
    }
    door(hass, "on", minutes_ago=2)
    assert "skipped" not in await decide(hass, **call)
    door(hass, "on", minutes_ago=4)
    assert (await decide(hass, **call))["skipped"] is True
    door(hass, "on", minutes_ago=20)
    again = await decide(hass, **call)
    assert again["asked_because"] == ["Front door: under 5 minutes → 15 minutes to 1 hour"]


def test_brackets():
    assert [f.bracket(m) for m in (0, 5, 59, 60, 800, 1500, 4000)] == [
        "under 5 minutes",
        "5 minutes to 15 minutes",
        "15 minutes to 1 hour",
        "1 hour to 3 hours",
        "12 hours to 1 day",
        "1 day or more",
        "2 days or more",
    ]


# ------------------------------------------------------------- clear cases


async def test_a_door_open_too_long_is_a_clear_case(hass, aioclient_mock, home):
    answers(aioclient_mock, forgotten={"type": "noul", "noul": 0.3})
    call = {
        "entities": [{"entity": DOOR, "in_state": True}, {"entity": ALARM}],
        "questions": {"forgotten": "Has the front door been left open by mistake?"},
        "rules": [
            {
                "name": "open for half an hour",
                "when": {"entity": DOOR, "state": "open", "for_at_least": 30},
                "answer": "yes",
            },
            {"name": "closed", "when": {"entity": DOOR, "state": "closed"}, "answer": "no"},
            # Written as Home Assistant stores it; the facts say "armed away".
            {
                "name": "nobody home",
                "when": {"entity": ALARM, "state": "armed_away"},
                "answer": "yes",
            },
        ],
    }
    hass.states.async_set(ALARM, "disarmed", {"friendly_name": "Alarm"})
    door(hass, "on", minutes_ago=3)
    open_briefly = await decide(hass, **call)
    assert open_briefly["decided_by"] == "model"
    assert open_briefly["answers"]["forgotten"]["yes"] is False

    door(hass, "on", minutes_ago=45)
    assert (await decide(hass, **call))["answers"]["forgotten"][
        "by_rule"
    ] == "open for half an hour"
    door(hass, "off", minutes_ago=45)
    assert (await decide(hass, **call))["answers"]["forgotten"]["by_rule"] == "closed"
    door(hass, "on", minutes_ago=1)
    hass.states.async_set(ALARM, "armed_away", {"friendly_name": "Alarm"})
    assert (await decide(hass, **call))["answers"]["forgotten"]["by_rule"] == "nobody home"


# -------------------------------------------------- beyond yes or no


async def test_a_choice_and_a_score_come_back_with_the_same_verdict_fields(
    hass, aioclient_mock, home
):
    hass.states.async_set(TV, "playing", {"friendly_name": "TV", "media_content_type": "movie"})
    hass.states.async_set(SUN, "below_horizon", {"friendly_name": "Sun"})
    answers(
        aioclient_mock,
        scene={
            "type": "choice",
            "choice": "film",
            "probabilities": {"bright": 0.03, "cosy": 0.2, "film": 0.72, "off": 0.05},
        },
        urgency={"type": "score", "score": 1.1, "probabilities": {"0": 0.45, "1": 0.0, "2": 0.55}},
        plain={"type": "score", "score": 0.4},
    )
    result = await decide(
        hass,
        entities=[{"entity": TV, "attributes": ["media_content_type"]}, {"entity": SUN}],
        questions={
            "scene": {
                "type": "choice",
                "instructions": "Which lighting fits what is going on in the living room?",
                "criteria": SCENES,
            },
            "urgency": {"type": "score", "instructions": "How urgent?", "criteria": LEVELS},
            "plain": {"type": "score", "instructions": "How urgent?", "criteria": LEVELS},
        },
    )
    scene, urgency, plain = (result["answers"][key] for key in ("scene", "urgency", "plain"))
    assert (scene["choice"], scene["certainty"], scene["uncertain"]) == ("film", 0.72, False)
    # 1.1 rounds to "Today", which the model gave no weight at all: half "can
    # wait", half "right now". The certainty says so where the score cannot.
    assert (urgency["level"], urgency["level_name"]) == (1, "Today")
    assert (urgency["certainty"], urgency["uncertain"]) == (0.0, True)
    # Without a distribution there is nothing to be unsure about.
    assert (plain["level"], plain["level_name"], plain["uncertain"]) == (0, "Can wait", False)
    assert "certainty" not in plain


async def test_rules_answer_choices_and_scores_like_a_model_does(hass, home):
    hass.states.async_set(TV, "off", {"friendly_name": "TV"})
    hass.states.async_set(SUN, "above_horizon", {"friendly_name": "Sun"})
    result = await decide(
        hass,
        entities=[TV, SUN],
        questions={
            "scene": {"type": "choice", "instructions": "Which lighting?", "criteria": SCENES},
            "urgency": {"type": "score", "instructions": "How urgent?", "criteria": LEVELS},
        },
        rules=[
            {
                "name": "daylight",
                "when": {"entity": SUN, "state": "above horizon"},
                "answers": {"scene": "off", "urgency": "Can wait"},
            }
        ],
    )
    assert result["decided_by"] == "rules"
    scene, urgency = result["answers"]["scene"], result["answers"]["urgency"]
    assert scene["choice"] == "off"
    assert scene["probabilities"] == {"bright": 0.0, "cosy": 0.0, "film": 0.0, "off": 1.0}
    assert (urgency["score"], urgency["level"], urgency["level_name"]) == (0, 0, "Can wait")
    assert scene["certainty"] == urgency["certainty"] == 1.0


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        ({"scene": "disco"}, "has no option 'disco' \\(its options: bright, cosy, film, off\\)"),
        ({"urgency": 3}, "scored from 0 to 2"),
        ({"urgency": "Tomorrow"}, "a level's number or its text"),
    ],
)
async def test_a_rule_with_an_answer_that_does_not_exist_says_what_does(
    hass, home, answer, problem
):
    hass.states.async_set(SUN, "above_horizon", {"friendly_name": "Sun"})
    with pytest.raises(Exception, match=problem):
        await decide(
            hass,
            entities=[SUN],
            questions={
                "scene": {"type": "choice", "instructions": "Which?", "criteria": SCENES},
                "urgency": {"type": "score", "instructions": "How urgent?", "criteria": LEVELS},
            },
            rules=[{"when": {"entity": SUN, "state": "above horizon"}, "answers": answer}],
        )


async def test_made_up_cases_for_a_choice_and_a_score(hass, aioclient_mock, home):
    answers(
        aioclient_mock,
        scene={"type": "choice", "choice": "film", "probabilities": {"film": 0.8, "cosy": 0.2}},
        urgency={"type": "score", "score": 1.7},
    )
    report = await hass.services.async_call(
        DOMAIN,
        "test",
        {
            "questions": {
                "scene": {"type": "choice", "instructions": "Which lighting?", "criteria": SCENES},
                "urgency": {"type": "score", "instructions": "How urgent?", "criteria": LEVELS},
            },
            "cases": [
                {
                    "name": "film night",
                    "facts": ["TV: playing. Media content type: movie.", "Sun: below horizon."],
                    "expect": {"scene": "film", "urgency": {"min": 1, "max": 2}},
                },
                {"name": "wrong on purpose", "facts": ["TV: off."], "expect": {"scene": "off"}},
            ],
        },
        blocking=True,
        return_response=True,
    )
    assert [case["passed"] for case in report["cases"]] == [True, False]
