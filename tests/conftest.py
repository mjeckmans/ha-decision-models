"""Shared test setup."""

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.decision_models.const import (
    CONF_ACCOUNT_ID,
    CONF_ALLOWED_ENTITIES,
    CONF_API_TOKEN,
    CONF_DAILY_LIMIT,
    DOMAIN,
)

ACCOUNT = "acc123"
CLEF_FLASH_URL = (
    f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/ai/run/@cf/cloudflare/clef-flash"
)
CLEF_URL = f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/ai/run/@cf/cloudflare/clef"
CLAIRIC_URL = (
    f"https://api.cloudflare.com/client/v4/accounts/{ACCOUNT}/ai/run/@cf/cloudflare/clairic"
)

TEST_ANSWER = {"success": True, "result": {"answers": {"on": {"type": "noul", "noul": 0.99}}}}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(request):
    """Let Home Assistant load the integration under test.

    A test that wants the recorder must get it before Home Assistant itself
    is set up, so it is asked for first.
    """
    if "recorder_mock" in request.fixturenames:
        request.getfixturevalue("recorder_mock")
    request.getfixturevalue("enable_custom_integrations")


@pytest.fixture
async def entry(hass, aioclient_mock):
    """A set-up account that may send one sensor and allows three calls a day."""
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT,
        title="Workers AI",
        data={CONF_ACCOUNT_ID: ACCOUNT, CONF_API_TOKEN: "secret-token"},
        options={CONF_ALLOWED_ENTITIES: ["sensor.co2"], CONF_DAILY_LIMIT: 3},
    )
    config_entry.add_to_hass(hass)
    aioclient_mock.post(CLEF_FLASH_URL, json=TEST_ANSWER)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    aioclient_mock.clear_requests()
    return config_entry
