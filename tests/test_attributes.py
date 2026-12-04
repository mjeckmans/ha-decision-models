"""An attribute read as a reading, and clear cases that test an attribute."""

from datetime import timedelta

import pytest
import voluptuous as vol
from homeassistant.components.recorder import get_instance
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from custom_components.decision_models import rules as r
from custom_components.decision_models.const import CONF_ENTITY_FACTS
from custom_components.decision_models.history import async_history

from .test_use_cases import THERMOSTAT, answers, decide, home  # noqa: F401

ROOM = {
    "entity": THERMOSTAT,
    "attribute": "current_temperature",
    "unit": "°C",
    "bands": {"cold": 18, "comfortable": 23, "warm": None},
}


def thermostat(hass, temperature, action="heating", state="heat"):
    hass.states.async_set(
        THERMOSTAT,
        state,
        {
            "friendly_name": "Thermostat",
            "current_temperature": temperature,
            "temperature": 21,
            "hvac_action": action,
        },
    )


async def test_an_attribute_is_read_as_a_reading_with_its_own_band(hass, home):
    thermostat(hass, 17.5)
    seen = await decide(
        hass,
        entities=[ROOM, {"entity": THERMOSTAT, "attributes": ["hvac_action"]}],
        questions={"q": "?"},
        only_when_changed=True,
        preview=True,
    )
    assert seen["state"]["facts"] == [
        "Thermostat current temperature: 17.5 °C, cold (below 18 °C).",
        "Thermostat: heat. Hvac action: heating.",
    ]
    assert seen["watching"] == {
        "Thermostat current temperature": "band",
        "Thermostat": "state, attributes: hvac action",
    }


async def test_an_attribute_reading_is_asked_about_again_when_its_band_changes(
    hass, aioclient_mock, home
):
    answers(aioclient_mock, q={"type": "noul", "noul": 0.8})
    call = {"entities": [ROOM], "questions": {"q": "Too cold?"}, "only_when_changed": True}
    thermostat(hass, 17.5)
    assert "skipped" not in await decide(hass, **call)
    thermostat(hass, 17.8)
    assert (await decide(hass, **call))["skipped"] is True
    thermostat(hass, 19)
    again = await decide(hass, **call)
    assert again["asked_because"] == [
        "Thermostat current temperature: cold (below 18 °C) → comfortable (18 to 23 °C)"
    ]


async def test_an_attribute_that_is_missing_reads_as_unknown(hass, home):
    hass.states.async_set(THERMOSTAT, "off", {"friendly_name": "Thermostat"})
    seen = await decide(hass, entities=[ROOM], questions={"q": "?"}, preview=True)
    assert seen["state"]["facts"] == ["Thermostat current temperature: unknown."]


async def test_stored_meanings_of_the_entity_do_not_reach_its_attribute_row(hass, home):
    hass.config_entries.async_update_entry(
        home, options={**home.options, CONF_ENTITY_FACTS: {THERMOSTAT: {"in_state": True}}}
    )
    await hass.async_block_till_done()
    thermostat(hass, 20)
    row = {"entity": THERMOSTAT, "attribute": "current_temperature"}
    seen = await decide(hass, entities=[row, THERMOSTAT], questions={"q": "?"}, preview=True)
    first, second = seen["state"]["facts"]
    assert first == "Thermostat current temperature: 20."
    assert second.startswith("Thermostat: heat for ")


async def test_an_attributes_history_comes_from_the_recorder(recorder_mock, hass, freezer):
    start = dt_util.now()
    for minutes, value in ((0, 17.0), (20, 18.0), (40, 19.5)):
        freezer.move_to(start + timedelta(minutes=minutes))
        # The state stays "heat": only the attribute moves.
        hass.states.async_set("climate.room", "heat", {"current_temperature": value})
        await hass.async_block_till_done()
    await get_instance(hass).async_block_till_done()
    freezer.move_to(start + timedelta(minutes=45))

    history = await async_history(
        hass, "climate.room", start + timedelta(minutes=10), "current_temperature"
    )
    assert [state for _, state in history] == ["17", "18", "19.5"]


