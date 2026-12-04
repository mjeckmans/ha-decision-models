"""Asking only when what the facts say has changed."""

from datetime import timedelta
from unittest.mock import patch

from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_capture_events

from custom_components.decision_models import change
from custom_components.decision_models.const import (
    CONF_ALLOWED_ENTITIES,
    CONF_ENTITY_FACTS,
    CONF_PERIODS,
    DOMAIN,
    EVENT_RESULT,
)

from .conftest import CLEF_FLASH_URL

BANDS = {"fresh": 800.0, "acceptable": 1000.0, "stale": 1400.0, "very stale": None}
QUESTIONS = {"needs_air": "Does the air in this room need to be exchanged?"}
YES = {"success": True, "result": {"answers": {"needs_air": {"type": "noul", "noul": 0.9}}}}
HISTORY = "custom_components.decision_models.state.async_history"


# ------------------------------------------------------------ pure parts


def snap(spec, **described):
    one = {"name": "CO2", "state": "1250", "unit": "ppm", **described}
    return change.snapshot([spec], [one], questions=QUESTIONS, model="clef-flash")


def test_the_first_time_always_asks():
    spec = {"entity": "sensor.co2"}
    assert change.reasons(None, snap(spec), [spec]) == [change.FIRST_TIME]


def test_a_bare_number_is_not_watched():
    spec = {"entity": "sensor.co2"}
    assert change.reasons(snap(spec, state="1250"), snap(spec, state="1900"), [spec]) == []
    assert change.watching([spec], snap(spec)) == {
        "CO2": "not watched: a number needs bands or a step"
    }


def test_a_number_inside_its_band_is_no_change_and_another_band_is():
    spec = {"entity": "sensor.co2", "bands": BANDS}
    before = snap(spec, state="1250", level="stale (1000 to 1400 ppm)")
    same = snap(spec, state="1251", level="stale (1000 to 1400 ppm)")
    other = snap(spec, state="1410", level="very stale (above 1400 ppm)")
    assert change.reasons(before, same, [spec]) == []
    assert change.reasons(before, other, [spec]) == [
        "CO2: stale (1000 to 1400 ppm) → very stale (above 1400 ppm)"
    ]
    assert change.watching([spec], before) == {"CO2": "band"}


def test_a_step_counts_from_the_reading_last_asked_about():
    spec = {"entity": "sensor.co2", "step": 50.0}
    before = snap(spec, state="1250")
    assert change.reasons(before, snap(spec, state="1299"), [spec]) == []
    assert change.reasons(before, snap(spec, state="1200"), [spec]) == [
        "CO2: 1250 ppm → 1200 ppm (step 50)"
    ]
    assert change.watching([spec], before) == {"CO2": "step of 50 ppm"}


def test_the_trend_word_counts_only_with_a_limit_for_quickly():
    with_limit = {"entity": "sensor.co2", "bands": BANDS, "change": [30], "quickly": 100.0}
    before = snap(with_limit, level="stale", trend="steady")
    after = snap(with_limit, level="stale", trend="rising quickly")
    assert change.reasons(before, after, [with_limit]) == ["CO2: steady → rising quickly"]
    assert change.watching([with_limit], before) == {"CO2": "band, trend"}

    direction_only = {"entity": "sensor.co2", "change": [30]}
    before = snap(direction_only, trend="rising")
    after = snap(direction_only, trend="falling")
    assert change.reasons(before, after, [direction_only]) == []


def test_a_state_that_is_not_a_number_counts_as_it_is():
    spec = {"entity": "binary_sensor.door", "changes": 10}
    before = change.snapshot([spec], [{"name": "Door", "state": "closed", "changes_10_min": 0}])
    after = change.snapshot([spec], [{"name": "Door", "state": "open", "changes_10_min": 1}])
    assert change.reasons(before, after, [spec]) == [
        "Door: closed → open",
        "Door: number of changes differs",
    ]
    assert change.watching([spec], before) == {"Door": "state, number of changes"}


def test_a_reading_that_goes_away_counts():
    spec = {"entity": "sensor.co2", "bands": BANDS}
    before = snap(spec, state="1250", level="stale")
    after = snap(spec, state="unavailable")
    assert change.reasons(before, after, [spec]) == ["CO2: 1250 → unavailable"]


