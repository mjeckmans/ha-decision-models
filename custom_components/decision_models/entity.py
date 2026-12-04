"""What the entities of one decision share."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .decision import Decision, label_of


class DecisionEntity(Entity):
    """An entity that shows a decision's answer and follows it."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, decision: Decision, key: str | None = None) -> None:
        self.decision = decision
        suffix = f"_{key}" if key else ""
        self._attr_unique_id = f"{decision.subentry_id}{suffix}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, decision.subentry_id)},
            name=decision.title,
            manufacturer="Decision Models",
            model="Decision",
            entry_type=DeviceEntryType.SERVICE,
        )
        # The entity keeps its id when the trial ends; only its name says "trial".
        self.entity_id = f"{self.platform_domain}.{label_of(decision.title)}{suffix}"

    platform_domain = ""

    @property
    def available(self) -> bool:
        return self.decision.available

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return self.decision.attributes

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.decision.async_listen(self.async_write_ha_state))

    async def async_update(self) -> None:
        """Asked for by homeassistant.update_entity: ask now, whatever changed."""
        await self.decision.async_ask(force=True)
