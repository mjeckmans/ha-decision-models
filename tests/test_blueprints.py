"""The blueprints, run as automations: other use cases than air, every kind of answer."""

import asyncio
import shutil
import time
from pathlib import Path

import pytest
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.decision_models.const import (
    CONF_ACCOUNT_ID,
    CONF_ALLOWED_ENTITIES,
    CONF_API_TOKEN,
    DOMAIN,
)

from .conftest import ACCOUNT, CLEF_FLASH_URL

BLUEPRINTS = Path(__file__).parent.parent / "blueprints" / "automation" / "decision_models"
WASHER = "sensor.washer_power"
DOOR = "binary_sensor.washer_door"
SOIL = "sensor.soil_moisture"
ALLOWED = [WASHER, DOOR, SOIL, "media_player.tv", "sun.sun"]

LAUNDRY_OPTIONS = [
    {"name": "hang_out", "description": "The washing is done and should be hung out now."},
    {"name": "wait", "description": "The machine is still running or was just emptied."},
    {"name": "nothing", "description": "There is no washing to deal with."},
]
WATER_LEVELS = ["Not needed", "In the next days", "Today"]


@pytest.fixture
async def blueprints(hass, aioclient_mock):
    """The blueprint files in place, a provider set up, and what the provider last got."""
    target = Path(hass.config.path("blueprints", "automation", "decision_models"))
    await hass.async_add_executor_job(lambda: shutil.copytree(BLUEPRINTS, target))
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT,
        title="Workers AI",
        data={CONF_ACCOUNT_ID: ACCOUNT, CONF_API_TOKEN: "secret-token"},
        options={CONF_ALLOWED_ENTITIES: ALLOWED},
    )
    entry.add_to_hass(hass)
    reply(aioclient_mock, {"type": "noul", "noul": 0.9})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    yield
    # The automations look every quarter of an hour; that timer must go.
    if hass.services.has_service("automation", "turn_off"):
        await hass.services.async_call(
            "automation", "turn_off", {"entity_id": "all"}, blocking=True
        )
    await hass.async_add_executor_job(lambda: shutil.rmtree(target.parent.parent))


def reply(aioclient_mock, answer):
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        CLEF_FLASH_URL,
        json={
            "success": True,
            "result": {"answers": {"on": {"type": "noul", "noul": 0.99}, "answer": answer}},
        },
    )


def sent(aioclient_mock):
    """The last call that carried the question."""
    return [one[2] for one in aioclient_mock.mock_calls if "answer" in one[2]["questions"]][-1]


async def automation(hass, blueprint, **inputs):
    assert await async_setup_component(
        hass,
        "automation",
        {
            "automation": {
                "id": "under_test",
                "alias": "Under test",
                "use_blueprint": {"path": f"decision_models/{blueprint}.yaml", "input": inputs},
            }
        },
    )
    await hass.async_block_till_done()
    assert hass.states.get("automation.under_test") is not None


def acted(**data):
    """An action that says what it was given."""
    return [{"event": "acted", "event_data": data}]


def washer(hass, power, door="off"):
    hass.states.async_set(WASHER, power, {"friendly_name": "Washer", "unit_of_measurement": "W"})
    hass.states.async_set(DOOR, door, {"friendly_name": "Washer door", "device_class": "door"})


async def settle(hass):
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_a_choice_runs_the_actions_with_the_option(hass, aioclient_mock, blueprints):
    washer(hass, "410")
    events = async_capture_events(hass, "acted")
    await automation(
        hass,
        "pick_then_act",
        question="What should happen with the laundry?",
        kind="choice",
        options=LAUNDRY_OPTIONS,
        label="laundry",
        watched=[WASHER, DOOR],
        entities=[
            {"entity": WASHER, "bands": [{"name": "idle", "up_to": 5}, {"name": "running"}]},
            {"entity": DOOR, "in_state": True},
        ],
        rules=[
            {
                "name": "still running",
                "when": [{"entity": WASHER, "band": "running"}],
                "answer": "wait",
            }
        ],
        actions=acted(choice="{{ choice }}", certainty="{{ certainty }}", rule="{{ by_rule }}"),
    )
    # Running: the clear case answers, nothing is sent.
    washer(hass, "400")
    await settle(hass)
    assert events[-1].data == {"choice": "wait", "certainty": 100.0, "rule": "still running"}

    # Done: the model picks, and is sure enough.
    probabilities = {"hang_out": 0.81, "wait": 0.12, "nothing": 0.07}
    reply(aioclient_mock, {"type": "choice", "choice": "hang_out", "probabilities": probabilities})
    washer(hass, "2")
    await settle(hass)
    assert events[-1].data == {"choice": "hang_out", "certainty": 81.0, "rule": ""}
    question = sent(aioclient_mock)["questions"]["answer"]
    assert question["type"] == "choice"
    assert list(question["criteria"]) == ["hang_out", "wait", "nothing"]
    facts = sent(aioclient_mock)["state"]["facts"]
    assert facts[0].startswith("Washer: 2 W, idle (below 5 W).")
    assert facts[1].startswith("Washer door: closed for ")


