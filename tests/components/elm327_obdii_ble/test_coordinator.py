"""Tests for Elm327ObdiiCoordinator polling, BLE lifecycle, and PID scanning."""

from datetime import timedelta
import logging
from unittest.mock import MagicMock, patch

from bleak.exc import BleakError
from custom_components.elm327_obdii_ble.const import (
    CONF_ATRV_SUPPORTED,
    CONF_GRACE_PERIOD,
    CONF_PROFILE,
    CONF_UUID_READ,
    CONF_UUID_WRITE,
    CONF_VOLTAGE_CHECK,
    CONF_VOLTAGE_OFF,
    CONF_VOLTAGE_ON,
    DEFAULT_UUID_READ,
    DEFAULT_UUID_WRITE,
    DOMAIN,
    FAST_POLL_SECONDS,
    OUT_OF_RANGE_POLL_SECONDS,
    SLOW_POLL_SECONDS,
)
from custom_components.elm327_obdii_ble.coordinator import Elm327ObdiiCoordinator
from elm327_obdii import PollingState, PollResult
import pytest

from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import UpdateFailed

from . import OBD_SERVICE_INFO, SAMPLE_PROFILE, TEST_ADDRESS, TEST_UNIQUE_ID

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info

pytestmark = pytest.mark.usefixtures("enable_bluetooth")


async def test_active_connection_polls_even_when_advertisement_expired(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_poller: MagicMock,
) -> None:
    """When already BLE-connected, do not fail just because advertisements expired."""
    coordinator = init_integration.runtime_data
    assert coordinator.is_connected is True

    mock_poller.poll_once.return_value = PollResult(
        state=PollingState.CAR_ON,
        data={"FUEL_LEVEL": 60.0},
        any_success=True,
        voltage=14.1,
    )
    with patch(
        "custom_components.elm327_obdii_ble.coordinator.async_address_present",
        return_value=False,
    ) as mock_present:
        data = await coordinator._async_update_data()

    mock_present.assert_not_called()
    assert data["FUEL_LEVEL"] == 60.0
    assert coordinator.polling_state is PollingState.CAR_ON
    assert coordinator.update_interval == timedelta(seconds=FAST_POLL_SECONDS)


