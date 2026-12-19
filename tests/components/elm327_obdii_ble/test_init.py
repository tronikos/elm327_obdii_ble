"""Tests for ELM327 OBD-II BLE integration setup, rediscovery, and unload."""

from unittest.mock import AsyncMock, MagicMock, patch

from custom_components.elm327_obdii_ble.const import DEBOUNCE_COOLDOWN, DOMAIN
from elm327_obdii import PollingState, PollResult
import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from . import OBD_SERVICE_INFO, TEST_ADDRESS, make_service_info, setup_integration

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info

pytestmark = pytest.mark.usefixtures("enable_bluetooth")


async def test_setup_entry_device_not_found(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_poller: MagicMock,
) -> None:
    """Setup retries via ConfigEntryNotReady when BLE device is absent."""
    await setup_integration(hass, mock_config_entry)
    assert mock_config_entry.state is ConfigEntryState.SETUP_RETRY
    mock_poller.connect.assert_not_called()


async def test_setup_and_unload_entry(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_poller: MagicMock,
) -> None:
    """Setup loads entities and unload cleans up Bluetooth callback and disconnects."""
    assert init_integration.state is ConfigEntryState.LOADED
    coordinator = init_integration.runtime_data
    assert coordinator.polling_state is PollingState.CAR_ON

    assert await hass.config_entries.async_unload(init_integration.entry_id)
    await hass.async_block_till_done()
    assert init_integration.state is ConfigEntryState.NOT_LOADED
    mock_poller.disconnect.assert_called()

    # Subsequent advertisements after unload must not trigger refreshes.
    with patch.object(coordinator, "async_request_refresh") as mock_refresh:
        coordinator._last_state = PollingState.OUT_OF_RANGE
        inject_bluetooth_service_info(
            hass, make_service_info(TEST_ADDRESS, "OBDII-after-unload")
        )
        await hass.async_block_till_done()
        mock_refresh.assert_not_called()


async def test_unload_entry_platform_failure_skips_disconnect(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_poller: MagicMock,
) -> None:
    """If platform unload fails, do not shut down or disconnect the coordinator."""
    mock_poller.disconnect.reset_mock()
    with patch.object(
        hass.config_entries, "async_unload_platforms", return_value=False
    ):
        assert not await hass.config_entries.async_unload(init_integration.entry_id)
    mock_poller.disconnect.assert_not_called()


async def test_rediscovery_only_triggers_when_out_of_range_and_debounced(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_poller: MagicMock,
) -> None:
    """BLE advertisements only wake the coordinator when OUT_OF_RANGE + past cooldown."""
    # Start with a CAR_OFF result so we can verify advertisements don't defeat 300s sleep.
    mock_poller.poll_once.return_value = PollResult(
        state=PollingState.CAR_OFF,
        data={},
        any_success=False,
        voltage=12.4,
    )
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)

    # First advertisement replay happens at monotonic == 0.0 (host boot edge case!).
    with patch(
        "custom_components.elm327_obdii_ble.monotonic_time_coarse",
        return_value=0.0,
    ):
        await setup_integration(hass, mock_config_entry)
        await hass.async_block_till_done(wait_background_tasks=True)

    coordinator = mock_config_entry.runtime_data
    assert coordinator.polling_state is PollingState.CAR_OFF

    with patch.object(
        coordinator, "async_request_refresh", new=AsyncMock()
    ) as mock_refresh:
        # Advertisement while CAR_OFF must NOT trigger a refresh.
        with patch(
            "custom_components.elm327_obdii_ble.monotonic_time_coarse",
            return_value=100.0,
        ):
            inject_bluetooth_service_info(
                hass, make_service_info(TEST_ADDRESS, "OBDII-parked")
            )
            await hass.async_block_till_done(wait_background_tasks=True)
        mock_refresh.assert_not_called()

        # Transition to OUT_OF_RANGE: advertisement triggers refresh once past cooldown.
        coordinator._last_state = PollingState.OUT_OF_RANGE
        with patch(
            "custom_components.elm327_obdii_ble.monotonic_time_coarse",
            return_value=100.0,
        ):
            inject_bluetooth_service_info(
                hass, make_service_info(TEST_ADDRESS, "OBDII-returned-1")
            )
            await hass.async_block_till_done(wait_background_tasks=True)
        assert mock_refresh.call_count == 1

        # Within DEBOUNCE_COOLDOWN: suppressed.
        with patch(
            "custom_components.elm327_obdii_ble.monotonic_time_coarse",
            return_value=100.0 + DEBOUNCE_COOLDOWN - 1.0,
        ):
            inject_bluetooth_service_info(
                hass, make_service_info(TEST_ADDRESS, "OBDII-returned-2")
            )
            await hass.async_block_till_done(wait_background_tasks=True)
        assert mock_refresh.call_count == 1

        # Past DEBOUNCE_COOLDOWN: fires again.
        with patch(
            "custom_components.elm327_obdii_ble.monotonic_time_coarse",
            return_value=100.0 + DEBOUNCE_COOLDOWN + 1.0,
        ):
            inject_bluetooth_service_info(
                hass, make_service_info(TEST_ADDRESS, "OBDII-returned-3")
            )
            await hass.async_block_till_done(wait_background_tasks=True)
        assert mock_refresh.call_count == 2


async def test_options_update_triggers_automatic_reload(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_poller: MagicMock,
) -> None:
    """Submitting OptionsFlowWithReload automatically reloads the config entry."""
    result = await hass.config_entries.options.async_init(init_integration.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "battery"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "voltage_check": True,
            "voltage_on_threshold": 13.4,
            "voltage_off_threshold": 12.8,
            "voltage_grace_seconds": 45,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert init_integration.state is ConfigEntryState.LOADED
    assert init_integration.options["voltage_grace_seconds"] == 45
    assert init_integration.domain == DOMAIN


@pytest.mark.parametrize("state", [PollingState.CAR_ON, PollingState.GRACE_PERIOD])
async def test_rediscovery_ignored_in_active_states(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    state: PollingState,
) -> None:
    """Advertisements while CAR_ON or GRACE_PERIOD do not trigger extra refreshes."""
    coordinator = init_integration.runtime_data
    coordinator._last_state = state
    with patch.object(
        coordinator, "async_request_refresh", new=AsyncMock()
    ) as mock_refresh:
        inject_bluetooth_service_info(
            hass, make_service_info(TEST_ADDRESS, f"OBDII-{state.value}")
        )
        await hass.async_block_till_done(wait_background_tasks=True)
    mock_refresh.assert_not_called()