async def test_an_unsure_choice_takes_the_fallback_or_does_nothing(
    hass, aioclient_mock, blueprints
):
    washer(hass, "2")
    events = async_capture_events(hass, "acted")
    unsure = {"hang_out": 0.4, "wait": 0.35, "nothing": 0.25}
    reply(aioclient_mock, {"type": "choice", "choice": "hang_out", "probabilities": unsure})
    await automation(
        hass,
        "pick_then_act",
        question="What should happen with the laundry?",
        kind="choice",
        options=LAUNDRY_OPTIONS,
        label="laundry",
        watched=[WASHER],
        entities=[{"entity": WASHER, "step": 1}],
        sure_from=60,
        fallback="nothing",
        actions=acted(choice="{{ choice }}"),
    )
    washer(hass, "0")
    await settle(hass)
    assert [event.data for event in events] == [{"choice": "nothing"}]


async def test_a_score_runs_the_actions_with_its_level(hass, aioclient_mock, blueprints):
    hass.states.async_set(SOIL, "31", {"friendly_name": "Soil", "unit_of_measurement": "%"})
    events = async_capture_events(hass, "acted")
    await automation(
        hass,
        "pick_then_act",
        question="How urgent is watering the plants?",
        kind="score",
        levels=WATER_LEVELS,
        label="plants",
        watched=[SOIL],
        entities=[{"entity": SOIL, "step": 5}],
        rules=[{"name": "wet", "when": [{"entity": SOIL, "above": 60}], "answer": "Not needed"}],
        actions=acted(level="{{ level }}", name="{{ level_name }}", score="{{ score }}"),
    )
    distribution = {"0": 0.05, "1": 0.25, "2": 0.7}
    reply(aioclient_mock, {"type": "score", "score": 1.65, "probabilities": distribution})
    hass.states.async_set(SOIL, "18", {"friendly_name": "Soil", "unit_of_measurement": "%"})
    await settle(hass)
    assert events[-1].data == {"level": 2, "name": "Today", "score": 1.65}
    assert sent(aioclient_mock)["questions"]["answer"] == {
        "type": "score",
        "instructions": "How urgent is watering the plants?",
        "criteria": WATER_LEVELS,
    }

    # Wet soil is a clear case, given by the level's text.
    hass.states.async_set(SOIL, "75", {"friendly_name": "Soil", "unit_of_measurement": "%"})
    await settle(hass)
    assert events[-1].data == {"level": 0, "name": "Not needed", "score": 0}

    # A server that sends the score alone: how sure it is cannot be known,
    # so the score is acted on as it is.
    reply(aioclient_mock, {"type": "score", "score": 1.2})
    hass.states.async_set(SOIL, "30", {"friendly_name": "Soil", "unit_of_measurement": "%"})
    await settle(hass)
    assert events[-1].data == {"level": 1, "name": "In the next days", "score": 1.2}


@pytest.mark.parametrize(
    ("kind", "extra", "answer", "reference", "agree", "model"),
    [
        ("noul", {}, {"type": "noul", "noul": 0.9}, "on", True, "yes"),
        ("noul", {}, {"type": "noul", "noul": 0.9}, "off", False, "yes"),
        (
            "choice",
            {"options": LAUNDRY_OPTIONS},
            {"type": "choice", "choice": "hang_out", "probabilities": {"hang_out": 0.8}},
            "hang_out",
            True,
            "hang_out",
        ),
        (
            "choice",
            {"options": LAUNDRY_OPTIONS},
            {"type": "choice", "choice": "wait", "probabilities": {"wait": 0.7}},
            "nothing",
            False,
            "wait",
        ),
        (
            "score",
            {"levels": WATER_LEVELS},
            {"type": "score", "score": 1.8, "probabilities": {"2": 0.8}},
            "Today",
            True,
            "2",
        ),
        (
            "score",
            {"levels": WATER_LEVELS},
            {"type": "score", "score": 0.2, "probabilities": {"0": 0.8}},
            "2",
            False,
            "0",
        ),
    ],
)
async def test_a_shadow_trial_compares_every_kind_of_answer(  # noqa: PLR0917
    hass, aioclient_mock, blueprints, kind, extra, answer, reference, agree, model
):
    washer(hass, "2")
    hass.states.async_set("input_select.reference", reference)
    events = async_capture_events(hass, "decision_models_shadow")
    reply(aioclient_mock, answer)
    await automation(
        hass,
        "shadow_trial",
        question="What does the model make of this?",
        kind=kind,
        reference="input_select.reference",
        label="trial",
        watched=[WASHER],
        entities=[{"entity": WASHER, "step": 1}],
        **extra,
    )
    washer(hass, "0")
    await settle(hass)
    assert len(events) == 1
    assert events[0].data["agree"] is agree
    assert str(events[0].data["model"]) == model


