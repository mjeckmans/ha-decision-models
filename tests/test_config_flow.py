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


def options_form(**readings):
    return {
        CONF_ALLOWED_ENTITIES: ["sensor.co2", "sensor.humidity"],
        "model": "clef",
        "readings": readings,
        "limits": {"daily_limit": 50, "timeout": 5, "uncertain_band": 20},
    }


async def test_options_store_the_allow_list(hass, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(result["flow_id"], options_form())
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_ALLOWED_ENTITIES] == ["sensor.co2", "sensor.humidity"]
    assert entry.options["model"] == "clef"
    # Shown in percent, stored as a fraction; the sections are not stored.
    assert entry.options["uncertain_band"] == 0.2
    assert entry.options["daily_limit"] == 50
    assert "limits" not in entry.options


async def test_options_take_readings_and_periods_as_rows(hass, entry):
    rows = [
        {
            "entity": "sensor.co2",
            "bands": [{"name": "fresh", "up_to": 800}, {"name": "stale"}],
            "step": 50,
        }
    ]
    periods = [{"name": "night", "from": "23:00:00", "to": "07:00:00"}]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], options_form(entity_facts=rows, periods=periods)
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    stored = entry.options["entity_facts"]["sensor.co2"]
    assert stored["step"] == 50
    assert list(stored["bands"]) == ["fresh", "stale"]
    assert entry.options["periods"][0]["name"] == "night"
    # Opening the settings again shows the same rows.
    from custom_components.decision_models.config_flow import _options_to_form

    shown = _options_to_form(entry.options)
    assert shown["readings"]["entity_facts"][0]["entity"] == "sensor.co2"
    assert shown["readings"]["entity_facts"][0]["bands"][0] == {"name": "fresh", "up_to": 800}
    assert shown["limits"]["uncertain_band"] == 20


async def test_options_refuse_a_reading_for_an_entity_that_may_not_be_sent(hass, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], options_form(entity_facts=[{"entity": "sensor.secret", "step": 1}])
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "facts_entity_not_allowed"}
    assert result["description_placeholders"]["problem"] == "sensor.secret"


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