def test_periods_context_questions_model_and_entities_count():
    spec = {"entity": "sensor.co2"}
    one = [{"name": "CO2", "state": "1250"}]
    before = change.snapshot([spec], one, periods=["night"], context="a", questions=1, model="x")
    after = change.snapshot([spec], one, periods=[], context="b", questions=2, model="y")
    assert change.reasons(before, after, [spec]) == [
        "model changed",
        "questions changed",
        "context changed",
        "periods: night → none",
    ]
    other = change.snapshot([{"entity": "sensor.other"}], one)
    assert "entities changed" in change.reasons(before, other, [spec])


# -------------------------------------------------------- through the action


async def call(hass, **data):
    return await hass.services.async_call(
        DOMAIN, "decide", data, blocking=True, return_response=True
    )


def co2(hass, value):
    hass.states.async_set(
        "sensor.co2", value, {"friendly_name": "Bedroom CO2", "unit_of_measurement": "ppm"}
    )


def allow(hass, entry, **options):
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_ALLOWED_ENTITIES: ["sensor.co2"], **options}
    )


async def test_a_small_move_is_skipped_and_the_last_answer_returned(hass, entry, aioclient_mock):
    allow(hass, entry)
    aioclient_mock.post(CLEF_FLASH_URL, json=YES)
    events = async_capture_events(hass, EVENT_RESULT)
    watched = {
        "entities": [{"entity": "sensor.co2", "bands": BANDS}],
        "questions": QUESTIONS,
        "label": "air",
        "only_when_changed": True,
    }

    co2(hass, "1250")
    first = await call(hass, **watched)
    assert first["asked_because"] == [change.FIRST_TIME]
    assert first["answers"]["needs_air"]["yes"] is True

    co2(hass, "1251")
    second = await call(hass, **watched)
    assert second["skipped"] is True
    assert second["answers"] == first["answers"]
    assert second["label"] == "air"
    assert "asked_at" in second
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 1
    assert len(events) == 1
    assert entry.runtime_data.counter.count == 1

    co2(hass, "1450")
    third = await call(hass, **watched)
    assert third["asked_because"] == [
        "Bedroom CO2: stale (1000 to 1400 ppm) → very stale (1400 ppm or more)"
    ]
    assert aioclient_mock.call_count == 2


async def test_without_the_switch_every_call_asks(hass, entry, aioclient_mock):
    allow(hass, entry)
    aioclient_mock.post(CLEF_FLASH_URL, json=YES)
    co2(hass, "1250")
    for _ in range(2):
        answer = await call(hass, entities=["sensor.co2"], questions=QUESTIONS, label="air")
        assert "skipped" not in answer
        assert "asked_because" not in answer
    assert aioclient_mock.call_count == 2


async def test_a_stored_step_and_asking_again_after_a_while(hass, entry, aioclient_mock):
    allow(hass, entry, **{CONF_ENTITY_FACTS: {"sensor.co2": {"step": 50.0}}})
    aioclient_mock.post(CLEF_FLASH_URL, json=YES)
    watched = {
        "entities": ["sensor.co2"],
        "questions": QUESTIONS,
        "only_when_changed": True,
        "ask_again_after": 60,
    }
    co2(hass, "1250")
    await call(hass, **watched)
    co2(hass, "1280")
    assert (await call(hass, **watched))["skipped"] is True
    co2(hass, "1310")
    assert (await call(hass, **watched))["asked_because"] == [
        "Bedroom CO2: 1250 ppm → 1310 ppm (step 50)"
    ]
    later = dt_util.utcnow() + timedelta(minutes=61)
    with patch("custom_components.decision_models.services.dt_util.utcnow", return_value=later):
        again = await call(hass, **watched)
    assert again["asked_because"] == ["last asked more than 60 minutes ago"]


async def test_a_failed_call_is_not_remembered(hass, entry, aioclient_mock):
    allow(hass, entry)
    aioclient_mock.post(CLEF_FLASH_URL, status=500)
    watched = {
        "entities": [{"entity": "sensor.co2", "bands": BANDS}],
        "questions": QUESTIONS,
        "label": "air",
        "only_when_changed": True,
        "on_error": "return",
    }
    co2(hass, "1250")
    assert (await call(hass, **watched))["ok"] is False
    aioclient_mock.clear_requests()
    aioclient_mock.post(CLEF_FLASH_URL, json=YES)
    again = await call(hass, **watched)
    assert again["ok"] is True
    assert again["asked_because"] == [change.FIRST_TIME]


