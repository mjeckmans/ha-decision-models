"""What the Pace action remembers, kept in Home Assistant's storage.

Pace notes when each label was last let through. Kept only in memory, a
restart cleared it, so right after one (an update, a power cut) something could
happen again at once although it had just happened. The notes are now saved and
read back at the start. Notes older than a year are dropped.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN

DATA_PACE = f"{DOMAIN}_pace"
STORE_VERSION = 1
STORE_KEY = f"{DOMAIN}.pace"
KEEP = timedelta(days=366)


class PaceMemory:
    """When each label was last let through."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict[str, str]] = Store(hass, STORE_VERSION, STORE_KEY)
        self.last: dict[str, datetime] = {}

    async def async_load(self) -> None:
        stored = await self._store.async_load() or {}
        now = dt_util.utcnow()
        for label, when in stored.items():
            moment = dt_util.parse_datetime(str(when))
            if moment is not None and now - moment < KEEP:
                self.last[label] = moment

    @callback
    def mark(self, label: str, when: datetime) -> None:
        self.last[label] = when
        for old in [name for name, moment in self.last.items() if when - moment >= KEEP]:
            del self.last[old]
        self._store.async_delay_save(
            lambda: {name: moment.isoformat() for name, moment in self.last.items()}, 1
        )


async def async_start_pace(hass: HomeAssistant) -> None:
    if DATA_PACE not in hass.data:
        hass.data[DATA_PACE] = memory = PaceMemory(hass)
        await memory.async_load()


def pace_memory(hass: HomeAssistant) -> PaceMemory:
    """The memory; an empty one if the integration has not set it up (tests)."""
    if DATA_PACE not in hass.data:
        hass.data[DATA_PACE] = PaceMemory(hass)
    return hass.data[DATA_PACE]