async def test_disconnected_out_of_range_resets_poller_and_logs_once(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_poller: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Going out of range disconnects, resets state, slows to 3600s, and logs once."""
    coordinator = init_integration.runtime_data
    mock_poller.is_connected = False
    mock_poller.disconnect.reset_mock()
    mock_poller.reset_state.reset_mock()

    with (
        caplog.at_level(logging.INFO),
        patch(
            "custom_components.elm327_obdii_ble.coordinator.async_address_present",
            return_value=False,
        ),
    ):
        with pytest.raises(UpdateFailed):
            await coordinator._async_update_data()
        # Second failure does not spam another warning.
        with pytest.raises(UpdateFailed):
            await coordinator._async_update_data()

    assert coordinator.polling_state is PollingState.OUT_OF_RANGE
    assert coordinator.voltage is None
    assert coordinator.update_interval == timedelta(seconds=OUT_OF_RANGE_POLL_SECONDS)
    assert mock_poller.disconnect.call_count == 2
    assert mock_poller.reset_state.call_count == 2
    warnings = [r for r in caplog.records if "is out of range" in r.message]
    assert len(warnings) == 1

    # Recovery logs "is back online" once.
    caplog.clear()
    with caplog.at_level(logging.INFO):
        await coordinator._async_update_data()
    assert any("is back online" in r.message for r in caplog.records)


async def test_no_spurious_back_online_log_on_initial_startup(
    hass: HomeAssistant,
    mock_config_entry: MockConfigEntry,
    mock_poller: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """First successful poll at startup must not log 'is back online'."""
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)
    mock_config_entry.add_to_hass(hass)
    coordinator = Elm327ObdiiCoordinator(hass, mock_config_entry)
    with caplog.at_level(logging.INFO):
        await coordinator._async_update_data()
    assert not any("is back online" in r.message for r in caplog.records)


async def test_ble_device_not_found_branch(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_poller: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Handle async_address_present=True but async_ble_device_from_address=None."""
    coordinator = init_integration.runtime_data
    mock_poller.is_connected = False

    with (
        caplog.at_level(logging.WARNING),
        patch(
            "custom_components.elm327_obdii_ble.coordinator.async_address_present",
            return_value=True,
        ),
        patch(
            "custom_components.elm327_obdii_ble.coordinator.async_ble_device_from_address",
            return_value=None,
        ),
        pytest.raises(UpdateFailed) as exc_info,
    ):
        await coordinator._async_update_data()

    assert exc_info.value.translation_key == "device_not_found"
    assert coordinator.polling_state is PollingState.OUT_OF_RANGE
    assert any("was not found" in r.message for r in caplog.records)


async def test_connect_failure_and_poll_disconnect(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_poller: MagicMock,
) -> None:
    """Failed connect or mid-poll disconnect raises UpdateFailed and resets state."""
    coordinator = init_integration.runtime_data
    mock_poller.is_connected = False
    mock_poller.connect.side_effect = None
    mock_poller.connect.return_value = False

    with pytest.raises(UpdateFailed) as exc_info:
        await coordinator._async_update_data()
    assert exc_info.value.translation_key == "polling_failed"
    assert coordinator.polling_state is PollingState.OUT_OF_RANGE

    # Also cover race where is_connected becomes False before _polled_cycle runs.
    assert coordinator._polled_cycle(None) is None


async def test_car_off_disconnects_ble_and_preserves_data(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_poller: MagicMock,
) -> None:
    """Transitioning to CAR_OFF slows to 300s, retains sensor data, and disconnects."""
    coordinator = init_integration.runtime_data
    mock_poller.disconnect.reset_mock()
    mock_poller.poll_once.return_value = PollResult(
        state=PollingState.CAR_OFF,
        data={},
        any_success=False,
        voltage=12.4,
    )

    data = await coordinator._async_update_data()

    assert coordinator.polling_state is PollingState.CAR_OFF
    assert coordinator.voltage == 12.4
    assert coordinator.update_interval == timedelta(seconds=SLOW_POLL_SECONDS)
    assert data["FUEL_LEVEL"] == 64.5
    mock_poller.disconnect.assert_called_once()
    assert coordinator.is_connected is False


async def test_grace_period_keeps_fast_interval_and_existing_data(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_poller: MagicMock,
) -> None:
    """GRACE_PERIOD stays at 5s interval, retains prior values, and stays connected."""
    coordinator = init_integration.runtime_data
    mock_poller.disconnect.reset_mock()
    mock_poller.poll_once.return_value = PollResult(
        state=PollingState.GRACE_PERIOD,
        data={},
        any_success=False,
        voltage=12.7,
    )

    data = await coordinator._async_update_data()

    assert coordinator.polling_state is PollingState.GRACE_PERIOD
    assert coordinator.voltage == 12.7
    assert coordinator.update_interval == timedelta(seconds=FAST_POLL_SECONDS)
    assert data["FUEL_LEVEL"] == 64.5
    mock_poller.disconnect.assert_not_called()


async def test_voltage_check_disabled_clears_voltage_and_coerces_grace_int(
    hass: HomeAssistant,
    mock_poller: MagicMock,
) -> None:
    """When voltage_check is disabled, voltage is cleared and float grace becomes int."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="OBDII (EEFF)",
        unique_id=TEST_UNIQUE_ID,
        data={
            CONF_ADDRESS: TEST_ADDRESS,
            CONF_ATRV_SUPPORTED: True,
            CONF_UUID_READ: DEFAULT_UUID_READ,
            CONF_UUID_WRITE: DEFAULT_UUID_WRITE,
        },
        options={
            CONF_PROFILE: SAMPLE_PROFILE.to_dict(),
            CONF_VOLTAGE_CHECK: False,
            CONF_VOLTAGE_ON: 13.1,
            CONF_VOLTAGE_OFF: 13.0,
            CONF_GRACE_PERIOD: 30.0,
        },
    )
    entry.add_to_hass(hass)
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)

    with patch("custom_components.elm327_obdii_ble.coordinator.Poller") as poller_cls:
        poller_cls.return_value = mock_poller
        coordinator = Elm327ObdiiCoordinator(hass, entry)
        config = poller_cls.call_args.args[0]
        assert isinstance(config.grace_seconds, int)
        assert config.grace_seconds == 30

    coordinator._voltage = 14.0
    mock_poller.poll_once.return_value = PollResult(
        state=PollingState.CAR_ON,
        data={"FUEL_LEVEL": 55.0},
        any_success=True,
        voltage=None,
    )
    await coordinator._async_update_data()
    assert coordinator.voltage is None


async def test_scan_supported_standard_pids_connected_and_disconnected(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_poller: MagicMock,
) -> None:
    """Scanning works while connected (even without adv) and reconnects when needed."""
    coordinator = init_integration.runtime_data
    assert coordinator.is_connected is True

    with patch(
        "custom_components.elm327_obdii_ble.coordinator.async_ble_device_from_address",
        return_value=None,
    ):
        assert await coordinator.async_scan_supported_standard_pids() == [
            "ENGINE_SPEED",
            "FUEL_LEVEL",
            "VEHICLE_SPEED",
        ]

    # Disconnected + device in range: connects then scans.
    mock_poller.is_connected = False
    assert await coordinator.async_scan_supported_standard_pids() == [
        "ENGINE_SPEED",
        "FUEL_LEVEL",
        "VEHICLE_SPEED",
    ]


async def test_scan_supported_standard_pids_errors(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_poller: MagicMock,
) -> None:
    """Scanning converts out-of-range, connect fail, and BLE errors to HomeAssistantError."""
    coordinator = init_integration.runtime_data
    mock_poller.is_connected = False

    with (
        patch(
            "custom_components.elm327_obdii_ble.coordinator.async_ble_device_from_address",
            return_value=None,
        ),
        pytest.raises(HomeAssistantError) as exc_info,
    ):
        await coordinator.async_scan_supported_standard_pids()
    assert exc_info.value.translation_key == "adapter_out_of_range"

    mock_poller.connect.side_effect = None
    mock_poller.connect.return_value = False
    with pytest.raises(HomeAssistantError) as exc_info:
        await coordinator.async_scan_supported_standard_pids()
    assert exc_info.value.translation_key == "connect_failed_scan"


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("not connected"),
        BleakError("gatt dropped"),
        TimeoutError("timed out"),
        OSError("io error"),
        ConnectionError("lost"),
    ],
)
async def test_scan_supported_standard_pids_transport_exceptions(
    hass: HomeAssistant,
    init_integration: MockConfigEntry,
    mock_poller: MagicMock,
    exc: Exception,
) -> None:
    """All BLE/OS/timeout errors during PID scan become HomeAssistantError."""
    coordinator = init_integration.runtime_data
    mock_poller.scan_supported_standard_pids.side_effect = exc

    with pytest.raises(HomeAssistantError) as exc_info:
        await coordinator.async_scan_supported_standard_pids()
    assert exc_info.value.translation_key == "connect_failed_scan"
