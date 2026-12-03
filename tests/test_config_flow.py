"""The setup dialog."""

from homeassistant.config_entries import SOURCE_USER
from homeassistant.data_entry_flow import FlowResultType

from custom_components.decision_models.const import (
    CONF_ACCOUNT_ID,
    CONF_ALLOWED_ENTITIES,
    CONF_API_TOKEN,
    CONF_PROVIDER,
    DOMAIN,
)

from .conftest import ACCOUNT, CLEF_FLASH_URL

ANSWER = {"success": True, "result": {"answers": {"on": {"type": "noul", "noul": 0.99}}}}
INPUT = {CONF_ACCOUNT_ID: f" {ACCOUNT} ", CONF_API_TOKEN: "secret-token"}


async def start(hass):
    """Open the setup dialog and pick Cloudflare from the menu."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "cloudflare"}
    )


async def test_setup_checks_the_token_and_creates_the_entry(hass, aioclient_mock):
    aioclient_mock.post(CLEF_FLASH_URL, json=ANSWER)
    result = await start(hass)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        CONF_PROVIDER: "cloudflare",
        CONF_ACCOUNT_ID: ACCOUNT,
        CONF_API_TOKEN: "secret-token",
    }
    assert aioclient_mock.mock_calls[0][3]["Authorization"] == "Bearer secret-token"


async def test_a_rejected_token_is_reported_and_can_be_corrected(hass, aioclient_mock):
    aioclient_mock.post(
        CLEF_FLASH_URL,
        status=401,
        json={"success": False, "errors": [{"message": "Authentication error"}]},
    )
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}

    aioclient_mock.clear_requests()
    aioclient_mock.post(CLEF_FLASH_URL, json=ANSWER)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_a_failing_test_request_is_reported(hass, aioclient_mock):
    aioclient_mock.post(CLEF_FLASH_URL, status=500, text="oops")
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_the_same_account_cannot_be_added_twice(hass, entry):
    result = await start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_options_store_the_allow_list(hass, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ALLOWED_ENTITIES: ["sensor.co2", "sensor.humidity"],
            "model": "clef",
            "daily_limit": 50,
            "timeout": 5,
            "uncertain_band": 0.2,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_ALLOWED_ENTITIES] == ["sensor.co2", "sensor.humidity"]
    assert entry.options["model"] == "clef"


async def test_reauthentication_replaces_the_token(hass, entry, aioclient_mock):
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    aioclient_mock.post(CLEF_FLASH_URL, status=403, json={"success": False, "errors": []})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    aioclient_mock.clear_requests()
    aioclient_mock.post(CLEF_FLASH_URL, json=ANSWER)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: " new-token "}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data == {CONF_ACCOUNT_ID: ACCOUNT, CONF_API_TOKEN: "new-token"}


async def test_reconfiguring_replaces_the_token(hass, entry, aioclient_mock):
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    aioclient_mock.post(CLEF_FLASH_URL, json=ANSWER)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_API_TOKEN: "new-token"}
    )
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_API_TOKEN] == "new-token"