async def test_a_shadow_trial_made_before_kinds_existed_still_asks_yes_or_no(
    hass, aioclient_mock, blueprints
):
    washer(hass, "2")
    hass.states.async_set("binary_sensor.reference", "on")
    events = async_capture_events(hass, "decision_models_shadow")
    await automation(
        hass,
        "shadow_trial",
        question="Is the washing done?",
        reference="binary_sensor.reference",
        label="old",
        watched=[WASHER],
        entities=[{"entity": WASHER, "step": 1}],
        rules=[
            {"name": "r", "when": {"entity": WASHER, "above": 100}, "answers": {"answer": False}}
        ],
        more_questions={
            "urgency": {"type": "score", "instructions": "How urgent?", "criteria": ["low", "high"]}
        },
        ask_again_after=180,
    )
    washer(hass, "0")
    await settle(hass)
    assert events[0].data["agree"] is True
    assert set(sent(aioclient_mock)["questions"]) == {"answer", "urgency"}


def choice(what):
    probabilities = {"now": 0.05, "hold": 0.05, "drop": 0.05} | {what: 0.9}
    return {"type": "choice", "choice": what, "probabilities": probabilities}


def triage_reply(aioclient_mock, what):
    aioclient_mock.clear_requests()
    aioclient_mock.post(
        CLEF_FLASH_URL,
        json={"success": True, "result": {"answers": {"what": choice(what)}}},
    )


async def triage(hass, message="The washer is done ({{ trigger.event.data.n }}).", **more):
    """The triage as an automation; what it writes to the logbook is returned."""
    written = []
    await hass.config.async_set_time_zone("UTC")
    hass.services.async_register(
        "logbook", "log", lambda call: written.append(call.data["message"].split(":")[0])
    )
    await automation(
        hass,
        "alert_triage",
        alert=[{"trigger": "event", "event_type": "alarm"}],
        message=message,
        deliver=acted(message="{{ message }}", held="{{ held }}"),
        hold_until="07:30:00",
        **more,
    )
    return written


def _busy(hass):
    """What is still going on: open tasks and who listens to what."""
    tasks = sum(1 for task in hass._tasks | hass._background_tasks if not task.done())
    return tasks, tuple(sorted(hass.bus.async_listeners().items()))


async def turns(hass):
    """Lets the automations run on until nothing changes any more.

    A held message keeps its run alive, so async_block_till_done() would never
    return. Instead this lets the loop turn, and pauses in real time on a
    worker thread (the test clock is frozen, and with it the event loop's own
    clock, so a timed asyncio.sleep() would never end), until three looks in a
    row see the same open tasks and listeners: a held run is then waiting, not
    on its way to waiting. Moving the clock earlier made it wait for the next
    day's time (seen on the slower CI machine).
    """
    loop = asyncio.get_running_loop()
    last, same = None, 0
    for _ in range(400):
        for _ in range(50):
            await asyncio.sleep(0)
        now = _busy(hass)
        same = same + 1 if now == last else 0
        if same >= 3:
            return
        last = now
        await loop.run_in_executor(None, time.sleep, 0.002)


async def alarm(hass, n):
    hass.bus.async_fire("alarm", {"n": n})
    await turns(hass)


async def test_held_alerts_take_each_others_place(hass, aioclient_mock, blueprints, freezer):
    freezer.move_to("2026-03-01 00:10:00+00:00")
    events = async_capture_events(hass, "acted")
    written = await triage(hass)
    triage_reply(aioclient_mock, "hold")
    await alarm(hass, 1)
    freezer.move_to("2026-03-01 06:50:00+00:00")
    await alarm(hass, 2)
    assert events == []
    # A dropped one leaves the waiting one alone.
    triage_reply(aioclient_mock, "drop")
    await alarm(hass, 3)
    # So does another automation's triage.
    hass.bus.async_fire("decision_models_triage", {"automation": "automation.other"})
    await turns(hass)

    freezer.move_to("2026-03-01 07:30:01+00:00")
    async_fire_time_changed(hass)
    await turns(hass)
    assert [one.data for one in events] == [{"message": "The washer is done (2).", "held": True}]

    # Soon after that delivery nothing more goes out.
    triage_reply(aioclient_mock, "now")
    freezer.move_to("2026-03-01 07:44:00+00:00")
    await alarm(hass, 4)
    assert len(events) == 1
    assert written == [
        "held",
        "held",
        "a newer one took its place",
        "dropped",
        "not delivered, one went out 14 minutes ago",
    ]
    freezer.move_to("2026-03-01 08:05:00+00:00")
    await alarm(hass, 5)
    assert events[-1].data == {"message": "The washer is done (5).", "held": False}


