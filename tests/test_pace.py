"""The Pace action remembers across a restart of Home Assistant."""

from datetime import timedelta

import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.decision_models.const import DOMAIN
from custom_components.decision_models.pace import STORE_KEY

NOW = "2026-03-01 07:30:00+00:00"


def stored(hass_storage, last):
    hass_storage[STORE_KEY] = {"version": 1, "minor_version": 1, "key": STORE_KEY, "data": last}


@pytest.fixture
def before_restart(freezer, hass_storage):
    """Notes saved before Home Assistant restarted."""
    freezer.move_to(NOW)
    stored(
        hass_storage,
        {
            "co2": "2026-03-01T07:20:00+00:00",  # ten minutes ago
            "door": "2026-02-28T07:30:00+00:00",  # a day ago
            "ancient": "2025-01-01T00:00:00+00:00",  # more than a year ago
        },
    )


async def pace(hass, label, minutes, **more):
    return await hass.services.async_call(
        DOMAIN,
        "pace",
        {"label": label, "minutes": minutes, **more},
        blocking=True,
        return_response=True,
    )


@pytest.mark.usefixtures("before_restart", "entry")
async def test_the_quiet_time_survives_a_restart(hass):
    assert await pace(hass, "co2", 60) == {
        "allowed": False,
        "minutes_since": 10.0,
        "wait_minutes": 50.0,
    }
    assert (await pace(hass, "door", 60, mark=False))["allowed"]
    assert (await pace(hass, "door", 2 * 24 * 60, mark=False))["minutes_since"] == 1440.0


@pytest.mark.usefixtures("before_restart", "entry")
async def test_notes_older_than_a_year_are_dropped(hass):
    assert (await pace(hass, "ancient", 10 * 365 * 24 * 60, mark=False))["minutes_since"] is None


@pytest.mark.usefixtures("entry")
async def test_a_mark_is_saved(hass, freezer, hass_storage):
    freezer.move_to(NOW)
    await pace(hass, "co2", 60)
    await pace(hass, "door", 60, mark=False)
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert hass_storage[STORE_KEY]["data"] == {"co2": "2026-03-01T07:30:00+00:00"}
