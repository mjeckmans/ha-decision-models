"""Held alerts that outlive a restart: written down, handed back, never sent twice."""

import asyncio
import time
from datetime import timedelta

import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.decision_models.held import STORE_KEY, next_time

from .test_blueprints import (  # noqa: F401 (fixture)
    CO2_MESSAGE,
    STILL_HIGH,
    alarm,
    blueprints,
    triage,
    triage_reply,
    turns,
)

ME = "automation.under_test"
BEFORE = "2026-03-01 06:00:00+00:00"
DUE = "2026-03-01T07:30:00+00:00"


def stored(hass_storage, held):
    hass_storage[STORE_KEY] = {"version": 1, "minor_version": 1, "key": STORE_KEY, "data": held}


def left_over(message="CO2 is at 1300 ppm.", due=DUE, automation=ME):
    return {
        automation: {
            "message": message,
            "label": "alert_triage",
            "due": due,
            "held_at": "2026-03-01T00:10:00+00:00",
        }
    }


async def until(hass, check):
    """Lets the event loop and its helpers run until check() holds (five seconds at most).

    Waits in real time on a worker thread. The test clock is frozen, and with
    it the event loop's own clock, so a timed asyncio.sleep() here would never
    end: on a slow machine, where check() was not yet true, the tests hung.
    """
    for _ in range(500):
        if check():
            break
        await turns(hass)
        if check():
            break
        await asyncio.get_running_loop().run_in_executor(None, time.sleep, 0.01)
    assert check()
    await turns(hass)


async def later(hass, freezer, when):
    freezer.move_to(when)
    async_fire_time_changed(hass)
    await turns(hass)


async def written_down(hass, freezer, hass_storage):
    """What the integration has saved (it saves a second after a change)."""
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await turns(hass)
    return hass_storage[STORE_KEY]["data"]


@pytest.fixture
def before_restart(freezer, hass_storage):
    """A held message written down before Home Assistant restarted."""
    freezer.move_to(BEFORE)
    stored(hass_storage, left_over())


@pytest.fixture
def long_before_restart(freezer, hass_storage):
    """A held message whose time passed while Home Assistant was down."""
    freezer.move_to("2026-03-01 09:00:00+00:00")
    stored(hass_storage, left_over())


async def test_next_time_is_the_next_one_on_the_clock(hass):
    await hass.config.async_set_time_zone("UTC")
    assert next_time("07:30", _utc("2026-03-01T07:00")).isoformat() == DUE
    assert (
        next_time("07:30:00", _utc("2026-03-01T08:00")).isoformat() == "2026-03-02T07:30:00+00:00"
    )


def _utc(text):
    return dt_util.parse_datetime(text + ":00+00:00")


@pytest.mark.usefixtures("before_restart", "blueprints")
async def test_a_held_message_survives_a_restart(hass, aioclient_mock, freezer, hass_storage):
    await hass.config.async_set_time_zone("UTC")
    events = async_capture_events(hass, "acted")
    hass.states.async_set("sensor.co2", "1250")
    written = await triage(hass, message=CO2_MESSAGE, still_matters=STILL_HIGH)
    await later(hass, freezer, "2026-03-01 07:29:00+00:00")
    assert events == []
    await later(hass, freezer, "2026-03-01 07:30:01+00:00")
    assert [one.data for one in events] == [{"message": "CO2 is at 1250 ppm.", "held": True}]
    assert written == ["back after a restart"]
    assert await written_down(hass, freezer, hass_storage) == {}


@pytest.mark.usefixtures("long_before_restart", "blueprints")
async def test_one_whose_time_passed_goes_out_after_the_start(
    hass, aioclient_mock, freezer, hass_storage
):
    await hass.config.async_set_time_zone("UTC")
    events = async_capture_events(hass, "acted")
    hass.states.async_set("sensor.co2", "1250")
    await triage(hass, message=CO2_MESSAGE, still_matters=STILL_HIGH)
    await later(hass, freezer, "2026-03-01 09:00:11+00:00")
    assert [one.data for one in events] == [{"message": "CO2 is at 1250 ppm.", "held": True}]


