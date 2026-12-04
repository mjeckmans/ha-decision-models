"""A yes/no decision as a binary sensor."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import DecisionModelsConfigEntry
from .const import TYPE_NOUL
from .entity import DecisionEntity

# The entities only show an answer the decision already holds.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecisionModelsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    for subentry_id, decision in entry.runtime_data.decisions.items():
        if decision.kind == TYPE_NOUL:
            async_add_entities([DecisionBinarySensor(decision)], config_subentry_id=subentry_id)


class DecisionBinarySensor(DecisionEntity, BinarySensorEntity):
    """On while the model says yes."""

    platform_domain = "binary_sensor"

    def __init__(self, decision) -> None:
        super().__init__(decision)
        self._attr_translation_key = "decision_trial" if decision.trial else "decision"

    @property
    def is_on(self) -> bool | None:
        return self.decision.value
