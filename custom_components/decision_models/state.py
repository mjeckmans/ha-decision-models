"""Builds the "state" a decision model reads from Home Assistant entities."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Any

from homeassistant.const import ATTR_DEVICE_CLASS, ATTR_FRIENDLY_NAME, ATTR_UNIT_OF_MEASUREMENT
from homeassistant.core import HomeAssistant, State, split_entity_id
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .facts import (
    FACT_KEYS,
    MOMENT_CLASSES,
    SPEC_ATTRIBUTE,
    SPEC_CHANGE,
    SPEC_CHANGES,
    SPEC_ENTITY,
    SPEC_IN_STATE,
    SPEC_RANGE,
    SPEC_UNIT,
    active_periods,
    entity_facts,
    reading,
    sentence,
    state_word,
    watched_bracket,
)
from .history import async_history

FORM_TEXT = "text"
FORM_FIELDS = "fields"
# Kept beside an entity's description for change.py, never sent.
WATCHED_BRACKET = "_bracket"


async def async_build_state(
    hass: HomeAssistant,
    specs: Sequence[Mapping[str, Any]],
    context: Any = None,
    *,
    periods: Sequence[Mapping[str, str]] = (),
    form: str | None = None,
) -> dict[str, Any]:
    """Describe the given entities, the time and any extra context.

    Only what is listed here leaves Home Assistant: for each entity its name,
    area, state, unit, how long ago it last changed, and the facts asked for
    about it. The facts are summaries; the history itself is never sent.

    With no facts asked for and no form named, the result is what version 0.1
    sent. Otherwise entities are written as sentences ("text", the default)
    or keep their fields with the facts added ("fields").
    """
    state, _, _ = await async_build(hass, specs, context, periods=periods, form=form)
    return state


def period_sentence(period: str) -> str:
    """A named period as it reads among the facts."""
    return f"Time of day: {period}."


async def async_build(
    hass: HomeAssistant,
    specs: Sequence[Mapping[str, Any]],
    context: Any = None,
    *,
    periods: Sequence[Mapping[str, str]] = (),
    form: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[str]]:
    """The state to send, each entity as described (same order), and the active periods."""
    now = dt_util.now()
    state: dict[str, Any] = {"time": now.strftime("%A %Y-%m-%d %H:%M")}
    active = active_periods(periods, now.time())
    with_facts = any(_has_facts(spec) or _is_moment(hass, spec) for spec in specs)
    if form is None:
        form = FORM_TEXT if with_facts else FORM_FIELDS
    described = [await _async_describe(hass, spec, now, plain=not with_facts) for spec in specs]
    if form == FORM_TEXT and (described or active):
        # Among sentences a period is a sentence too. Tried against real
        # models: as a field of its own next to the sentences it outweighed
        # the facts.
        state["facts"] = [
            *(sentence(one, spec) for one, spec in zip(described, specs, strict=True)),
            *(period_sentence(period) for period in active),
        ]
    else:
        if active:
            state["periods"] = active
        if described:
            state["entities"] = [
                {key: value for key, value in one.items() if not key.startswith("_")}
                for one in described
            ]
    if context not in (None, "", {}, []):
        state["context"] = context
    return state, described, active


def _is_moment(hass: HomeAssistant, spec: Mapping[str, Any]) -> bool:
    """A timestamp or a date: read as how far off it is, which is a fact."""
    current = hass.states.get(spec[SPEC_ENTITY])
    return current is not None and current.attributes.get(ATTR_DEVICE_CLASS) in MOMENT_CLASSES


def _has_facts(spec: Mapping[str, Any]) -> bool:
    return any(spec.get(key) for key in FACT_KEYS)


async def _async_describe(
    hass: HomeAssistant, spec: Mapping[str, Any], now, *, plain: bool
) -> dict[str, Any]:
    entity_id = spec[SPEC_ENTITY]
    current = hass.states.get(entity_id)
    if current is None:
        return {"name": entity_id, "state": "unknown"}
    if attribute := spec.get(SPEC_ATTRIBUTE):
        return await _async_describe_attribute(hass, spec, current, attribute, now)
    domain = split_entity_id(entity_id)[0]
    device_class = current.attributes.get(ATTR_DEVICE_CLASS)
    described: dict[str, Any] = {
        "name": current.attributes.get(ATTR_FRIENDLY_NAME) or entity_id,
        # Version 0.1 sent on/off as they are; keep that for calls without facts.
        "state": current.state if plain else state_word(current.state, domain, device_class),
    }
    unit = current.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    if unit:
        described["unit"] = unit
    if area := _area_name(hass, entity_id):
        described["area"] = area
    minutes = int((now - current.last_changed).total_seconds() // 60)
    described["changed_minutes_ago"] = max(minutes, 0)
    if plain:
        return described

    windows = [*spec.get(SPEC_CHANGE, ()), spec.get(SPEC_RANGE), spec.get(SPEC_CHANGES)]
    furthest = max((window for window in windows if window), default=0)
    history = (
        await async_history(hass, entity_id, now - timedelta(minutes=furthest)) if furthest else []
    )
    if watched := watched_bracket(
        state=current.state,
        device_class=device_class,
        last_changed=current.last_changed,
        now=now,
        spec=spec,
    ):
        # For noticing a change; not among what is sent.
        described[WATCHED_BRACKET] = watched
    described.update(
        entity_facts(
            state=current.state,
            unit=unit,
            domain=domain,
            device_class=device_class,
            last_changed=current.last_changed,
            now=now,
            spec=spec,
            history=history,
            attributes=current.attributes,
        )
    )
    return described


async def _async_describe_attribute(
    hass: HomeAssistant, spec: Mapping[str, Any], current: State, attribute: str, now
) -> dict[str, Any]:
    """One attribute of an entity, read as a reading with facts of its own.

    A thermostat's current temperature gets bands, a trend and a step the
    way a temperature sensor's state does. How long it has had its value is
    not known for an attribute, so that is never said.
    """
    entity_id = spec[SPEC_ENTITY]
    name = current.attributes.get(ATTR_FRIENDLY_NAME) or entity_id
    state = reading(current.attributes.get(attribute))
    described: dict[str, Any] = {
        "name": f"{name} {attribute.replace('_', ' ')}",
        "state": state_word(state, "", None),
    }
    unit = spec.get(SPEC_UNIT)
    if unit:
        described["unit"] = unit
    if area := _area_name(hass, entity_id):
        described["area"] = area
    windows = [*spec.get(SPEC_CHANGE, ()), spec.get(SPEC_RANGE), spec.get(SPEC_CHANGES)]
    furthest = max((window for window in windows if window), default=0)
    history = (
        await async_history(hass, entity_id, now - timedelta(minutes=furthest), attribute)
        if furthest
        else []
    )
    described.update(
        entity_facts(
            state=state,
            unit=unit,
            domain="",
            device_class=None,
            last_changed=current.last_updated,
            now=now,
            spec={key: value for key, value in spec.items() if key != SPEC_IN_STATE},
            history=history,
            attributes=current.attributes,
        )
    )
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
