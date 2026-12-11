"""Alert triage: holding left to clear cases, asking again, facts in place of the message."""

import pytest
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
)

from .test_blueprints import (  # noqa: F401 (fixture)
    CO2_MESSAGE,
    STILL_HIGH,
    alarm,
    blueprints,
    triage,
    triage_reply,
    turns,
)
from .test_held import later, stored, until, written_down

DAY = "2026-03-01 14:00:00+00:00"
ME = "automation.under_test"


def sent_context(aioclient_mock):
    return [str(call[2]) for call in aioclient_mock.mock_calls]


@pytest.mark.usefixtures("blueprints")
async def test_the_model_may_not_hold_when_that_is_off(hass, aioclient_mock, freezer):
    freezer.move_to(DAY)
    events = async_capture_events(hass, "acted")
    await triage(hass, model_may_hold=False)
    triage_reply(aioclient_mock, "hold")
    await alarm(hass, 1)
    # Not held until 07:30 tomorrow: it goes out now.
    assert [(one.data["message"], one.data["held"]) for one in events] == [
        ("The washer is done (1).", False)
    ]


@pytest.mark.usefixtures("blueprints")
async def test_a_clear_case_still_holds_when_the_model_may_not(hass, aioclient_mock, freezer):
    freezer.move_to("2026-03-01 00:10:00+00:00")
    events = async_capture_events(hass, "acted")
    night = [{"name": "night", "when": [{"period": "night"}], "answer": "hold"}]
    periods = [{"name": "night", "from": "23:00:00", "to": "07:00:00"}]
    written = await triage(hass, model_may_hold=False, rules=night, periods=periods)
    aioclient_mock.clear_requests()
    await alarm(hass, 1)
    assert aioclient_mock.call_count == 0
    assert written == ["held"]
    await later(hass, freezer, "2026-03-01 07:30:01+00:00")
    assert [one.data["held"] for one in events] == [True]


@pytest.mark.usefixtures("blueprints")
async def test_the_model_reads_what_the_alert_is_about_not_the_message(
    hass, aioclient_mock, freezer
):
    freezer.move_to(DAY)
    await triage(
        hass,
        message="Time to air the room.",
        about="CO2 has been above 1200 ppm for 15 minutes.",
    )
    triage_reply(aioclient_mock, "now")
    await alarm(hass, 1)
    (sent,) = sent_context(aioclient_mock)
    assert "CO2 has been above 1200 ppm for 15 minutes." in sent
    assert "Time to air" not in sent


@pytest.mark.usefixtures("blueprints")
async def test_without_about_the_message_is_read_as_before(hass, aioclient_mock, freezer):
    freezer.move_to(DAY)
    await triage(hass)
    triage_reply(aioclient_mock, "now")
    await alarm(hass, 1)
    (sent,) = sent_context(aioclient_mock)
    assert "The washer is done (1)." in sent


@pytest.mark.usefixtures("blueprints")
async def test_a_dropped_alert_is_asked_about_again_while_it_matters(
    hass, aioclient_mock, freezer, hass_storage
):
    freezer.move_to(DAY)
    events = async_capture_events(hass, "acted")
    hass.states.async_set("sensor.co2", "1300")
    written = await triage(hass, message=CO2_MESSAGE, still_matters=STILL_HIGH, ask_again_after=60)
    triage_reply(aioclient_mock, "drop")
    await alarm(hass, 1)
    await until(hass, lambda: len(written) == 2)
    assert written[0] == "dropped"
    assert written[1].startswith("will ask again at 15")
    assert (await written_down(hass, freezer, hass_storage))[ME]["again"] is True

    # Dropped again: and again an hour later.
    await later(hass, freezer, "2026-03-01 15:00:03+00:00")
    await until(hass, lambda: len(written) == 5)
    assert written[2:4] == ["asking again", "dropped"]
    assert events == []

    # Now someone should know; the reading is the one of that moment.
    hass.states.async_set("sensor.co2", "1500")
    triage_reply(aioclient_mock, "now")
    await later(hass, freezer, "2026-03-01 16:00:06+00:00")
    assert [one.data["message"] for one in events] == ["CO2 is at 1500 ppm."]
    assert written[5] == "asking again"
    assert await written_down(hass, freezer, hass_storage) == {}


