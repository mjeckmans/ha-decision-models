"""Builds the "state" a decision model reads from Home Assistant entities."""

from __future__ import annotations

from typing import Any

from homeassistant.const import ATTR_FRIENDLY_NAME, ATTR_UNIT_OF_MEASUREMENT
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util


def build_state(
    hass: HomeAssistant, entity_ids: list[str], context: Any = None
) -> dict[str, Any]:
    """Describe the given entities, the time and any extra context.

    Only what is listed here leaves Home Assistant: for each entity its name,
    area, state, unit and how long ago it last changed.
    """
    now = dt_util.now()
    state: dict[str, Any] = {"time": now.strftime("%A %Y-%m-%d %H:%M")}
    if entity_ids:
        state["entities"] = [_describe(hass, entity_id, now) for entity_id in entity_ids]
    if context not in (None, "", {}, []):
        state["context"] = context
    return state


def _describe(hass: HomeAssistant, entity_id: str, now) -> dict[str, Any]:
    current = hass.states.get(entity_id)
    if current is None:
        return {"name": entity_id, "state": "unknown"}
    described: dict[str, Any] = {
        "name": current.attributes.get(ATTR_FRIENDLY_NAME) or entity_id,
        "state": current.state,
    }
    if unit := current.attributes.get(ATTR_UNIT_OF_MEASUREMENT):
        described["unit"] = unit
    if area := _area_name(hass, entity_id):
        described["area"] = area
    minutes = int((now - current.last_changed).total_seconds() // 60)
    described["changed_minutes_ago"] = max(minutes, 0)
    return described


def _area_name(hass: HomeAssistant, entity_id: str) -> str | None:
    entry = er.async_get(hass).async_get(entity_id)
    if entry is None:
        return None
    area_id = entry.area_id
    if area_id is None and entry.device_id:
        device = dr.async_get(hass).async_get(entry.device_id)
        area_id = device.area_id if device else None
    if area_id is None:
        return None
    area = ar.async_get(hass).async_get_area(area_id)
    return area.name if area else None
