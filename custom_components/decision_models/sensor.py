"""Sensors: today's model calls, and the answers of decisions."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import DecisionModelsConfigEntry
from .const import DOMAIN, SIGNAL_CALLS, TYPE_CHOICE, TYPE_NOUL
from .decision import Decision
from .entity import DecisionEntity

# The sensor only reports a counter kept in memory.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: DecisionModelsConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([CallsTodaySensor(entry)])
    for subentry_id, decision in entry.runtime_data.decisions.items():
        entities: list[SensorEntity]
        if decision.kind == TYPE_NOUL:
            entities = [DecisionProbabilitySensor(decision)]
        elif decision.kind == TYPE_CHOICE:
            entities = [DecisionChoiceSensor(decision)]
        else:
            entities = [DecisionScoreSensor(decision)]
        async_add_entities(entities, config_subentry_id=subentry_id)


class DecisionProbabilitySensor(DecisionEntity, SensorEntity):
    """How sure the model is of yes, in percent, for graphs."""

    platform_domain = "sensor"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 0

    def __init__(self, decision: Decision) -> None:
        super().__init__(decision, "probability")
        self._attr_translation_key = "probability_trial" if decision.trial else "probability"

    @property
    def native_value(self) -> float | None:
        answer = self.decision.answer
        if answer is None or answer.get("probability") is None:
            return None
        return round(float(answer["probability"]) * 100, 1)


class DecisionChoiceSensor(DecisionEntity, SensorEntity):
    """The option the model chose."""

    platform_domain = "sensor"
    _attr_device_class = SensorDeviceClass.ENUM

    def __init__(self, decision: Decision) -> None:
        super().__init__(decision)
        self._attr_translation_key = "decision_trial" if decision.trial else "decision"
        self._attr_options = decision.options

    @property
    def native_value(self) -> str | None:
        return self.decision.value


class DecisionScoreSensor(DecisionEntity, SensorEntity):
    """The level the model gave, from 0 up."""

    platform_domain = "sensor"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2

    def __init__(self, decision: Decision) -> None:
        super().__init__(decision)
        self._attr_translation_key = "decision_trial" if decision.trial else "decision"

    @property
    def native_value(self) -> float | None:
        return self.decision.value


class CallsTodaySensor(SensorEntity):
    """How many times a model was called today."""

    _attr_has_entity_name = True
    _attr_translation_key = "calls_today"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_should_poll = False

    def __init__(self, entry: DecisionModelsConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_calls_today"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="Cloudflare",
            model="Clef and Clairic",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def native_value(self) -> int:
        return self._entry.runtime_data.counter.count

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                SIGNAL_CALLS.format(self._entry.entry_id),
                self.async_write_ha_state,
            )
        )
