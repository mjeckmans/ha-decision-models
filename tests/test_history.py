"""Reading history from the real recorder."""

from datetime import timedelta

from homeassistant.components.recorder import get_instance
from homeassistant.util import dt as dt_util

from custom_components.decision_models.history import async_history


async def test_history_comes_from_the_recorder_oldest_first(recorder_mock, hass, freezer):
    start = dt_util.now()
    for minutes, value in ((0, "1000"), (20, "1100"), (40, "1250")):
        freezer.move_to(start + timedelta(minutes=minutes))
        hass.states.async_set("sensor.co2", value)
        await hass.async_block_till_done()
    await get_instance(hass).async_block_till_done()
    freezer.move_to(start + timedelta(minutes=45))

    history = await async_history(hass, "sensor.co2", start + timedelta(minutes=10))

    # The first is the reading that was current when the window began.
    assert [state for _, state in history] == ["1000", "1100", "1250"]
    assert history[1][0] == start + timedelta(minutes=20)
    assert await async_history(hass, "sensor.none", start) == []
