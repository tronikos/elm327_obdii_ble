"""Tests for ELM327 OBD-II BLE diagnostics and PII redaction."""

from unittest.mock import MagicMock, patch

from custom_components.elm327_obdii_ble.const import (
    CONF_ATRV_SUPPORTED,
    CONF_GRACE_PERIOD,
    CONF_PROFILE,
    CONF_UUID_READ,
    CONF_UUID_WRITE,
    CONF_VOLTAGE_CHECK,
    CONF_VOLTAGE_OFF,
    CONF_VOLTAGE_ON,
    DEFAULT_GRACE_PERIOD,
    DEFAULT_UUID_READ,
    DEFAULT_UUID_WRITE,
    DEFAULT_VOLTAGE_OFF,
    DEFAULT_VOLTAGE_ON,
    DOMAIN,
)
from elm327_obdii import CustomPid, PollingState, PollResult, ProfileConfig
import pytest

from homeassistant.components.diagnostics import REDACTED
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant

from . import OBD_SERVICE_INFO, TEST_ADDRESS, TEST_UNIQUE_ID, setup_integration

from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.components.bluetooth import inject_bluetooth_service_info
from pytest_homeassistant.components.diagnostics import get_diagnostics_for_config_entry
from pytest_homeassistant.typing import ClientSessionGenerator

pytestmark = pytest.mark.usefixtures("enable_bluetooth")


async def test_diagnostics_redacts_mac_and_vin_and_includes_state(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    mock_poller: MagicMock,
) -> None:
    """Diagnostics redact MAC addresses, titles, service_info fields, and VINs."""
    vin_pid = CustomPid(
        id="a1b2c3d4e5f6",
        name="Vehicle VIN",
        mode="09",
        query="02",
        fmt={"bix": 0, "len": 8},
        source="manual",
    )
    soc_pid = CustomPid(
        id="egolf-soc",
        name="Battery SOC",
        mode="22",
        query="028C",
        fmt={"bix": 0, "len": 8},
        unit="%",
    )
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
            CONF_PROFILE: ProfileConfig(
                standard_pids=["FUEL_LEVEL"], custom_pids=[vin_pid, soc_pid]
            ).to_dict(),
            CONF_VOLTAGE_CHECK: True,
            CONF_VOLTAGE_ON: DEFAULT_VOLTAGE_ON,
            CONF_VOLTAGE_OFF: DEFAULT_VOLTAGE_OFF,
            CONF_GRACE_PERIOD: DEFAULT_GRACE_PERIOD,
        },
    )
    mock_poller.poll_once.return_value = PollResult(
        state=PollingState.CAR_ON,
        data={
            "FUEL_LEVEL": 64.5,
            "egolf-soc": 81.0,
            "a1b2c3d4e5f6": "WVWZZZAUZKW900001",
            "VIN_RAW": "WVWZZZAUZKW900001",
        },
        any_success=True,
        voltage=14.3,
    )
    inject_bluetooth_service_info(hass, OBD_SERVICE_INFO)
    await setup_integration(hass, entry)

    diag = await get_diagnostics_for_config_entry(hass, hass_client, entry)

    # Entry sensitive fields redacted
    assert diag["entry"]["unique_id"] == REDACTED
    assert diag["entry"]["title"] == REDACTED
    assert diag["entry"]["data"]["address"] == REDACTED

    # Service info sensitive fields redacted
    assert diag["service_info"]["address"] == REDACTED
    assert diag["service_info"]["device"] == REDACTED
    assert diag["service_info"]["name"] == REDACTED
    assert diag["service_info"]["source"] == REDACTED
    assert diag["service_info"]["advertisement"] == REDACTED

    # Coordinator metadata & VIN redaction (both by key name AND UUID-keyed PID name!)
    coord = diag["coordinator"]
    assert coord["polling_state"] == "car_on"
    assert coord["is_connected"] is True
    assert coord["voltage"] == 14.3
    assert coord["last_update_success"] is True
    assert coord["last_exception"] is None
    assert coord["update_interval_seconds"] == 5.0
    assert coord["data"]["FUEL_LEVEL"] == 64.5
    assert coord["data"]["egolf-soc"] == 81.0
    assert coord["data"]["a1b2c3d4e5f6"] == REDACTED
    assert coord["data"]["VIN_RAW"] == REDACTED

    # Ensure raw MAC and VIN do not appear anywhere in serialized diagnostics.
    serialized = str(diag)
    assert TEST_ADDRESS not in serialized
    assert TEST_UNIQUE_ID not in serialized
    assert "WVWZZZAUZKW900001" not in serialized


async def test_diagnostics_without_service_info_or_data(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    init_integration: MockConfigEntry,
) -> None:
    """Diagnostics handle missing service_info, None data, and recorded exceptions."""
    coordinator = init_integration.runtime_data
    coordinator.data = None  # type: ignore[assignment]
    coordinator.last_exception = TimeoutError("ble timeout")
    coordinator.update_interval = None

    with patch(
        "custom_components.elm327_obdii_ble.diagnostics.bluetooth.async_last_service_info",
        return_value=None,
    ):
        diag = await get_diagnostics_for_config_entry(
            hass, hass_client, init_integration
        )

    assert diag["service_info"] is None
    assert diag["coordinator"]["data"] is None
    assert "TimeoutError" in diag["coordinator"]["last_exception"]
    assert diag["coordinator"]["update_interval_seconds"] is None
