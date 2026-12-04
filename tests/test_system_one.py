"""A System One compatible server as the provider (hosted, or local)."""

import pytest
from homeassistant.config_entries import SOURCE_USER, ConfigEntryState
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.decision_models.const import (
    CONF_ALLOWED_ENTITIES,
    CONF_API_TOKEN,
    CONF_BASE_URL,
    CONF_MODEL,
    CONF_PROVIDER,
    DOMAIN,
)
from custom_components.decision_models.providers import normalize_base_url

BASE = "http://192.168.1.20:11434"
URL = BASE + "/v1/systemone"
ANSWER = {
    "model": "clef-flash:9b",
    "answers": {"on": {"type": "noul", "noul": 0.97}},
    "usage": {"input_tokens": 12, "output_tokens": 1},
}
DATA = {CONF_PROVIDER: "system_one", CONF_BASE_URL: BASE, CONF_MODEL: "clef-flash:9b"}


@pytest.fixture
async def server(hass, aioclient_mock):
    """A set-up local server without a key."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BASE,
        title="192.168.1.20",
        data=DATA,
        options={CONF_ALLOWED_ENTITIES: ["sensor.co2"]},
    )
    config_entry.add_to_hass(hass)
    aioclient_mock.post(URL, json=ANSWER)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    aioclient_mock.clear_requests()
    return config_entry


async def start(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "system_one"}
    )


@pytest.mark.parametrize(
    "typed",
    [BASE, BASE + "/", BASE + "/v1", BASE + "/v1/", BASE + "/v1/systemone", f"  {BASE} "],
)
def test_an_address_is_tidied_however_it_is_typed(typed):
    assert normalize_base_url(typed) == BASE


async def test_setup_without_a_key_sends_no_authorization(hass, aioclient_mock):
    aioclient_mock.post(URL, json=ANSWER)
    result = await start(hass)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: BASE + "/v1/", CONF_MODEL: " clef-flash:9b "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "192.168.1.20"
    assert result["data"] == DATA
    # setup check and the entry's own start-up check
    assert "Authorization" not in (aioclient_mock.mock_calls[0][3] or {})
    assert aioclient_mock.mock_calls[0][2]["model"] == "clef-flash:9b"


async def test_setup_with_a_key_sends_it_as_bearer(hass, aioclient_mock):
    aioclient_mock.post("https://decide.example.com/v1/systemone", json=ANSWER)
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_BASE_URL: "https://decide.example.com",
            CONF_MODEL: "jev-latest",
            CONF_API_TOKEN: "key-1",
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_API_TOKEN] == "key-1"
    assert aioclient_mock.mock_calls[0][3]["Authorization"] == "Bearer key-1"


async def test_an_address_without_http_is_refused(hass, aioclient_mock):
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: "192.168.1.20:11434", CONF_MODEL: "m"}
    )
    assert result["errors"] == {CONF_BASE_URL: "invalid_url"}
    assert aioclient_mock.call_count == 0


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (401, {"error": {"message": "Authentication required."}}, "invalid_auth"),
        (404, {"error": "model not found, try pulling it first"}, "cannot_connect"),
    ],
)
async def test_setup_reports_a_refusal(hass, aioclient_mock, status, body, error):
    aioclient_mock.post(URL, status=status, json=body)
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: BASE, CONF_MODEL: "clef-flash:9b"}
    )
    assert result["errors"] == {"base": error}


async def test_the_same_server_cannot_be_added_twice(hass, server):
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: BASE + "/v1", CONF_MODEL: "other"}
    )
    assert result["type"] is FlowResultType.ABORT


async def test_decide_uses_the_same_answer_shape(hass, server, aioclient_mock):
    hass.states.async_set("sensor.co2", "1300", {"unit_of_measurement": "ppm"})
    aioclient_mock.post(
        URL,
        json={
            "model": "clef-flash:9b",
            "answers": {
                "air": {"type": "noul", "noul": 0.9},
                "level": {
                    "type": "score",
                    "score": 1.6,
                    "legend": {"0": "Fine", "1": "Soon", "2": "Now"},
                    "probabilities": {"0": 0.1, "1": 0.2, "2": 0.7},
                    "confidence": 0.4,
                },
            },
            "usage": {"input_tokens": 80, "output_tokens": 2},
        },
    )
    response = await hass.services.async_call(
        DOMAIN,
        "decide",
        {
            "entities": ["sensor.co2"],
            "questions": {
                "air": "Should the room be aired?",
                "level": {
                    "type": "score",
                    "instructions": "How urgent?",
                    "criteria": ["Fine", "Soon", "Now"],
                },
            },
        },
        blocking=True,
        return_response=True,
    )
    assert response["ok"] is True
    assert response["model"] == "clef-flash:9b"
    assert response["answers"]["air"]["yes"] is True
    assert response["answers"]["level"]["score"] == 1.6
    assert response["input_tokens"] == 80
    sent = aioclient_mock.mock_calls[0][2]
    assert set(sent) == {"model", "state", "questions"}
    assert sent["state"]["entities"][0]["state"] == "1300"


async def test_any_model_name_is_passed_on(hass, server, aioclient_mock):
    aioclient_mock.post(URL, json=ANSWER)
    await hass.services.async_call(
        DOMAIN,
        "decide",
        {"questions": {"on": "Is it on?"}, "model": "nimble"},
        blocking=True,
        return_response=True,
    )
    assert aioclient_mock.mock_calls[0][2]["model"] == "nimble"


async def test_a_server_error_text_reaches_the_automation(hass, server, aioclient_mock):
    aioclient_mock.post(URL, status=404, json={"error": "model 'x' not found"})
    with pytest.raises(HomeAssistantError, match="model 'x' not found"):
        await hass.services.async_call(
            DOMAIN,
            "decide",
            {"questions": {"on": "Is it on?"}},
            blocking=True,
            return_response=True,
        )


async def test_extract_is_refused_before_anything_is_sent(hass, server, aioclient_mock):
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "extract",
            {"text": "Order 12", "fields": {"order": "number"}},
            blocking=True,
            return_response=True,
        )
    assert aioclient_mock.call_count == 0


async def test_with_two_providers_one_must_be_named(hass, server, entry, aioclient_mock):
    aioclient_mock.post(URL, json=ANSWER)
    call = {"questions": {"on": "Is it on?"}}
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(DOMAIN, "decide", call, blocking=True, return_response=True)
    response = await hass.services.async_call(
        DOMAIN,
        "decide",
        {**call, "config_entry_id": server.entry_id},
        blocking=True,
        return_response=True,
    )
    assert response["model"] == "clef-flash:9b"


async def test_cloudflare_refuses_a_model_it_does_not_have(hass, entry, aioclient_mock):
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "decide",
            {"questions": {"on": "Is it on?"}, "model": "nimble"},
            blocking=True,
            return_response=True,
        )
    assert aioclient_mock.call_count == 0


async def test_reconfiguring_changes_the_model_and_keeps_the_key(hass, aioclient_mock):
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BASE,
        data={**DATA, CONF_API_TOKEN: "key-1"},
        options={CONF_MODEL: "clef-flash:9b"},
    )
    config_entry.add_to_hass(hass)
    aioclient_mock.post(URL, json=ANSWER)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    result = await config_entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure_system_one"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: BASE, CONF_MODEL: "clef:27b"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert config_entry.data[CONF_MODEL] == "clef:27b"
    assert config_entry.data[CONF_API_TOKEN] == "key-1"
    assert config_entry.options[CONF_MODEL] == "clef:27b"
    assert config_entry.state is ConfigEntryState.LOADED


async def test_the_options_take_any_model_name(hass, server):
    result = await hass.config_entries.options.async_init(server.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ALLOWED_ENTITIES: [],
            CONF_MODEL: "nimble",
            "readings": {},
            "limits": {"daily_limit": 5, "timeout": 120, "uncertain_band": 10},
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_MODEL] == "nimble"


async def test_reconfiguring_to_another_server_never_sends_it_the_stored_key(hass, aioclient_mock):
    """A key belongs to one scheme, host and port; an empty field keeps it only there."""
    other = "http://192.168.1.99:11434"
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BASE,
        data={**DATA, CONF_API_TOKEN: "key-1"},
        options={CONF_MODEL: "clef-flash:9b"},
    )
    config_entry.add_to_hass(hass)
    aioclient_mock.post(URL, json=ANSWER)
    aioclient_mock.post(other + "/v1/systemone", json=ANSWER)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    result = await config_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_BASE_URL: other, CONF_MODEL: "clef-flash:9b"}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    to_other = [one for one in aioclient_mock.mock_calls if str(one[1]).startswith(other)]
    assert to_other
    assert all("Authorization" not in (one[3] or {}) for one in to_other)
    assert CONF_API_TOKEN not in config_entry.data


async def test_an_unnamed_call_never_falls_through_to_another_provider(hass, entry, aioclient_mock):
    """With two providers set up, one of them not running, a call must name its provider."""
    resting = MockConfigEntry(
        domain=DOMAIN,
        unique_id=BASE,
        title="192.168.1.20",
        data=DATA,
        state=ConfigEntryState.SETUP_RETRY,
    )
    resting.add_to_hass(hass)
    call = {"questions": {"on": "Is it on?"}}
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(DOMAIN, "decide", call, blocking=True, return_response=True)
    assert raised.value.translation_key == "several_accounts"
    with pytest.raises(ServiceValidationError) as raised:
        await hass.services.async_call(
            DOMAIN,
            "decide",
            {**call, "config_entry_id": resting.entry_id},
            blocking=True,
            return_response=True,
        )
    assert raised.value.translation_key == "not_set_up"
    assert aioclient_mock.call_count == 0