async def test_a_delivery_ends_the_one_waiting(hass, aioclient_mock, blueprints, freezer):
    freezer.move_to("2026-03-01 00:10:00+00:00")
    events = async_capture_events(hass, "acted")
    await triage(hass, quiet_for=0)
    triage_reply(aioclient_mock, "hold")
    await alarm(hass, 1)
    triage_reply(aioclient_mock, "now")
    await alarm(hass, 2)
    await alarm(hass, 3)
    freezer.move_to("2026-03-01 07:30:01+00:00")
    async_fire_time_changed(hass)
    await turns(hass)
    # Without a quiet time both go out at once; the held one never does.
    assert [one.data["message"] for one in events] == [
        "The washer is done (2).",
        "The washer is done (3).",
    ]


STILL_HIGH = [{"condition": "numeric_state", "entity_id": "sensor.co2", "above": 1000}]
CO2_MESSAGE = "CO2 is at {{ states('sensor.co2') }} ppm."


async def test_a_held_alert_that_no_longer_matters_is_not_sent(
    hass, aioclient_mock, blueprints, freezer
):
    freezer.move_to("2026-03-01 00:10:00+00:00")
    events = async_capture_events(hass, "acted")
    hass.states.async_set("sensor.co2", "1300")
    written = await triage(hass, message=CO2_MESSAGE, still_matters=STILL_HIGH)
    triage_reply(aioclient_mock, "hold")
    await alarm(hass, 1)
    hass.states.async_set("sensor.co2", "790")
    freezer.move_to("2026-03-01 07:30:01+00:00")
    async_fire_time_changed(hass)
    await turns(hass)
    assert events == []
    assert written == ["held", "no longer relevant, not delivered"]


async def test_a_held_alert_that_still_matters_goes_out_with_new_readings(
    hass, aioclient_mock, blueprints, freezer
):
    freezer.move_to("2026-03-01 00:10:00+00:00")
    events = async_capture_events(hass, "acted")
    hass.states.async_set("sensor.co2", "1300")
    await triage(hass, message=CO2_MESSAGE, still_matters=STILL_HIGH)
    triage_reply(aioclient_mock, "hold")
    await alarm(hass, 1)
    hass.states.async_set("sensor.co2", "1250")
    freezer.move_to("2026-03-01 07:30:01+00:00")
    async_fire_time_changed(hass)
    await turns(hass)
    assert [one.data for one in events] == [{"message": "CO2 is at 1250 ppm.", "held": True}]


async def test_without_a_condition_a_held_alert_always_goes_out(
    hass, aioclient_mock, blueprints, freezer
):
    freezer.move_to("2026-03-01 00:10:00+00:00")
    events = async_capture_events(hass, "acted")
    hass.states.async_set("sensor.co2", "1300")
    await triage(hass, message=CO2_MESSAGE)
    triage_reply(aioclient_mock, "hold")
    await alarm(hass, 1)
    hass.states.async_set("sensor.co2", "700")
    freezer.move_to("2026-03-01 07:30:01+00:00")
    async_fire_time_changed(hass)
    await turns(hass)
    assert [one.data for one in events] == [{"message": "CO2 is at 700 ppm.", "held": True}]


async def test_with_the_check_off_a_held_alert_goes_out_as_it_was(
    hass, aioclient_mock, blueprints, freezer
):
    freezer.move_to("2026-03-01 00:10:00+00:00")
    events = async_capture_events(hass, "acted")
    hass.states.async_set("sensor.co2", "1300")
    written = await triage(hass, message=CO2_MESSAGE, still_matters=STILL_HIGH, recheck=False)
    triage_reply(aioclient_mock, "hold")
    await alarm(hass, 1)
    hass.states.async_set("sensor.co2", "790")
    freezer.move_to("2026-03-01 07:30:01+00:00")
    async_fire_time_changed(hass)
    await turns(hass)
    # Not checked again: it goes out, with the text from when it was held.
    assert [one.data for one in events] == [{"message": "CO2 is at 1300 ppm.", "held": True}]
    assert written == ["held"]
