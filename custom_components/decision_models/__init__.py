"""Decision Models: ask decision models (Clef, Jev, a local one) from automations.

Two actions, both of which return their answer to the automation that called
them:

  decision_models.decide    yes/no, choice and score questions about a state
  decision_models.extract   typed values pulled out of a piece of text

Only entities on the allow-list (the integration's options) can be sent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType
from homeassistant.util import dt as dt_util

from .const import (
    CONF_DAILY_LIMIT,
    DEFAULT_DAILY_LIMIT,
    DOMAIN,
    SIGNAL_CALLS,
    SUBENTRY_DECISION,
)
from .decision import Decision
from .held import async_start_held_alerts
from .pace import async_start_pace
from .providers import Provider, ProviderAuthError, ProviderError, provider_from_config
from .services import async_register_services

PLATFORMS = [Platform.BINARY_SENSOR, Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
STORAGE_VERSION = 1


class CallCounter:
    """Counts today's model calls and keeps the count across restarts."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._store: Store[dict] = Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}")
        self._day: date = dt_util.now().date()
        self._count = 0

    async def async_load(self) -> None:
        stored = await self._store.async_load()
        if stored and stored.get("day") == self._day.isoformat():
            self._count = int(stored.get("count", 0))

    @property
    def count(self) -> int:
        self._roll_over()
        return self._count

    def add(self) -> None:
        self._roll_over()
        self._count += 1
        self._store.async_delay_save(
            lambda: {"day": self._day.isoformat(), "count": self._count}, 30
        )
        async_dispatcher_send(self._hass, SIGNAL_CALLS.format(self._entry_id))

    def _roll_over(self) -> None:
        today = dt_util.now().date()
        if today != self._day:
            self._day = today
            self._count = 0

    async def async_save(self) -> None:
        """Write the count now. The delayed save is lost when the entry is set up again."""
        await self._store.async_save({"day": self._day.isoformat(), "count": self._count})

    async def async_remove(self) -> None:
        await self._store.async_remove()


@dataclass
class DecisionModelsData:
    """What one configured provider needs at run time."""

    provider: Provider
    counter: CallCounter
    # Per watched decision, what was last asked and answered. Kept in memory
    # only: after a restart the first call asks again.
    asked: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The decisions kept current for this provider, by subentry id.
    decisions: dict[str, Decision] = field(default_factory=dict)
    # What the decisions were set up from; a change of it reloads the entry.
    decisions_from: dict[str, Any] = field(default_factory=dict)

    def daily_limit(self, entry: ConfigEntry) -> int:
        return int(entry.options.get(CONF_DAILY_LIMIT, DEFAULT_DAILY_LIMIT))


type DecisionModelsConfigEntry = ConfigEntry[DecisionModelsData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions once, whether or not an account is set up yet."""
    async_register_services(hass)
    await async_start_held_alerts(hass)
    await async_start_pace(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: DecisionModelsConfigEntry) -> bool:
    provider = provider_from_config(async_get_clientsession(hass), entry.data)
    try:
        await provider.validate()
    except ProviderAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="auth_failed"
        ) from err
    except ProviderError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err
    counter = CallCounter(hass, entry.entry_id)
    await counter.async_load()
    data = DecisionModelsData(provider=provider, counter=counter)
    # What was last asked outlives a reload (adding or changing a decision
    # sets the entry up again), so a reload alone makes nobody ask again.
    data.asked = hass.data.setdefault(DOMAIN, {}).setdefault(entry.entry_id, {})
    data.decisions_from = _decisions_from(entry)
    for subentry in entry.subentries.values():
        if subentry.subentry_type == SUBENTRY_DECISION:
            data.decisions[subentry.subentry_id] = Decision(hass, entry, subentry)
    entry.runtime_data = data
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    for decision in data.decisions.values():
        decision.async_start()
    entry.async_on_unload(entry.add_update_listener(_async_updated))
    return True


def _decisions_from(entry: ConfigEntry) -> dict[str, Any]:
    return {
        subentry_id: (subentry.title, dict(subentry.data))
        for subentry_id, subentry in entry.subentries.items()
    }


async def _async_updated(hass: HomeAssistant, entry: DecisionModelsConfigEntry) -> None:
    """A decision was added, changed or removed: set the entry up again.

    Options are read where they are used and need no reload.
    """
    if _decisions_from(entry) != entry.runtime_data.decisions_from:
        hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: DecisionModelsConfigEntry) -> bool:
    for decision in entry.runtime_data.decisions.values():
        decision.async_stop()
    await entry.runtime_data.counter.async_save()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    await Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}").async_remove()