@pytest.mark.usefixtures("before_restart", "blueprints")
async def test_after_a_restart_it_is_still_checked(hass, aioclient_mock, freezer):
    await hass.config.async_set_time_zone("UTC")
    events = async_capture_events(hass, "acted")
    hass.states.async_set("sensor.co2", "780")
    written = await triage(hass, message=CO2_MESSAGE, still_matters=STILL_HIGH)
    await later(hass, freezer, "2026-03-01 07:30:01+00:00")
    assert events == []
    assert written == ["back after a restart", "no longer relevant, not delivered"]


@pytest.mark.usefixtures("before_restart", "blueprints")
async def test_the_text_from_before_is_used_when_the_new_one_is_empty(
    hass, aioclient_mock, freezer
):
    await hass.config.async_set_time_zone("UTC")
    events = async_capture_events(hass, "acted")
    await triage(hass, message="{{ trigger.event.data.text | default('') }}")
    await later(hass, freezer, "2026-03-01 07:30:01+00:00")
    assert [one.data["message"] for one in events] == ["CO2 is at 1300 ppm."]


@pytest.mark.usefixtures("blueprints")
async def test_a_held_message_of_another_automation_is_left_alone(
    hass, freezer, hass_storage, aioclient_mock
):
    freezer.move_to(BEFORE)
    await hass.config.async_set_time_zone("UTC")
    events = async_capture_events(hass, "acted")
    # A held message goes back to its own automation only.
    stored(hass_storage, left_over(automation="automation.gone"))
    await triage(hass)
    await later(hass, freezer, "2026-03-01 07:30:01+00:00")
    assert events == []


@pytest.mark.usefixtures("before_restart", "blueprints")
async def test_a_newer_alert_takes_the_place_of_one_from_before(
    hass, aioclient_mock, freezer, hass_storage
):
    await hass.config.async_set_time_zone("UTC")
    events = async_capture_events(hass, "acted")
    written = await triage(hass, quiet_for=0)
    triage_reply(aioclient_mock, "hold")
    await alarm(hass, 7)
    # On a slow machine the run may not be waiting yet; the clock must not
    # move before it is.
    await until(hass, lambda: "held" in written)
    await later(hass, freezer, "2026-03-01 07:30:01+00:00")
    # Only the newer one goes out, by its own run.
    assert [one.data["message"] for one in events] == ["The washer is done (7)."]
    assert await written_down(hass, freezer, hass_storage) == {}


@pytest.mark.usefixtures("blueprints")
async def test_holding_writes_it_down_and_delivering_forgets_it(
    hass, aioclient_mock, freezer, hass_storage
):
    freezer.move_to("2026-03-01 00:10:00+00:00")
    events = async_capture_events(hass, "acted")
    written = await triage(hass)
    triage_reply(aioclient_mock, "hold")
    await alarm(hass, 1)
    await until(hass, lambda: "held" in written)
    held = await written_down(hass, freezer, hass_storage)
    assert held[ME]["message"] == "The washer is done (1)."
    assert held[ME]["due"] == DUE
    await later(hass, freezer, "2026-03-01 07:30:01+00:00")
    assert len(events) == 1
    assert await written_down(hass, freezer, hass_storage) == {}


@pytest.mark.usefixtures("before_restart", "blueprints")
async def test_with_the_check_off_it_goes_out_as_held_after_a_restart(hass, freezer):
    await hass.config.async_set_time_zone("UTC")
    events = async_capture_events(hass, "acted")
    hass.states.async_set("sensor.co2", "780")
    await triage(hass, message=CO2_MESSAGE, still_matters=STILL_HIGH, recheck=False)
    await later(hass, freezer, "2026-03-01 07:30:01+00:00")
    assert [one.data["message"] for one in events] == ["CO2 is at 1300 ppm."]