async def test_an_attribute_reading_has_a_trend(recorder_mock, hass, home, freezer):
    start = dt_util.now()
    for minutes, value in ((0, 21.0), (20, 20.0), (40, 18.5)):
        freezer.move_to(start + timedelta(minutes=minutes))
        thermostat(hass, value)
        await hass.async_block_till_done()
    await get_instance(hass).async_block_till_done()
    freezer.move_to(start + timedelta(minutes=45))
    seen = await decide(
        hass,
        entities=[{**ROOM, "change": [30], "quickly": 1}],
        questions={"q": "?"},
        preview=True,
    )
    assert seen["state"]["facts"] == [
        "Thermostat current temperature: 18.5 °C, comfortable (18 to 23 °C). "
        "Change: -2.5 °C in the last 30 minutes: falling quickly."
    ]


# ------------------------------------------------------------- clear cases


def rule(**condition):
    return {"name": "case", "when": {"entity": THERMOSTAT, **condition}, "answer": False}


async def settled(hass, entities, **condition):
    result = await decide(
        hass, entities=entities, questions={"q": "Is the heating struggling?"},
        rules=[rule(**condition)],
    )  # fmt: skip
    return result["decided_by"]


async def test_a_clear_case_tests_an_attribute_read_as_a_reading(hass, aioclient_mock, home):
    answers(aioclient_mock, q={"type": "noul", "noul": 0.8})
    thermostat(hass, 21.5)
    assert await settled(hass, [ROOM], attribute="current_temperature", band="comfortable") == (
        "rules"
    )
    assert await settled(hass, [ROOM], attribute="current_temperature", above=22) == "model"
    assert await settled(hass, [ROOM], attribute="current_temperature", below=22) == "rules"


async def test_a_clear_case_tests_an_attribute_that_is_sent_along(hass, aioclient_mock, home):
    answers(aioclient_mock, q={"type": "noul", "noul": 0.8})
    sent = [{"entity": THERMOSTAT, "attributes": ["hvac_action", "current_temperature"]}]
    thermostat(hass, 21.5, action="idle")
    assert await settled(hass, sent, attribute="hvac_action", state="idle or off") == "rules"
    assert await settled(hass, sent, attribute="hvac_action", state="heating") == "model"
    assert await settled(hass, sent, attribute="current_temperature", above=21) == "rules"
    # The state itself is still tested when no attribute is named.
    assert await settled(hass, sent, state="heat") == "rules"
    hass.states.async_set(THERMOSTAT, "unavailable", {"friendly_name": "Thermostat"})
    assert await settled(hass, sent, attribute="hvac_action", state="idle") == "model"


@pytest.mark.parametrize(
    ("entities", "condition", "reason"),
    [
        (
            [THERMOSTAT],
            {"attribute": "hvac_action", "state": "idle"},
            "climate.living_room's hvac_action is not among what this call sends",
        ),
        (
            [{"entity": THERMOSTAT, "attributes": ["current_temperature"]}],
            {"attribute": "current_temperature", "band": "cold"},
            "needs a row that reads this attribute in place of the state",
        ),
        (
            [{"entity": THERMOSTAT, "attribute": "current_temperature"}],
            {"attribute": "current_temperature", "band": "cold"},
            "climate.living_room's current_temperature has no bands",
        ),
    ],
)
async def test_a_clear_case_about_an_attribute_the_call_lacks_is_refused(
    hass, home, entities, condition, reason
):
    thermostat(hass, 21.5)
    with pytest.raises(HomeAssistantError, match=reason):
        await settled(hass, entities, **condition)


def test_a_condition_cannot_ask_how_long_an_attribute_has_had_its_value():
    with pytest.raises(vol.Invalid, match="how long an attribute"):
        r.RULE_SCHEMA(rule(attribute="hvac_action", state="idle", for_at_least=10))
    with pytest.raises(vol.Invalid, match="needs an 'entity'"):
        r.RULE_SCHEMA({"when": {"attribute": "hvac_action"}, "answer": True})