async def test_preview_says_whether_it_would_ask_and_what_is_watched(hass, entry, aioclient_mock):
    allow(hass, entry, **{CONF_PERIODS: [{"name": "all day", "from": "00:00", "to": "23:59"}]})
    aioclient_mock.post(CLEF_FLASH_URL, json=YES)
    watched = {
        "entities": [{"entity": "sensor.co2", "bands": BANDS}],
        "questions": QUESTIONS,
        "label": "air",
        "only_when_changed": True,
    }
    co2(hass, "1250")
    before = await call(hass, preview=True, **watched)
    assert before["would_ask"] is True
    assert before["because"] == [change.FIRST_TIME]
    assert before["watching"] == {"Bedroom CO2": "band"}
    await call(hass, **watched)
    after = await call(hass, preview=True, **watched)
    assert after["would_ask"] is False
    assert after["because"] == []
    plain = await call(hass, preview=True, entities=["sensor.co2"], questions=QUESTIONS)
    assert "would_ask" not in plain


async def test_a_calls_own_periods_replace_the_stored_ones(hass, entry, aioclient_mock):
    allow(hass, entry, **{CONF_PERIODS: [{"name": "stored", "from": "00:00", "to": "23:59"}]})
    co2(hass, "1250")
    base = {"entities": ["sensor.co2"], "questions": QUESTIONS, "preview": True}
    assert (await call(hass, **base))["state"]["periods"] == ["stored (00:00 to 23:59)"]
    own = await call(hass, periods=[{"name": "mine", "from": "0:00", "to": "23:59"}], **base)
    assert own["state"]["periods"] == ["mine (00:00 to 23:59)"]
    # An empty list is a blueprint's unset input: the stored periods apply.
    unset = await call(hass, periods=[], **base)
    assert unset["state"]["periods"] == ["stored (00:00 to 23:59)"]


async def test_among_sentences_a_period_is_a_sentence(hass, entry, aioclient_mock):
    allow(hass, entry)
    co2(hass, "1250")
    preview = await call(
        hass,
        entities=[{"entity": "sensor.co2", "bands": BANDS}],
        questions=QUESTIONS,
        periods=[{"name": "all day", "from": "00:00", "to": "23:59"}],
        preview=True,
    )
    assert "periods" not in preview["state"]
    assert preview["state"]["facts"] == [
        "Bedroom CO2: 1250 ppm, stale (1000 to 1400 ppm).",
        "Time of day: all day (00:00 to 23:59).",
    ]


async def test_a_rule_that_now_answers_differently_is_never_hidden_by_the_last_answer(
    hass, entry, aioclient_mock
):
    """A rule can turn on a limit that no band or step marks: 990 and 1010 around 1000."""
    allow(hass, entry)
    events = async_capture_events(hass, EVENT_RESULT)
    watched = {
        "entities": ["sensor.co2"],
        "questions": QUESTIONS,
        "label": "limit",
        "only_when_changed": True,
        "rules": [
            {"when": {"entity": "sensor.co2", "below": 1000}, "answers": {"needs_air": False}},
            {"when": {"entity": "sensor.co2", "above": 1000}, "answers": {"needs_air": True}},
        ],
    }
    co2(hass, "990")
    first = await call(hass, **watched)
    assert first["answers"]["needs_air"]["yes"] is False

    co2(hass, "1010")
    second = await call(hass, **watched)
    assert "skipped" not in second
    assert second["answers"]["needs_air"]["yes"] is True
    assert second["asked_because"] == ["a rule now answers differently"]

    co2(hass, "1011")
    third = await call(hass, **watched)
    assert third["skipped"] is True
    assert third["answers"]["needs_air"]["yes"] is True
    await hass.async_block_till_done()
    assert aioclient_mock.call_count == 0
    # Why a call was asked again names readings; that stays out of the recorded event.
    assert all("asked_because" not in event.data for event in events)
