"""Diagnostics: the settings and today's call count, without the secrets."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import DecisionModelsConfigEntry
from .const import CONF_ACCOUNT_ID, CONF_API_TOKEN

TO_REDACT = {CONF_ACCOUNT_ID, CONF_API_TOKEN, "base_url"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: DecisionModelsConfigEntry
) -> dict[str, Any]:
    return {
        "data": async_redact_data(dict(entry.data), TO_REDACT),
        "options": dict(entry.options),
        "calls_today": entry.runtime_data.counter.count,
    }
