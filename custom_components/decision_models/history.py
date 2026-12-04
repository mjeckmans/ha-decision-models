"""Reads an entity's recent states from Home Assistant's recorder."""

from __future__ import annotations

from datetime import datetime

from homeassistant.core import HomeAssistant

from .facts import History


async def async_history(hass: HomeAssistant, entity_id: str, start: datetime) -> History:
    """The entity's states since a moment, oldest first, as (changed, state).

    The first one is the state that was current at that moment, when the
    recorder still has it. Without the recorder the answer is empty, and the
    facts that need history are left out.
    """
    if "recorder" not in hass.config.components:
        return []
    from homeassistant.components.recorder import get_instance, history  # noqa: PLC0415

    def read() -> History:
        states = history.state_changes_during_period(
            hass, start, None, entity_id, no_attributes=True, include_start_time_state=True
        ).get(entity_id, [])
        return [(state.last_changed, state.state) for state in states]

    return await get_instance(hass).async_add_executor_job(read)
