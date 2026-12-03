"""Setting up, unloading and diagnostics."""

from homeassistant.config_entries import ConfigEntryState
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.decision_models.const import (
    CONF_ACCOUNT_ID,
    CONF_API_TOKEN,
    DOMAIN,
)
from custom_components.decision_models.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import ACCOUNT, CLEF_FLASH_URL


def new_entry(hass):
    config_entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT,
        data={CONF_ACCOUNT_ID: ACCOUNT, CONF_API_TOKEN: "secret-token"},
    )
    config_entry.add_to_hass(hass)
    return config_entry


async def test_a_rejected_token_at_startup_asks_for_a_new_one(hass, aioclient_mock):
    aioclient_mock.post(CLEF_FLASH_URL, status=401, json={"success": False, "errors": []})
    config_entry = new_entry(hass)
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_cloudflare_being_unreachable_at_startup_is_retried(hass, aioclient_mock):
    aioclient_mock.post(CLEF_FLASH_URL, exc=TimeoutError())
    config_entry = new_entry(hass)
    assert not await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_unloading_and_removing(hass, entry):
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert await hass.config_entries.async_remove(entry.entry_id)


async def test_diagnostics_hide_the_account_and_token(hass, entry):
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert "secret-token" not in str(diagnostics)
    assert ACCOUNT not in str(diagnostics)
    assert diagnostics["calls_today"] == 0
    assert diagnostics["options"]["allowed_entities"] == ["sensor.co2"]


async def test_the_call_count_survives_a_restart_on_the_same_day(hass, entry, aioclient_mock):
    counter = entry.runtime_data.counter
    counter.add()
    counter.add()
    await counter._store.async_save({"day": counter._day.isoformat(), "count": counter.count})
    aioclient_mock.post(CLEF_FLASH_URL, json={"result": {"answers": {}}})
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.runtime_data.counter.count == 2