@pytest.mark.usefixtures("blueprints")
async def test_not_asked_again_once_it_no_longer_matters(
    hass, aioclient_mock, freezer, hass_storage
):
    freezer.move_to(DAY)
    events = async_capture_events(hass, "acted")
    hass.states.async_set("sensor.co2", "1300")
    written = await triage(hass, message=CO2_MESSAGE, still_matters=STILL_HIGH, ask_again_after=60)
    triage_reply(aioclient_mock, "drop")
    await alarm(hass, 1)
    await until(hass, lambda: len(written) == 2)
    hass.states.async_set("sensor.co2", "790")
    aioclient_mock.clear_requests()
    await later(hass, freezer, "2026-03-01 15:00:03+00:00")
    await until(hass, lambda: len(written) == 3)
    assert written[2] == "over, not asked again"
    assert aioclient_mock.call_count == 0
    assert events == []
    assert await written_down(hass, freezer, hass_storage) == {}


@pytest.mark.usefixtures("blueprints")
async def test_without_conditions_nothing_is_asked_again(hass, aioclient_mock, freezer):
    freezer.move_to(DAY)
    written = await triage(hass, ask_again_after=60)
    triage_reply(aioclient_mock, "drop")
    await alarm(hass, 1)
    await later(hass, freezer, "2026-03-01 15:00:03+00:00")
    assert written == ["dropped"]
    assert aioclient_mock.call_count == 1


@pytest.mark.usefixtures("blueprints")
async def test_one_refused_by_the_quiet_time_is_asked_about_again(hass, aioclient_mock, freezer):
    freezer.move_to(DAY)
    events = async_capture_events(hass, "acted")
    hass.states.async_set("sensor.co2", "1300")
    written = await triage(
        hass,
        message=CO2_MESSAGE,
        still_matters=STILL_HIGH,
        ask_again_after=60,
        quiet_for=60,
    )
    triage_reply(aioclient_mock, "now")
    await alarm(hass, 1)
    freezer.move_to("2026-03-01 14:20:00+00:00")
    await alarm(hass, 2)
    await until(hass, lambda: len(written) == 2)
    assert written[0] == "not delivered, one went out 20 minutes ago"
    assert written[1].startswith("will ask again at 15")
    # An hour later the quiet time is over and it goes out.
    await later(hass, freezer, "2026-03-01 15:20:03+00:00")
    assert len(events) == 2
    assert written[2] == "asking again"


@pytest.mark.usefixtures("blueprints")
async def test_a_newer_alert_ends_the_wait_to_ask_again(hass, aioclient_mock, freezer):
    freezer.move_to(DAY)
    events = async_capture_events(hass, "acted")
    hass.states.async_set("sensor.co2", "1300")
    written = await triage(hass, message=CO2_MESSAGE, still_matters=STILL_HIGH, ask_again_after=60)
    triage_reply(aioclient_mock, "drop")
    await alarm(hass, 1)
    await until(hass, lambda: len(written) == 2)
    triage_reply(aioclient_mock, "now")
    freezer.move_to("2026-03-01 14:30:00+00:00")
    await alarm(hass, 2)
    assert len(events) == 1
    aioclient_mock.clear_requests()
    await later(hass, freezer, "2026-03-01 15:00:03+00:00")
    # The first run gave way; nobody asks again.
    assert aioclient_mock.call_count == 0
    assert "asking again" not in written


@pytest.fixture
def asking_again_before_restart(freezer, hass_storage):
    """Asking again was written down before Home Assistant restarted."""
    freezer.move_to("2026-03-01 14:30:00+00:00")
    stored(
        hass_storage,
        {
            ME: {
                "message": "CO2 is at 1300 ppm.",
                "label": "alert_triage",
                "due": "2026-03-01T15:00:00+00:00",
                "held_at": "2026-03-01T14:00:00+00:00",
                "again": True,
            }
        },
    )


@pytest.mark.usefixtures("asking_again_before_restart", "blueprints")
async def test_asking_again_survives_a_restart(hass, aioclient_mock, freezer):
    events = async_capture_events(hass, "acted")
    hass.states.async_set("sensor.co2", "1400")
    written = await triage(hass, message=CO2_MESSAGE, still_matters=STILL_HIGH, ask_again_after=60)
    triage_reply(aioclient_mock, "now")
    await later(hass, freezer, "2026-03-01 15:00:01+00:00")
    async_fire_time_changed(hass)
    await turns(hass)
    # Asked again, not delivered blindly as a held message would be.
    assert aioclient_mock.call_count == 1
    assert written == ["asking again"]
    assert [one.data["message"] for one in events] == ["CO2 is at 1400 ppm."]
